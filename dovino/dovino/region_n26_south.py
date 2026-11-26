"""Importers for Paolo's list of 26/11/2026, southern batch: Napoli, Bari,
Pescara, Abruzzo outside Pescara and Copenhagen (sources_n26_south.json,
ids and importer names prefixed ``n26s_``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``REGION_IMPORTERS``; sources that need more than one
HTTP request have a fetcher in ``REGION_FETCHERS`` (``fn(list_url) -> bytes``).
Every request goes through ``shops._get`` (robots.txt checked for each URL,
401/403/429 -> Blocked) and ``roma._sleep_for`` (>= 1.5 s between requests,
or the site's Crawl-delay when it asks for more), via ``region_extra._pget``.

Paolo's per-venue instructions (skip glasses, beer, cocktails, cider,
non-alcoholic, named sections, entries without producer; keep the bottle
price) are applied in each importer; pipeline.keep_row removes the rest.
Copenhagen prices stay in DKK as printed (the sources carry "currency": "DKK").
"""
from __future__ import annotations

import json
import re

import requests

from .model import WineRow
from .region_extra import (GRAPE_WORDS, _first_sep, YEAR, YEAR_RX, _dedupe_wine, _html_lines, _is_glass, _k1, _mk, _pdf_lines,
                           _pget, _price, _skip, _tidy, _upper)
from .roma import ProducerSplitter
from .shops import _is_region, _soup
from .textutil import clean_space

GLASS_SEC = re.compile(r"(?i)calic[ei]|al bicchiere|by the glass|mescita|\bglas\b|på glas|coravin|wines? of the day")
NOT_WINE_SEC = re.compile(r"(?i)birr|beer|\bøl\b|cocktail|distillat|spirit|liquor|liquori|amar[io]\b|grapp|whisk|\brum\b|"
                          r"\bgin\b|vodka|cognac|armagnac|calvados|analcol|alcohol.?free|non.?alc|alkoholfri|\bsake\b|"
                          r"sidr|cider|cidre|mjød|soft drink|bevande|acqua|caff[eè]|coffee|drink|tisane|vermou?th")


def _grapey(s: str) -> bool:
    """True when a line is a grape list ('Pinot Meunier.Chardonnay', 'Aglianico 100%')."""
    toks = [t for t in re.split(r"[\s.,/;&+\-–]+", s.lower()) if t and not re.fullmatch(r"\d+%?|e|and|et", t)]
    if not toks:
        return False
    hits = sum(_k1(t) in GRAPE_WORDS for t in toks)
    return hits >= max(1, 0.6 * len(toks))


def _bad_section(*secs: str | None) -> bool:
    t = " ".join(s for s in secs if s)
    return bool(GLASS_SEC.search(t) or NOT_WINE_SEC.search(t))


def _title(s: str) -> str:
    """Upper-case names -> title case; mixed case kept."""
    return s.title().replace("'S ", "'s ").replace("’S ", "’s ") if _upper(s) else s


# ==========================================================================
# Napoli
# ==========================================================================
BLOCK_ITEM = re.compile(rf"^(?P<name>\S.*?)\s{{2,}}(?:(?P<year>{YEAR}|s\.?\s?a\.?|n\.?v\.?)\s+)?(?P<price>\d{{1,4}}(?:[.,]\d{{1,2}})?)\s*€?$",
                        re.I)


def n26s_block_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Essencia: 'NAME   [year]   price' then 'Producer' then 'Grapes' lines
    (a block per wine). Centred upper-case lines are regions or sections
    (CHAMPAGNE, BIANCHI CAMPANIA, ROSATI ...); cider, beer and alcohol-free
    sections at the end are skipped. A block whose only line is a grape list
    has no producer."""
    lines = _pdf_lines(raw)
    rows, section, region = [], "?", None
    i = 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        i += 1
        if not s:
            continue
        m = BLOCK_ITEM.match(s)
        indent = len(line) - len(line.lstrip())
        if not m:
            if indent >= 15 and _upper(s) and len(s) < 40:
                if re.search(r"(?i)sidro|birra|analcolic", s):
                    break                              # cider, beer, alcohol-free wines close the list
                if re.search(r"(?i)sparkling|bianchi|rosati|rossi|dolci|passiti|bollicine|spumanti|orange|macerati", s) \
                        or (section == "?" and "CHAMPAGNE" in s):
                    section, region = s.title(), None
                else:
                    region = s.title()
                continue
            if _upper(s) and i < len(lines) and re.fullmatch(rf"\s{{10,}}(?:{YEAR}\s+)?\d{{1,4}}", lines[i]):
                # name wrapped: 'EL BANDITO MONKEY GONE TO HEAVEN' / '   2023   70'
                m = BLOCK_ITEM.match(s + "  " + lines[i].strip())
                i += 1
            elif _upper(s) and len(s) < 40 and indent < 15:
                region = s.title()                     # sub-areas printed flush left (CAMPI FLEGREI)
                continue
            if not m:
                continue
        extra = []
        while i < len(lines) and lines[i].strip() and not BLOCK_ITEM.match(lines[i].strip()) and len(extra) < 3:
            extra.append(lines[i].strip())
            i += 1
        producer, grapes = None, None
        if extra:
            if len(extra) >= 2:
                producer, grapes = extra[0], " ".join(extra[1:])
            elif _grapey(extra[0]):
                grapes = extra[0]
            else:
                producer = extra[0]
        if _bad_section(section):
            continue
        rows.append(_mk(venue_id, section, _title(m.group("name")), producer, " | ".join([s] + extra),
                        _price(m.group("price")), year=m.group("year") or "", region=region, grapes=grapes))
    return rows


def _segments(line: str) -> list[tuple[int, str]]:
    """Columns of a -layout line: [(start, text)] split on 2+ spaces."""
    return [(m.start(), m.group(0)) for m in re.finditer(r"\S+(?: \S+)*", line)]


def _merge_cont(segs: list[tuple[int, str]], cont: str) -> list[tuple[int, str]]:
    """Append a continuation line's segments to the column starting nearest each."""
    out = [list(x) for x in segs]
    for st, t in _segments(cont):
        j = min(range(len(out)), key=lambda k: abs(out[k][0] - st))
        out[j][1] += " " + t
    return [tuple(x) for x in out]


ROMEO_ITEM = re.compile(rf"^(?P<year>{YEAR}|NM)\s+(?P<body>\S.*?)\s+(?P<price>\d{{2,5}})\s*€$")


def n26s_romeo_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """La Terrazza (Romeo Hotel): menu PDF whose 'Beverage menu' lists
    'year  Appellation  Producer  Label  price €' (Krug block: producer in the
    heading, Champagne block: 'Producer  Label'); a price far right is the
    Magnum column. Food before, glasses, beer, cocktails and spirits after
    are skipped."""
    lines = _pdf_lines(raw)
    start = next((i for i, l in enumerate(lines) if "BEVERAGE MENU" in l), len(lines))
    rows, section, head, magnum_col = [], "?", None, None
    items = []
    for i in range(start + 1, len(lines)):
        line = lines[i]
        s = line.strip()
        if not s:
            continue
        if re.match(r"(?i)al calice|by the glass", s):
            break
        m = ROMEO_ITEM.match(s)
        if m:
            items.append([line, [], section, head, magnum_col])
            continue
        if items and not re.search(r"\d", s) and len(line) - len(line.lstrip()) > 5 and items[-1][0] is not None:
            items[-1][1].append(line)
            continue
        mc = re.search(r"Magnum\s*$", line)
        magnum_col = mc.start() if mc else None
        if re.fullmatch(r"[A-Z]{3,}", s.split()[0]) and s.split()[0] not in ("BRUT", "ROSATI"):
            head = s.split()[0].title()                     # 'KRUG'
            section = "Champagne"
        elif s.startswith(("BRUT", "ROSATI")) or mc:
            pass
        else:
            section, head = s.split(" / ")[0], None
    for line, conts, sec, hd, mcol in items:
        pm = re.search(r"(\d{2,5})\s*€\s*$", line)
        price = _price(pm.group(1))
        fmt = 1500 if mcol and pm.start() > mcol - 4 else None
        segs = _segments(line[:pm.start()])
        if len(segs) >= 3 and re.search(r" (?:Tenuta|Cantina|Castello) ", segs[1][1]):
            st, t = segs[1]                              # 'Salento Cabernet Tenuta Liliana' (one space)
            a, b = re.split(r" (?=(?:Tenuta|Cantina|Castello) )", t, maxsplit=1)
            segs[1:2] = [(st, a), (st + len(a) + 1, b)]
        for c in conts:
            segs = _merge_cont(segs, c)
        year = segs[0][1]
        cols = [t for _, t in segs[1:]]
        if len(cols) == 3 and cols[2] == "Ferrari":
            cols = [cols[0], cols[2], cols[1]]
        if hd:
            producer, wine = hd, " ".join(cols)
        elif len(cols) >= 3:
            wine, producer = f"{cols[0]} {' '.join(cols[2:])}", cols[1]
        elif len(cols) == 2 and sec == "Champagne":
            producer, wine = cols
        elif len(cols) == 2:
            wine, producer = cols
        else:
            producer, wine = cols[0], "Champagne Rosé"           # 'NM  Laurent Perrier' under ROSATI
        rows.append(_mk(venue_id, sec, wine, producer, clean_space(line + " " + " ".join(conts)), price,
                        year="" if year == "NM" else year, fmt=fmt))
    return rows


# ==========================================================================
# WooCommerce product loops 'Producer – Wine Appellation 2021' (fetched with
# region_centro_sud's "woo_loop" fetcher: list_url = 'cat1 | cat2 | ...')
# ==========================================================================
def n26s_woo_prod_dash(venue_id: str, raw: bytes) -> list[WineRow]:
    """Terrazza Calabritto (terrazzacalabrittowine.it): one category page per
    type (Champagne, Spumanti, Rosati, Bianchi/Rossi Campania-Italia-Mondo),
    titles 'Producer – Wine A.O.C. 2015', price in .price. The same product
    listed in two categories is counted once (post id). Glasses, spirits and
    cocktail pages are not fetched."""
    from .region_centro_sud import _pages, _price_any
    from .shops import _section_from_words
    rows, seen = [], set()
    for pg in _pages(raw):
        cat = pg.get("url", "").rstrip("/").rsplit("/", 1)[-1].replace("-", " ")
        for it in _soup(pg["html"]).select("li.product"):
            pid = next((c for c in it.get("class", []) if c.startswith("post-")), None)
            if pid in seen:
                continue
            seen.add(pid)
            t = it.select_one(".woocommerce-loop-product__title, h2, h3")
            if not t:
                continue
            title = clean_space(t.get_text(" "))
            pe = it.select_one(".price ins .amount, .price .amount")
            price = _price_any(pe.get_text(" ")) if pe else None
            parts = re.split(r"\s+[–—-]\s*|\s*[–—]\s+", title, maxsplit=1)
            producer, wine = (parts[0], parts[1]) if len(parts) == 2 else (None, title)
            wine = re.sub(r"\*+$", "", wine).strip()
            r = _mk(venue_id, _section_from_words(cat, title), wine, producer, f"{title} | {price}", price)
            if "outofstock" in it.get("class", []):
                r.flags.append("sold_out")
            rows.append(r)
    return rows


def _price_groups(lines: list[str], price_rx: re.Pattern, start: int = 0, stop_rx: re.Pattern | None = None,
                  is_heading=None) -> list[tuple[str, list[str], re.Match]]:
    """HTML text lines -> [(section, item lines, price match)]: an item is the
    run of lines before a price line. A line with no item pending that is not
    followed by a price line and passes `is_heading` (default: short, no
    digits, no quotes) is a section heading."""
    if is_heading is None:
        def is_heading(t):
            return len(t) < 45 and not re.search(r"\d|[\"“”«»—–]", t)
    out, section, pending = [], "?", []
    for i in range(start, len(lines)):
        t = lines[i].strip()
        if not t:
            continue
        if stop_rx and stop_rx.search(t):
            break
        m = price_rx.fullmatch(t)
        if m:
            if pending:
                out.append((section, pending, m))
            pending = []
            continue
        nxt = next((x.strip() for x in lines[i + 1:i + 3] if x.strip()), "")
        if not pending and not price_rx.fullmatch(nxt) and is_heading(t):
            section = t
            continue
        pending.append(t)
    return out


EURO_AFTER = re.compile(r"(?P<price>\d{1,4}(?:[.,]\d{1,2})?)\s*€")


def n26s_classico(venue_id: str, raw: bytes) -> list[WineRow]:
    """Classico Contemporaneo (menu page, 'Vini' tab): 'Producer — Wine' then
    '"Label" 2019 · Region' lines, then '45€'. Champagne lines without a dash
    are 'Producer [Rosé]'. Stops at 'Amari, Digestivi & Distillati' (sweet
    wines and vermouth sit among the digestifs: skipped, as Paolo asks)."""
    lines = _html_lines(raw)
    start = next((i for i, l in enumerate(lines) if l.startswith("Coperto e servizio")), 0)
    start = next((i for i in range(start, len(lines)) if lines[i] == "Bollicine"), start)
    rows = []
    for section, grp, m in _price_groups(lines, EURO_AFTER, start, re.compile(r"^Amari, Digestivi")):
        text = clean_space(" ".join(grp))
        region = None
        rm = re.search(r"\s·\s*([^·]+)$", text)
        if rm:
            region, text = rm.group(1).strip(), text[:rm.start()].strip()
        if " — " in text or text.endswith("—"):
            producer, wine = [x.strip() for x in text.split("—", 1)]
        else:
            producer = re.sub(r"\s+Ros[ée]$", "", text)
            wine = clean_space("Champagne " + text[len(producer):]) if section == "Champagne" else text
        rows.append(_mk(venue_id, section, wine.replace('"', ""), producer, " | ".join(grp + [m.group(0)]),
                        _price(m.group("price")), region=region))
    return rows


def n26s_partage(venue_id: str, raw: bytes) -> list[WineRow]:
    """Partage: 'PRODUCER' / 'Wine' / 'Grapes' / '13,5% 2022' / '€44,00'
    [/ 'C. € 7,00' glass]. The opening 'Vini al calice' block repeats bottles
    of the list and is skipped (Paolo), so are amari, spirits and drinks."""
    lines = _html_lines(raw)
    start = next((i for i, l in enumerate(lines) if l == "VINI ROSSI"), 0)
    head = re.compile(r"(?i)vini (?:rossi|bianchi|rosati)|champagne e .*|amari|distillati|bevande")
    rows = []
    for section, grp, m in _price_groups(lines, re.compile(r"€\s?(?P<price>\d{1,4},\d{2})"), start,
                                         re.compile(r"^(?:AMARI|Amari)$"), lambda t: bool(head.fullmatch(t))):
        grp = [g for g in grp if not re.fullmatch(r"C\.(?:\s*€.*)?", g)]
        if len(grp) < 2:
            continue
        producer, wine = grp[0], grp[1]
        ym = next((re.search(rf"%\s*({YEAR})", g) for g in grp[2:] if re.search(rf"%\s*{YEAR}", g)), None)
        grapes = grp[2] if len(grp) > 2 and "%" not in grp[2] else None
        rows.append(_mk(venue_id, section.title(), wine.replace("”", "\""), _title(producer), " | ".join(grp + [m.group(0)]),
                        _price(m.group("price")), year=ym.group(1) if ym else "", grapes=grapes))
    return rows


def n26s_nartigiana(venue_id: str, raw: bytes) -> list[WineRow]:
    """Colantuono's (menu.nartigiana.it): 'VINI' and 'CHAMPAGNE' categories,
    items 'Producer - Wine' / 'grapes DOC - Rosso 13%' / '€22.00' (title and
    description are sometimes the same line, printed twice). Producer from the
    dash, else from a prefix shared by several items (Kaltern, Fontezoppa...);
    Champagne items are just the house name. Entries without a producer
    (Nebbiolo, Syrah, Dolcetto, Negramaro, Sangue di Giuda, Franciacorta Brut,
    Satèn...) are dropped, as Paolo asks; beers, amari and spirits are other
    categories."""
    lines = _html_lines(raw)
    start = next((i for i, l in enumerate(lines) if l == "VINI"), len(lines))
    groups = _price_groups(lines, re.compile(r"€\s?(?P<price>\d{1,4}\.\d{2})"), start, re.compile(r"^AMARI$"),
                           lambda t: t in ("VINI", "CHAMPAGNE"))
    houses = ("Kaltern", "Fontezoppa", "Perusini", "Mancini", "Antinori", "Moio", "Fontanafredda")
    rows = []
    for section, grp, m in groups:
        first = grp[0]
        desc = grp[1] if len(grp) > 1 and grp[1] != first else ""
        parts = re.split(r"\s+-\s+", first)
        producer = wine = None
        if section == "CHAMPAGNE":
            if len(first.split()) <= 3 and not re.search(r"(?i)franciacorta|sat[eè]n|charme", first):
                producer, wine = _title(first), "Champagne" if re.search(r"(?i)mumm|pommery", first) else "Spumante"
        elif first.split()[0] in houses:
            producer, wine = first.split()[0], parts[0].split(" ", 1)[1]
        elif re.match(r"(?i)salvatore martusciello$|borgo d.angelo$", first):
            producer, wine = first, re.split(r"\s+-\s+", desc)[0]
        elif len(parts) >= 2 and not _grapey(parts[0]) and not re.search(r"(?i)\b(?:doc|docg|igt|rosso|bianco)\b", parts[0]):
            producer, wine = parts[0], parts[1]
        if not producer or _grapey(producer):
            continue
        wine = re.sub(r"\s+75 cl$", "", wine or "").strip() or desc
        rows.append(_mk(venue_id, section.title(), wine, producer, " | ".join(grp + [m.group(0)]),
                        _price(m.group("price"))))
    return rows


def _wine_price_producer(lines: list[str], price_rx: re.Pattern, start: int = 0, end: int | None = None,
                         section_rx: re.Pattern | None = None) -> list[dict]:
    """'Wine' / 'price' / 'Producer' triplets (the producer line may be
    missing: then the next line is already a wine, followed by a price).
    Other lines are sections (section_rx, or followed by 'N etichette') or
    regions."""
    end = len(lines) if end is None else end
    L = [l.strip() for l in lines[start:end] if l.strip()]
    used, items = set(), []
    for i, t in enumerate(L):
        m = price_rx.fullmatch(t)
        if not m or i == 0:
            continue
        nxt = L[i + 1] if i + 1 < len(L) else ""
        nxt_is_wine = i + 2 < len(L) and bool(price_rx.fullmatch(L[i + 2]))
        prod = None if nxt_is_wine or not nxt or price_rx.fullmatch(nxt) or _is_region(nxt.lower()) else nxt
        used.update({i - 1, i} | ({i + 1} if prod else set()))
        items.append({"i": i - 1, "wine": L[i - 1], "price": m, "producer": prod})
    section, region, k = "?", None, 0
    for i, t in enumerate(L):
        if i in used:
            if k < len(items) and items[k]["i"] == i:
                items[k].update(section=section, region=region)
                k += 1
            continue
        if re.fullmatch(r"\d+ etichette", t):
            continue
        if (section_rx and section_rx.fullmatch(t)) or (i + 1 < len(L) and re.fullmatch(r"\d+ etichette", L[i + 1])):
            section, region = t, None
        else:
            region = t
    return items


def n26s_rosebery(venue_id: str, raw: bytes) -> list[WineRow]:
    """Casa Rosebery: 'Wine "Label" – 2016' / '€ 40' / 'Producer', sections
    (Bollicine, Rossi, Bianchi, Rosati: '24 etichette') and region headings.
    The one entry without producer (Trento DOC Brut Millesimato) is dropped,
    as Paolo asks."""
    lines = _html_lines(raw)
    start = next((i for i, l in enumerate(lines) if re.fullmatch(r"\d+ etichette", l)), 0) - 1
    end = next((i for i, l in enumerate(lines) if l.startswith("Nessun vino trovato")), len(lines))
    rows = []
    for it in _wine_price_producer(lines, re.compile(r"€\s?(?P<price>\d{1,4})"), max(start, 0), end):
        if not it["producer"]:
            continue
        wine = re.sub(rf"\s+[–-]\s+({YEAR})$", r" \1", it["wine"])
        rows.append(_mk(venue_id, it["section"], wine, it["producer"],
                        f'{it["wine"]} | {it["price"].group(0)} | {it["producer"]}', _price(it["price"].group("price")),
                        region=it["region"]))
    return rows


TYPE_HEAD = re.compile(r"(?i)\b(?:bollicine|spumanti|champagne|bianchi|rossi|rosati|rosé|orange|macerati|dolci|passiti|"
                       r"sparkling|white|red|dessert|metodo classico|bubbles)\b")
DASH_LINE = re.compile(r"^(?P<prod>\S.*?)\s*(?:\s[—–]\s?|\s—|-{3,}|\s-\s)\s*(?P<wine>\S.*?)(?:\s{2,}(?P<price>\d{1,4}(?:[.,]\d{1,2})?)\s*€?)?$")


def n26s_dash_line_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'Producer — Wine 2021      48' lines (Sisina; also '-----' as the
    dash). Upper-case lines are type sections (BOLLICINE ITALIANE, ROSSI
    FRANCESI...) or regions; running headers ('CARTA DEI VINI') ignored. A
    few lines have no price (kept, flag price_missing)."""
    rows, section, region = [], "?", None
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s or s == "CARTA DEI VINI":
            continue
        m = DASH_LINE.match(s)
        if not m:
            if _upper(s) and len(s) < 50:
                if TYPE_HEAD.search(s):
                    section, region = s.title(), None
                elif s.startswith("&") and region:
                    region += " " + s.title()
                else:
                    region = s.title()
            continue
        if _bad_section(section):
            continue
        wine = m.group("wine")
        rows.append(_mk(venue_id, section, wine, m.group("prod"), s, _price(m.group("price")), region=region))
    return rows


def n26s_wpgb_fetch(list_url: str) -> bytes:
    """WP Grid Builder list filtered server-side by category (Joca): the page
    without filters shows only the first category, so every value of the
    'categorie_vini' facet is fetched as '?_categorie_vini=<slug>'
    (distillates skipped)."""
    s = requests.Session()
    html = _pget(list_url, s).text
    slugs = [x for x in dict.fromkeys(re.findall(r'name="categorie_vini" value="([^"]+)"', html))
             if not re.search(r"distillat", x)]
    pages = []
    for sl in slugs:
        pages.append({"url": f"{list_url}?_categorie_vini={sl}", "html": _pget(f"{list_url}?_categorie_vini={sl}", s).text})
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def n26s_joca(venue_id: str, raw: bytes) -> list[WineRow]:
    """Joca: cards 'NAME' / '2025' (or 's.a.', sometimes missing) / '€' /
    '36,00' / 'Producer' / 'Appellation' / 'Grapes' / notes / '13,0°'.
    Passiti e liquorosi kept (sweet wines are wine); a wine listed in two
    categories is counted once."""
    from .region_centro_sud import _pages
    rows = []
    for pg in _pages(raw):
        cat = pg.get("url", "").rsplit("=", 1)[-1].replace("-", " ").title()
        L = _html_lines(pg["html"])
        for i, t in enumerate(L):
            if t != "€" or i < 2 or i + 3 >= len(L):
                continue
            has_year = bool(re.fullmatch(rf"{YEAR}|s\.?\s?a\.?|n\.?v\.?", L[i - 1], re.I))
            name = L[i - 2] if has_year else L[i - 1]
            price = _price(L[i + 1])
            producer, denom, grapes = L[i + 2], L[i + 3], L[i + 4] if i + 4 < len(L) else None
            denom = None if not denom or re.search(r"°$", denom) else denom
            rows.append(_mk(venue_id, cat, _title(name), producer, " | ".join(L[i - 2:i + 5]), price,
                            year=L[i - 1] if has_year else "", region=denom,
                            grapes=grapes if grapes and "°" not in grapes else None))
    return _dedupe_wine(rows)


CLASS_LINE = re.compile(r"(?i)^(?:DOCG?|DOP|IGT|IGP|AOC|AOP|VdF|VSQ|DO|DOCa|IG|Vin de France)\.?$")
STYLE_LINE = re.compile(r"(?i)metodo|brut|dosage|dosaggio|pas dos|millesim|riserva|rosat|ros[eèé]\b|underwater|spumante|"
                        r"extra dry|superiore|frizzante|bianco|rosso|blanc|rouge|cuv[eé]e|edizione|\bcru\b|classico|"
                        r"triple a|\bsec\b|magnum|\bcl\b|appellation|\bvdf\b|\bigt\b|\bdocg?\b")
EURO_TAIL = re.compile(r"^(?P<name>.*?)\s*(?:(?P<fmt>MAGNUM|SMALL|75 ?cl)\s*)?€\s*(?P<price>\d{1,4}(?:[.,]\d{2})?)\s*$")


def n26s_tittina(venue_id: str, raw: bytes) -> list[WineRow]:
    """Nonna Tittina (Mergellina): blocks 'Name   € 50.00' then, in varying
    order, appellation / style / Producer / 'DOCG'. The producer is the last
    line of the block (before the DOC/IGT line) without wine words.
    Headings (types, regions) follow a blank line. The 'CALICI' pages at the
    end are skipped; MAGNUM / SMALL prices on extra lines are other formats."""
    lines = _pdf_lines(raw)
    rows, section, region, blank, magnum, pre = [], "?", None, True, False, []
    items = []
    for line in lines:
        s = line.strip()
        if not s:
            blank = True
            continue
        if re.fullmatch(r"CALICI", s):
            break
        m = EURO_TAIL.match(s)
        if m and m.group("name").strip():
            items.append({"m": m, "rest": [], "section": section, "region": region, "raw": pre + [s], "pre": pre,
                          "magnum": magnum})
            pre = []
        elif blank and re.fullmatch(r"[\"“].*[\"”]", s):
            pre = [s]                                      # '"Gawem"' / 'Biancolella ISCHIA  € 90.00'
            blank = False
            continue
        elif m and items:                                  # '75 cl   SMALL € 35.00' extra format
            items[-1].setdefault("extra", []).append(m)
        elif _upper(s) and re.search(r"[A-Z]{3}", s) and len(s) < 40:
            if re.match(r"(?:BUBBLES|WHITE|RED|ROS[ÉE]|SWEET|WINE|OUR|DESSERT|SPARKLING)\b", s):
                pass                                       # English subtitles
            elif TYPE_HEAD.search(s):
                magnum = "MAGNUM" in s or (magnum and not s.startswith("VINI"))
                section, region = s.title() + (" (Magnum)" if magnum and "MAGNUM" not in s else ""), None
            elif blank or not items:
                region = s.title()
            else:
                items[-1]["rest"].append(s)
                items[-1]["raw"].append(s)
        elif items:
            items[-1]["rest"].append(s)
            items[-1]["raw"].append(s)
        blank = False
    for it in items:
        rest = [x for x in it["rest"] if not re.fullmatch(r"75 ?cl", x, re.I)]
        cls = next((i for i, x in enumerate(rest) if CLASS_LINE.match(x)), len(rest))
        body = rest[:cls]
        body = [re.sub(rf"\s+{YEAR}$", "", x) if not STYLE_LINE.search(x) else x for x in body]
        cand = [i for i, x in enumerate(body) if not STYLE_LINE.search(x) and not _appellation(x)
                and not _grapey(x) and not x.startswith("(")]
        producer = None
        if cand:
            k = cand[-1]
            producer = body[k].replace("\\", "")
            body = body[:k] + body[k + 1:]
        name = it["m"].group("name").strip()
        wine = clean_space(" ".join(it["pre"] + [name] + body[:2]))
        fmt = {"MAGNUM": 1500, "SMALL": 375}.get((it["m"].group("fmt") or "").upper()) or (1500 if it["magnum"] else None)
        if _bad_section(it["section"]):
            continue
        ym = YEAR_RX.search(" ".join(it["raw"]))
        year = ym.group(0) if ym else ""
        rows.append(_mk(venue_id, it["section"], wine, producer, " | ".join(it["raw"]), _price(it["m"].group("price")),
                        year=year, region=it["region"], fmt=fmt))
        for x in it.get("extra", []):
            f2 = {"MAGNUM": 1500, "SMALL": 375}.get((x.group("fmt") or "").upper())
            if f2:
                rows.append(_mk(venue_id, it["section"], wine, producer, x.group(0), _price(x.group("price")),
                                year=year, region=it["region"], fmt=f2))
    return rows


APPELLATION_RX = re.compile(r"(?i)\b(?:alto adige|s[üu]dtirol|lacryma|christi|langhe|roero|taurasi|irpinia|sannio|"
                            r"beneventano|campi|vesuvio|costa d.amalfi|amalfi|montalcino|montepulciano|chianti|bolgheri|"
                            r"etna|prosecco|franciacorta|trento|trentodoc|conegliano|valdobbiadene|oltrep[òo]|cilento|"
                            r"paestum|pomino|sancerre|chablis|bourgogne|c[ôo]tes?|provence|bandol|condrieu|tavel|"
                            r"champagne|barolo|barbaresco|amarone|valpolicella|ripasso|soave|lugana|friuli|collio|"
                            r"sicilia|toscana|puglia|salento|manduria|abruzzo|cerasuolo|marche|umbria|veneto|"
                            r"igt|doc|docg|dop|igp|aoc|aop|gragnano|lettere|ischia|capri|falerno|fiano|greco|"
                            r"falanghina|aglianico|piedirosso|coda di volpe|avellino|tufo|sorrentina|terre)\b")


def _appellation(s: str) -> bool:
    return bool(APPELLATION_RX.search(s))


def n26s_menunapoli(venue_id: str, raw: bytes) -> list[WineRow]:
    """Donna Luisella (menunapoli.com): <section class="sec" id="bollicine|
    bianchi|rossi|rosati">, region bars (.ca .ctag) and items .wi with
    .wc (producer), .wn (wine, .wd = '75 cl' / '150 cl'), .wp ('€ 40,00').
    Food, glasses ('calice'), passiti (listed twice) and drinks skipped (Paolo)."""
    soup = _soup(raw)
    rows = []
    for sec in soup.select("section.sec"):
        sid = sec.get("id", "")
        if sid not in ("bollicine", "bianchi", "rossi", "rosati"):
            continue
        region = None
        for el in sec.select(".ca, .wi"):
            if "ca" in el.get("class", []):
                t = el.select_one(".ctag")
                region = clean_space(t.get_text(" ")) if t else None
                continue
            prod = el.select_one(".wc")
            wn = el.select_one(".wn")
            wp = el.select_one(".wp")
            if not wn or not wp:
                continue
            wd = wn.select_one(".wd")
            extra = clean_space(wd.get_text(" ")) if wd else ""
            if wd:
                wd.extract()
            wine = clean_space(wn.get_text(" "))
            fmt = None
            fm = re.fullmatch(r"(\d{2,3})\s*cl", extra)
            if fm:
                fmt = int(fm.group(1)) * 10
            if re.fullmatch(r"(?i)magnum", wine):
                wine, fmt = "Brut", 1500
            producer = clean_space(prod.get_text(" ")) if prod else None
            rows.append(_mk(venue_id, sid.title(), wine, producer, f"{producer} | {wine} {extra} | {wp.get_text(' ')}",
                            _price(wp.get_text(" ").replace("€", "")), region=region, fmt=fmt))
    return rows


def n26s_erm_menu(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ostaria Pignatelli (quickermenu, 'Easy Restaurant Menu' plugin):
    sections .erm_section_title ('al calice' skipped), products with
    .erm_product_title, .erm_product_desc ('<strong>REGION</strong>' /
    'Producer' / 'vol 13%' / 'Abbinamenti: ...') and .erm_product_price.
    Producer from the description, else from '(PRODUCER)' or 'di PRODUCER' in
    the title. Alcohol-free wines (Steinbock) skipped (Paolo). No vintages."""
    soup = _soup(raw)
    rows, section = [], "?"
    for el in soup.select(".erm_section_title, .erm_product"):
        if "erm_section_title" in el.get("class", []):
            section = clean_space(el.get_text(" "))
            continue
        t = el.select_one(".erm_product_title")
        pe = el.select_one(".erm_product_price .price")
        if not t or not pe or _bad_section(section):
            continue
        title = clean_space(t.get_text(" "))
        if re.search(r"(?i)no alcol|analcol|alcohol.?free|\bzero\b", title):
            continue
        desc = el.select_one(".erm_product_desc")
        region, producer = None, None
        if desc:
            st = desc.select_one("strong")
            region = clean_space(st.get_text(" ")) if st else None
            if st:
                st.extract()
            parts = [clean_space(x) for x in desc.get_text("\n").split("\n") if clean_space(x)]
            for x in parts:
                if re.match(r"(?i)vol|\d|%|abbinament|perlage|risott", x) or re.match(r"[a-zà-ù]", x) \
                        or (region and x == region) or len(x) > 45:
                    continue
                x = _tidy(re.sub(r"(?i)\s*(?:vol\.?:?\s*)?\d+(?:[.,]\d)?\s*%\s*(?:vol\.?)?\s*$", "", x))
                if x.rstrip(".").lower() in ("franciacorta, italia", "italia") or _is_region(x.split()[0].lower()) \
                        or re.search(r"(?i)biologic|classico|provence|rosato|\bigt\b|\bdoc", x) or x.lower() == title.lower():
                    continue
                producer = x
                break
        wine = title
        if not producer:
            pm = re.search(r"\(([^()]+)\)\s*$", title) or re.search(r"\s(?:di|DI)\s+([A-Z][A-Z .']{4,}?)\s*(?:\(|$)", title)
            if pm and not re.search(r"(?i)^\s*(?:extra|brut|dry|d\.?o\.?c|i\.?g\.?[tp]|dop|rosato|riserva|demi|"
                                    r"bolgheri|piedirosso)", pm.group(1)):
                producer, wine = pm.group(1), clean_space(title[:pm.start()] + title[pm.end():])
        elif region and producer.upper() == producer and len(producer.split()) > 3:
            producer = None
        if producer and producer.lower() in title.lower() and len(title) > len(producer) + 3:
            wine = clean_space(re.sub(re.escape(producer), "", title, flags=re.I))
        wine = re.sub(r"\s*\((?:DOCG?|IGT)\)", "", wine).strip(" -–")
        rows.append(_mk(venue_id, section, _title(wine), _title(producer) if producer else None,
                        f"{title} | {region} | {producer} | {pe.get_text()}", _price(pe.get_text()), region=region))
    return rows


# ==========================================================================
# Bari
# ==========================================================================
ARG_ITEM = re.compile(r"^(?P<name>.*?)\s{2,}(?P<glass>\d{1,2}|-)\s+(?P<bottle>\d{2,4}|-)\s*$")


def n26s_argenteria(venue_id: str, raw: bytes) -> list[WineRow]:
    """L'Argenteria: pages 'LA CANTINA' whose type is written vertically, one
    letter per line in the left margin (B-O-L-L-I-C-I-N-E, C-H-A-M-P-A-G-N-E,
    ...). Items 'NAME   glass|-   bottle|-' then 'PRODUCER, grapes - 13% VOL.'.
    Glass-only lines (Tenuta Viglione) skipped; the list ends before
    grappe/amari, beers and the drink list."""
    lines = _pdf_lines(raw)
    blocks, cur = [], None
    for line in lines:
        if "LA CANTINA" in line:
            cur = {"letters": "", "lines": []}
            blocks.append(cur)
            continue
        if cur is None:
            continue
        if re.match(r"^\s*GRA ?PPE|^BI ?RRE", line):
            break
        m = re.match(r"^\s{0,4}([A-Z])(?:\s{2,}(.*))?$", line)
        if m:
            cur["letters"] += m.group(1)
            line = " " * 4 + (m.group(2) or "")
        cur["lines"].append(line)
    rows = []
    for b in blocks:
        section = {"DAMEDITAZIONE": "Da meditazione"}.get(b["letters"], b["letters"].title() or "?")
        L = [l for l in b["lines"] if l.strip()]
        i = 0
        while i < len(L):
            m = ARG_ITEM.match(L[i].strip()) if re.search(r"\s{2,}(?:\d{1,2}|-)\s+(?:\d{2,4}|-)\s*$", L[i]) else None
            i += 1
            if not m:
                continue
            name = m.group("name").strip()
            nxt = []
            while i < len(L) and not re.search(r"\s{2,}(?:\d{1,2}|-)\s+(?:\d{2,4}|-)\s*$", L[i]) and len(nxt) < 3:
                nxt.append(L[i].strip())
                i += 1
            if not name and nxt:
                name = nxt.pop(0)
            if m.group("bottle") == "-" or not nxt:
                continue                                     # by the glass only
            if len(nxt) >= 2 and not re.search(r"[,%]|VOL", nxt[0]) and re.search(r"[,%]|VOL", nxt[1]):
                name += " " + nxt.pop(0)                     # 'PUNGIROSA CASTEL DEL MONTE' / 'BOMBINO NERO DOCG'
            pl = " ".join(nxt)
            producer = re.split(r"\s*[,–]\s*|\s+-\s*|-\s+(?=\d)", pl)[0].strip(" -")
            if re.fullmatch(r"(?i)lvmh", producer):
                producer = "Moët & Chandon"                  # 'DOM PERIGNON VINTAGE' / 'LVMH'
            grapes = None
            gm = re.search(r",\s*(.+?)\s*-\s*\d", pl)
            if gm:
                grapes = gm.group(1)
            rows.append(_mk(venue_id, section, _title(name), _title(producer), f"{L[i - len(nxt) - 1].strip()} | {pl}",
                            _price(m.group("bottle")), glass=_price(m.group("glass")) if m.group("glass") != "-" else None,
                            grapes=grapes))
    return rows


def n26s_elementor_cards(venue_id: str, raw: bytes) -> list[WineRow]:
    """Gola Bistrot ('Carta Vini 2024/2025'): Elementor cards (one child
    container per bottle) with h3 title = wine, the first description =
    producer, a second description 'GRAPES / STYLE / Region 12%' and a
    '.prezzo' widget '€ 20'. Section from the preceding heading (Bollicine,
    Naturali, Bianchi, Rosati, Rossi, Dessert). No glasses or spirits here."""
    soup = _soup(raw)
    rows, section = [], "?"
    for el in soup.select(".elementor-heading-title, .e-con.e-child"):
        if "elementor-heading-title" in el.get("class", []):
            section = clean_space(el.get_text(" "))
            continue
        pe = el.select_one(".prezzo")
        t = el.select_one("h3.elementor-image-box-title")
        if not pe or not t or el.select_one(".e-con.e-child"):
            continue
        descs = [clean_space(d.get_text(" ")) for d in el.select(".elementor-image-box-description")]
        producer = descs[0] if descs else None
        info = descs[1] if len(descs) > 1 else ""
        gm = re.match(r"^([A-ZÀ-Ý' ,]+?)(?:\s+(?:SPUMANTE|BIANCO|ROSSO|ROSATO|DOLCE|PASSITO).*)?\s+[A-Z][a-zà-ù]", info)
        if _bad_section(section):
            continue
        wine = clean_space(t.get_text(" "))
        rows.append(_mk(venue_id, section, wine, producer, f"{wine} | {producer} | {info} | {pe.get_text(' ', strip=True)}",
                        _price(pe.get_text(" ").replace("€", "")), grapes=gm.group(1).title() if gm else None))
    return rows


RYVAH_ITEM = re.compile(r"^(?P<body>\S.*?)\s+(?P<price>\d{1,4},\d{2}|N\.D\.)\s*€?\s*$")


def n26s_ryvah(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ryvah / Riva Club: 'PRODUCER - WINE [2019] [1.5L]   26,00 €' then a
    'grapes - region' line. Without a dash the producer may be on the next
    line ('Tenute San Marzano (Puglia)', 'Jermann (Friuli-Venezia Giulia)');
    otherwise the entry has no producer and is dropped (Paolo: six entries)."""
    lines = [l.strip() for l in _pdf_lines(raw)]
    rows, section = [], "?"
    for i, s in enumerate(lines):
        if not s:
            continue
        m = RYVAH_ITEM.match(s)
        if not m:
            if len(s) < 40 and re.match(r"(?i)bollicine|vini |champagne|dolci|passiti", s):
                section = s
            continue
        body = m.group("body")
        nxt = next((x for x in lines[i + 1:i + 3] if x), "")
        if " - " in body:
            producer, wine = body.split(" - ", 1)
            if re.match(r"(?:SAN MARZANO|GIANFRANCO FINO)\b", wine):
                producer, wine = re.match(r"(SAN MARZANO|GIANFRANCO FINO)\s*(.*)", wine).group(1), \
                    clean_space(producer + " " + re.match(r"(?:SAN MARZANO|GIANFRANCO FINO)\s*(.*)", wine).group(1))
        else:
            pm = re.match(r"^([A-Z][^()%\d–-]+?)\s*\(([^)]+)\)$", nxt)
            if pm and not _grapey(pm.group(1)):
                producer, wine = pm.group(1), body
            else:
                continue
        fmt = 1500 if re.search(r"\b1[.,]5\s?L\b|\bMAGNUM\b", wine, re.I) else None
        wine = re.sub(r"\s*\b(?:1[.,]5\s?L|MAGNUM)\b", "", wine, flags=re.I)
        price = None if m.group("price") == "N.D." else _price(m.group("price"))
        rows.append(_mk(venue_id, section, _title(wine), _title(producer), f"{s} | {nxt}", price, fmt=fmt,
                        grapes=nxt.split(" - ")[0].split(" – ")[0] if "%" in nxt else None))
    return rows


def n26s_cantina_label(venue_id: str, raw: bytes) -> list[WineRow]:
    """The Seasons (The Nicolaus Hotel): 'Wine' / 'Cantina: Producer' /
    'grapes' / '€ 19', section headings ('Vini bianchi Puglia', ...).
    Items without a 'Cantina:' line (five Champagnes: Cristal, Krug, Dom
    Perignon, Veuve Clicquot, Moët) are dropped (Paolo)."""
    lines = _html_lines(raw)
    start = next((i for i, l in enumerate(lines) if l == "Carta dei Vini"), 0)
    rows = []
    for section, grp, m in _price_groups(lines, re.compile(r"€\s?(?P<price>\d{1,4}(?:[.,]\d{2})?)"), start + 1,
                                         is_heading=lambda t: bool(re.match(r"(?i)vini |champagne|bollicine|spumanti", t))
                                         and len(t) < 40):
        ci = next((k for k, g in enumerate(grp) if g.startswith("Cantina:")), None)
        if ci is None or ci == 0 or _bad_section(section):
            continue
        producer = re.sub(r"^Cantina:\s*(?:Cantina\s+)?", "", grp[ci]).strip()
        wine = " ".join(grp[:ci])
        grapes = grp[ci + 1] if ci + 1 < len(grp) else None
        rows.append(_mk(venue_id, section, wine, producer, " | ".join(grp + [m.group(0)]), _price(m.group("price")),
                        grapes=grapes))
    return rows


def n26s_bisteccheria(venue_id: str, raw: bytes) -> list[WineRow]:
    """La Bisteccheria Bari (Sapori Solari): 'Wine 39/8€' (bottle/glass) then
    'Regione: Puglia - Cantina: Producer'. Food lines (no 'Cantina:' line
    after them) are dropped; the list stops at 'Bevande e analcolici'."""
    lines = _html_lines(raw)
    rows, section = [], "?"
    for i, t in enumerate(lines):
        if re.match(r"(?i)bevande e analcolici", t):
            break
        m = re.match(r"^(?P<wine>.+?)\s+(?P<bottle>\d{1,4})(?:/(?P<glass>\d{1,3}))?€$", t)
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        cm = re.match(r"^(?:Regione:\s*)?(?P<region>.*?)\s*-\s*Cantina:\s*(?P<prod>.+)$", nxt)
        if not m:
            if re.fullmatch(r"[A-Z ]{4,}|Vini naturali", t):
                section = t.title()
            continue
        if not cm:
            continue
        rows.append(_mk(venue_id, section, m.group("wine").replace(" - (", " ("), cm.group("prod"), f"{t} | {nxt}",
                        _price(m.group("bottle")), glass=_price(m.group("glass")) if m.group("glass") else None,
                        region=cm.group("region")))
    return rows


# ==========================================================================
# Pescara
# ==========================================================================
EURO_BEFORE = re.compile(r"€\s?(?P<price>\d{1,4}(?:[.,]\d{2})?)")


def _hawaii_lines(raw: bytes, start_rx: str, stop_rx: str) -> list[str]:
    lines = _html_lines(raw)
    a = next((i for i, l in enumerate(lines) if re.fullmatch(start_rx, l)), len(lines))
    b = next((i for i in range(a + 1, len(lines)) if re.match(stop_rx, lines[i])), len(lines))
    return lines[a + 1:b]


def n26s_hawaii(venue_id: str, raw: bytes) -> list[WineRow]:
    """Hawaii Pescara, menu page, block 'Carta vini Hawaii' (up to the
    MUULab terrace block): 'Producer - Wine' / '€ 33'."""
    rows = []
    for section, grp, m in _price_groups(_hawaii_lines(raw, r"Carta vini Hawaii", r"Terrazza\s+[—–-]\s+MUULab"),
                                         EURO_BEFORE):
        body = " ".join(grp)
        producer, wine = _first_sep(body, (" - ", " – "))
        rows.append(_mk(venue_id, section, wine, producer, f"{body} | {m.group(0)}", _price(m.group("price"))))
    return rows


def n26s_muulab(venue_id: str, raw: bytes) -> list[WineRow]:
    """MUULab Riviera (terrace of Hawaii Pescara, same page), block 'Carta
    vini MUULab Riviera': '[Grape/area -] Wine - Producer' / '€ 40' (the
    producer is the last part; 'Metodo classico'/'Champagne' after it are
    dropped). The three 'Coravin al calice' wines are skipped (Paolo)."""
    rows = []
    for section, grp, m in _price_groups(_hawaii_lines(raw, r"Carta vini MUULab Riviera", r"Allergeni$"), EURO_BEFORE):
        if _bad_section(section):
            continue
        body = " ".join(grp)
        parts = [x.strip() for x in re.split(r"\s+[-–]\s+", body)]
        if len(parts) < 2:
            continue
        producer = re.sub(r"(?i)\s+(?:metodo classico|champagne|vintage)\b.*$|\s+\d{3}me$", "", parts[-1])
        producer = re.sub(rf"\s+{YEAR}$", "", producer)
        wine = " ".join(parts[1:-1]) if len(parts) > 2 else parts[0]
        region = parts[0] if len(parts) > 2 else None
        rows.append(_mk(venue_id, section, wine, producer, f"{body} | {m.group(0)}", _price(m.group("price")),
                        grapes=region))
    return rows


TC_LABELS = {"DUCA MINIMO", "HANNIBAL", "MAGNOLIA", "AGNES", "ANIMA", "VOLA VOLÈ", "VOLA VOLE"}


def n26s_teatro_carni(venue_id: str, raw: bytes) -> list[WineRow]:
    """Teatro delle Carni (Italian menu page, 'Cantina' tab): one line per
    wine then '€ 18,00', in several shapes: 'Wine - Producer', 'PRODUCER -
    Wine', 'Producer LABEL - Appellation', 'LABEL - Producer - Appellation',
    'Wine … Producer' (producer learnt from the dashed lines), 'Château X 2015
    Appellation', 'Wine di Producer'. Draught wine (alla spina) and glasses
    skipped; lines whose only name is an upper-case label (Duca Minimo, …) or
    a generic wine (Prosecco Rebuli) have no producer and are dropped (Paolo).
    Stops at Amari."""
    lines = _html_lines(raw)
    a = next((i for i, l in enumerate(lines) if l == "Vini Rosati"), len(lines))
    items = [(sec, " ".join(g), m) for sec, g, m in
             _price_groups(lines, re.compile(r"€\s?(?P<price>\d{1,4},\d{2})"), a, re.compile(r"^Amari$"),
                           lambda t: bool(re.match(r"(?i)vini |bordolesi|sud italia|veneto|toscana|le nostre", t)))]
    known = {"Torre dei Beati", "Tenuta di Fessina", "Terra D'Aligi", "Zaccagnini", "C Marcelli", "S Michael Eppan",
             "Oasi degli Angeli", "Fantini Farnese", "Farnese", "Mattoni Walter", "Quintarelli Giuseppe", "Pepe",
             "Valentini", "Pasetti", "Zymè", "Cà Rugate", "Contesa", "Tenuta Ulisse"}
    for _, body, _ in items:
        parts = [x.strip() for x in re.split(r"\s+[-–]\s+", body)]
        if len(parts) == 2 and not _upper(parts[0]) and not _appellation(parts[1]):
            known.add(parts[1])
    rows = []
    for sec, body, m in items:
        parts = [x.strip() for x in re.split(r"\s+[-–]\s+", body)]
        producer, wine = None, body
        if len(parts) == 3 and _upper(parts[0]):
            producer, wine = parts[1], f"{parts[0].title()} {parts[2]}"
        elif len(parts) == 3:
            producer, wine = parts[1], f"{parts[0]} {parts[2]}"
        elif len(parts) == 2 and not _upper(parts[0]) and re.search(r"(?i)\b(?:doc|docg|igt|igp|dop)\b", parts[1]) \
                and not re.search(r"(?i)\b(?:doc|docg|igt|igp|dop)\b", parts[0]):
            um = re.match(r"^(?P<prod>.*?)\s*(?P<label>(?:[A-ZÀ-Ý&’'][A-ZÀ-Ý&’'.]+\s?)+(?:&\s(?:[A-Z]+\s?)+)?)$", parts[0])
            if um and um.group("prod"):
                producer, wine = um.group("prod"), f"{um.group('label').strip().title()} {parts[1]}"
            else:
                producer, wine = parts
        elif len(parts) == 2:
            um = re.match(r"^(?P<prod>.*?)\s*(?P<label>(?:[A-ZÀ-Ý&’'][A-ZÀ-Ý&’'.]+\s?)+)$", parts[0])
            if _upper(parts[0]):
                if parts[0].strip() in TC_LABELS:
                    continue
                producer, wine = parts[0].title(), parts[1]
            elif um and um.group("prod") and len(um.group("label").strip()) > 3:
                producer, wine = um.group("prod"), f"{um.group('label').strip().title()} {parts[1]}"
            else:
                wine, producer = parts
                pm = re.match(r"^(\S+(?:\s+\S+)?)\s+([A-Z][a-z].*)$", producer)
                if producer.split()[0] in ("Pasetti",) and pm:
                    producer, wine = pm.group(1), f"{wine} {pm.group(2)}"
        else:
            hit = next((k for k in sorted(known, key=len, reverse=True) if re.search(rf"[\s.]{re.escape(k)}$", body)), None)
            pre = next((k for k in sorted(known, key=len, reverse=True) if body.startswith(k + " ")), None)
            cm = re.match(rf"^(Ch[âa]teau [^\d]+?|Clos \S+|Vieux Ch[âa]teau \S+|Grand Vin de .+?)\s+({YEAR}.*)$", body)
            dm = re.search(r"\s+di\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)$", body)
            if hit:
                producer, wine = hit, body[:-len(hit)].strip(" .")
            elif pre:
                producer, wine = pre, body[len(pre):].strip()
            elif cm:
                producer, wine = cm.group(1), body
            elif dm:
                producer, wine = dm.group(1), body[:dm.start()]
            else:
                tm = re.search(r"\s((?:[A-Z][\w'’]+\s?){1,3})$", body)
                if tm and not _appellation(tm.group(1)) and not re.search(r"(?i)\b(?:ris|doc|igt|bio|sup)\b", tm.group(1)) \
                        and len(body.split()) > len(tm.group(1).split()) + 1 and not re.search(r"(?i)prosecco", body):
                    producer, wine = tm.group(1).strip(), body[:tm.start()]
        if not producer or _bad_section(sec):
            continue
        rows.append(_mk(venue_id, sec, wine, producer, f"{body} | {m.group(0)}", _price(m.group("price"))))
    return rows


def _caps_lead(name: str) -> tuple[str | None, str]:
    """'TORRE DEI BEATI Montepulciano DOC' -> ('Torre Dei Beati', 'Montepulciano DOC')."""
    m = re.match(r"^((?:[A-ZÀ-Ý0-9&’'.\-]{2,}|DE|DI|DEI|DEL|ET|E|DA|LA|LE)(?:\s+(?:[A-ZÀ-Ý0-9&’'.\-]{2,}|DE|DI|DEI|DEL|ET|E|"
                 r"DA|LA|LE|D’\S+|D'\S+))*)\s+(\S.*)$", name)
    if not m or not re.search(r"[A-ZÀ-Ý]{3}", m.group(1)) or re.fullmatch(r"DOCG?|IGT|AOC", m.group(1)):
        return None, name
    return m.group(1).title().replace("’S", "’s"), m.group(2)


def n26s_barmixer(venue_id: str, raw: bytes) -> list[WineRow]:
    """Bar Mixer (menu page): 'PRODUCER Wine' / '25,00' / '€' / 'grapes -
    Region 2023'. The producer is the upper-case lead; entries without it
    (eleven Piedmont labels in the reds) are dropped, as are the dessert
    wines sold by the glass ('/cal.'), as Paolo asks."""
    lines = _html_lines(raw)
    a = next((i for i in range(40, len(lines)) if lines[i] == "Bollicine"), len(lines))
    rows, section = [], "?"
    for i in range(a, len(lines) - 2):
        t = lines[i]
        if lines[i + 1:i + 3] and re.fullmatch(r"\d{1,4},\d{2}", lines[i + 1]) and lines[i + 2] == "€":
            desc = lines[i + 3] if i + 3 < len(lines) else ""
            if "/cal" in desc or _bad_section(section) or re.search(r"(?i)dessert", section):
                continue
            producer, wine = _caps_lead(t)
            if not producer:
                continue
            ym = re.search(rf"({YEAR}|s\.a\.)\s*$", desc)
            grapes = desc.split(" - ")[0] if " - " in desc else None
            rows.append(_mk(venue_id, section, wine, producer, f"{t} | {lines[i + 1]} € | {desc}", _price(lines[i + 1]),
                            year=ym.group(1) if ym else "", grapes=grapes))
        elif re.fullmatch(r"Bollicine|Champagne|Vini [A-Z][\w ]+", t):
            section = t
            if t.startswith("Vini da Dessert"):
                break
    return rows


def n26s_alcyone(venue_id: str, raw: bytes) -> list[WineRow]:
    """Alcyone Beach Club: lower-case list under CHAMPAGNE / BOLLE / BIANCHI /
    ROSATI / ROSSI. Champagne items 'champagne … (producer)' + notes + 'N €
    al calice' + 'N € bottiglia'; elsewhere producer lines 'producer
    (region)' followed by 'wine (grapes)' / 'N €' items. Appellation headers
    (alta langa, crémant) are not producers; a producer in brackets after the
    wine wins ('langhe chardonnay ampelio (fontanafredda)'). Items without a
    producer (Vigna Gatinera, …) are dropped; glass prices ignored; the wine
    map image is not read."""
    lines = _html_lines(raw)
    a = next((i for i, l in enumerate(lines) if l == "CHAMPAGNE"), len(lines))
    price_rx = re.compile(r"(?P<price>\d{1,4}(?:/\d{1,4})?)\s*€(?:\s*bottiglia)?")
    rows, section, producer, pending = [], "?", None, []
    for t in lines[a:]:
        if re.fullmatch(r"CHAMPAGNE|BOLLE|BIANCHI|ROSATI|ROSSI|DOLCI|PASSITI|VINI DOLCI", t):
            section, producer, pending = t.title(), None, []
            continue
        if re.match(r"(?i)copyright|©|privacy|seguici", t):
            break
        if "al calice" in t:
            continue
        m = price_rx.fullmatch(t)
        if not m:
            pending.append(t)
            continue
        if not pending:
            continue
        if section == "Champagne":
            item = pending[0]
            pm = re.search(r"\(([^()]+)\)\s*$", item)
            prod, wine = (pm.group(1), item[:pm.start()]) if pm else (None, item)
        else:
            if len(pending) >= 2:
                head = re.sub(r"\s*\([^()]*\)\s*$", "", pending[-2]).strip()
                cm = re.match(r"(?i)cr[ée]mant\s+(.+)", head)
                producer = cm.group(1) if cm else (None if re.match(r"(?i)alta langa|cr[ée]mant$", head) else head)
            item = pending[-1]
            prod, wine = producer, item
            pm = re.search(r"\(([^()]+)\)\s*$", item)
            if pm and not re.search(r"\d|%|magnum|\blt\b|mesi|riserva|" + "|".join(sorted(GRAPE_WORDS)), pm.group(1).lower()):
                prod, wine = pm.group(1), item[:pm.start()]
            if not prod and re.match(r"fontanafredda\b", item):
                prod, wine = "fontanafredda", item[len("fontanafredda"):]
        pending = []
        wine, grapes = re.sub(r"\s*\(([^()]*)\)\s*$", "", wine).strip(), (re.search(r"\(([^()]*)\)\s*$", wine) or [None, None])[1]
        if not prod or re.fullmatch(r"(?i)no name", wine) or _bad_section(section):
            continue
        fmt = 1500 if re.search(r"(?i)magnum", item) else 1000 if re.search(r"1\s?lt", item) else None
        prices = m.group("price").split("/")
        wine = wine.strip(" –-")
        wine = wine[:1].upper() + wine[1:]
        rows.append(_mk(venue_id, section, wine, prod.title(), f"{item} | {t}", _price(prices[0]), fmt=fmt,
                        grapes=grapes))
        if len(prices) == 2:
            rows.append(_mk(venue_id, section, wine, prod.title(), f"{item} | {t}", _price(prices[1]),
                            fmt=1500, grapes=grapes))
    return rows


def n26s_woo_wine_dash(venue_id: str, raw: bytes) -> list[WineRow]:
    """Oishi Sushi (WooCommerce 'Carta vini' sub-categories, fetched with the
    "woo_loop" fetcher): titles 'WINE – PRODUCER (B|R|ROSATO)'; the colour
    code gives the section. Beer category not fetched; a wine listed in two
    sub-categories is counted once (post id); titles without a dash have no
    producer (kept, not counted)."""
    from .region_centro_sud import _pages, _price_any
    rows, seen = [], set()
    colours = {"B": "Bianchi", "R": "Rossi", "ROSATO": "Rosati", "BOLLICINE": "Bollicine"}
    for pg in _pages(raw):
        cat = pg.get("url", "").rstrip("/").split("/page/")[0].rsplit("/", 1)[-1].replace("-", " ").title()
        for it in _soup(pg["html"]).select("li.product"):
            pid = next((c for c in it.get("class", []) if c.startswith("post-")), None)
            if pid in seen:
                continue
            seen.add(pid)
            t = it.select_one(".woocommerce-loop-product__title, h2, h3")
            if not t:
                continue
            title = clean_space(t.get_text(" "))
            pe = it.select_one(".price ins .amount, .price .amount")
            price = _price_any(pe.get_text(" ")) if pe else None
            cm = re.search(r"\(([A-Z]+)\)\s*$", title)
            body = title[:cm.start()].strip() if cm else title
            section = colours.get(cm.group(1), cat) if cm else cat
            if cat in ("Champagne", "Franciacorta", "Altri Spumanti", "Trentino") and section in ("Bianchi", "Rosati"):
                section = "Bollicine" if cat != "Champagne" else "Champagne"
            parts = [x.strip() for x in re.split(r"\s+[–—-]\s+", body)]
            producer, wine = (parts[-1], " ".join(parts[:-1])) if len(parts) >= 2 else (None, body)
            rows.append(_mk(venue_id, section, _title(wine), _title(producer) if producer else None,
                            f"{title} | {price} | {cat}", price, region=cat))
    return rows


TAV_ITEM = re.compile(r"^(?P<wine>\S.*?)\s*(?P<abv>\d{1,2}(?:,\d)?\s*%\s*Vol\.?)?(?:\s{2,}|\s+)(?P<price>\d{2,4})$")


def n26s_taverna_antica(venue_id: str, raw: bytes) -> list[WineRow]:
    """La Taverna Antica ('La Cantina' PDF, two columns per page): producer
    headers 'Producer Town (Prov)' / 'Producer (Region)', items 'Wine 14%Vol.
    price'. Glasses and the Prosecco block without producer skipped (Paolo).
    A price alone on the next line is joined to the item before it."""
    from .region_extra import _pages, _split_columns
    rows = []
    for page in _pages(raw):
        lines = [l.strip() for l in _split_columns(page, at=66) if l.strip()]
        section, producer, last = "?", None, None
        for t in lines:
            if re.fullmatch(r"(?i)bollicine|vini (?:bianchi|rossi|rosati|dolci)|vini al calice|calici|dessert.*", t):
                section, producer = t, None
                continue
            if re.fullmatch(r"\d{2,4}", t) and last is not None and last.price_bottle is None:
                last.price_bottle = _price(t)
                last.flags = [f for f in last.flags if f != "price_missing"]
                continue
            m = TAV_ITEM.match(t)
            if m and (m.group("abv") or "%" not in t):
                if not producer or _bad_section(section):
                    continue
                last = _mk(venue_id, section, m.group("wine"), producer, t, _price(m.group("price")))
                rows.append(last)
                continue
            if re.search(r"%\s*Vol", t):
                if producer and not _bad_section(section):
                    last = _mk(venue_id, section, re.sub(r"\s*\d{1,2}(?:,\d)?\s*%\s*Vol\.?.*$", "", t), producer, t, None)
                    rows.append(last)
                continue
            hm = re.match(r"^(?P<p>.+?)\s+(?:[A-Z][\w.’' ]+\s)?\((?:[A-Z][a-z]|[a-z]{2}\)|[A-Z][a-z]+)", t)
            if re.search(r"\((?:[A-Za-z]{2}|[A-Z][a-z]+(?: [A-Z][a-z]+)*)\)$", t) and len(t) < 70:
                producer = re.sub(r"\s*\([^()]*\)$", "", t)
                producer = re.sub(r"^(?:Azienda Agricola|Cantina|Cantine)\s+", "", producer)
                # 'Cataldi Madonna Ofena (Aq)': drop the town before the province
                if re.search(r"\([A-Za-z]{2}\)$", t):
                    town = next((w for w in ("S.Martino sulla", "Castiglione a", "Torano Nuovo", "Loreto Aprutino",
                                             "Francavilla al", "Spoltore") if " " + w in producer), None)
                    words = producer.split()
                    producer = producer.split(" " + town)[0] if town else " ".join(words[:-1]) if len(words) >= 2 \
                        else producer
                continue
            if t.startswith("(") or len(t) > 60:
                continue
    return rows


# ==========================================================================
# Abruzzo outside Pescara
# ==========================================================================
PRICE_TAIL_ITEM = re.compile(r"^(?P<wine>\S.*?)\s{2,}(?:€\s*)?(?P<price>\d{1,4}(?:[.,]\d{2})?)\s*€?$")


def n26s_item_producer_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Da Stefano: 'Wine LABEL [2020]   price' then 'Producer (PROV)' on the
    next line. Upper-case centred lines are sections, flush-left upper-case
    lines regions; running headers ('Da Stefano …', 'Pag N') ignored; the
    'Vino al calice' block skipped."""
    lines = [l for l in _pdf_lines(raw)]
    rows, section, region = [], "?", None
    i = 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        i += 1
        if not s or re.match(r"(?i)pag \d+$|da stefano\b", s):
            continue
        m = PRICE_TAIL_ITEM.match(s)
        if not m:
            if _upper(s) and len(s) < 40:
                if len(line) - len(line.lstrip()) > 10:
                    section = s.title() if not re.fullmatch(r"ABRUZZO|ITALIA|D’ITALIA|DEL MONDO", s) else section
                else:
                    region = s.title()
            continue
        j = i
        while j < len(lines) and not lines[j].strip():
            j += 1
        nxt = lines[j].strip() if j < len(lines) else ""
        if not nxt or PRICE_TAIL_ITEM.match(nxt) or _upper(nxt) or re.match(r"(?i)pag \d", nxt):
            producer = None
        else:
            producer = re.sub(r"\s*\([^()]*\)\s*$", "", nxt)
            i = j + 1
        if _bad_section(section, s) or not producer:
            continue
        rows.append(_mk(venue_id, section, m.group("wine"), producer.replace("ﬁ", "fi"), f"{s} | {nxt}",
                        _price(m.group("price")), region=region))
    return rows


def n26s_bullet_cards(venue_id: str, raw: bytes) -> list[WineRow]:
    """Abate Pizzeria (home page, 'Carta dei vini'): 'Wine | 25€' then
    '• Producer[, style] [2021]' / '• grapes' / '• 12% vol.' / '• Region' and
    a tasting note. Sections BOLLE ITALIANE, CHAMPAGNE, BIANCHI, ROSATI,
    ROSSI; the 'Al calice' block (wines already among the bottles) and the
    coffee/amari/spirits part are skipped (Paolo)."""
    lines = _html_lines(raw)
    a = next((i for i, l in enumerate(lines) if l in ("BOLLE ITALIANE",) and i > 50), len(lines))
    rows, section = [], "?"
    for i in range(a, len(lines)):
        t = lines[i]
        if re.match(r"(?i)caff[eè]|amari|distillati", t) and _upper(t):
            break
        if _upper(t) and len(t) < 30 and not re.search(r"\d", t):
            section = t.title()
            continue
        m = re.match(r"^(?P<wine>.+?)\s*\|\s*(?P<price>\d{1,4}(?:[.,]\d{1,2})?)\s*€$", t)
        if not m:
            continue
        bullets = []
        for x in lines[i + 1:i + 6]:
            if not x.startswith("•"):
                break
            bullets.append(x.lstrip("• ").strip())
        if not bullets:
            continue
        prod = bullets[0]
        ym = re.search(rf"\b({YEAR})\b", prod)
        prod = re.split(r",\s*|\s+(?=\d{4})", prod)[0].strip()
        grapes = bullets[1] if len(bullets) > 1 and "%" not in bullets[1][-5:] else None
        region = bullets[-1] if len(bullets) >= 4 else None
        rows.append(_mk(venue_id, section, m.group("wine"), prod, " | ".join([t] + bullets), _price(m.group("price")),
                        year=ym.group(1) if ym else "", grapes=grapes, region=region))
    return rows


def n26s_producer_header_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Giangi (drinks menu 'Inverno 2026', 'Carta dei vini' pages): type
    sections (Vini Bianchi/Rosati/Rossi, Bollicine), region lines after a
    blank line, PRODUCER lines, then 'WINE   € 22,00' items (a name may wrap
    onto the price line). Beers, glasses and spirits are outside the wine
    pages; '10 Vendemmie Rosso' is dropped (no producer, Paolo)."""
    lines = _pdf_lines(raw)
    a = next((i for i, l in enumerate(lines) if l.strip() == "Carta dei vini"), len(lines))
    rows, section, region, producer, blank, prev, carry = [], "?", None, None, True, None, ""
    for line in lines[a + 1:]:
        t = clean_space(line)
        if not t:
            blank = True
            continue
        m = re.match(r"^(?P<wine>.*?)\s*€\s*(?P<price>\d{1,4},\d{2})$", t)
        if re.fullmatch(r"Vini \w+|Bollicine|Champagne|Vini dolci.*|Distillati.*|Amari.*", t):
            section, region, producer, prev = t, None, None, "section"
            if re.match(r"(?i)distillati|amari", t):
                break
        elif m:
            wine = clean_space(carry + " " + m.group("wine"))
            carry = ""
            if producer and not re.match(r"(?i)10 vendemmie", wine):
                rows.append(_mk(venue_id, section, _title(wine), producer.title(), f"{producer} | {t}",
                                _price(m.group("price")), region=region))
            prev = "item"
        elif blank or prev == "section":
            region, producer, prev = t.title(), None, "region"
        elif prev == "producer":
            carry, prev = t, "carry"                       # 'BOSCHEDOR FRANCIACORTA DOCG' / 'EXTRA BRUT … € 40,00'
        else:
            producer, prev = t, "producer"
        blank = False
    return rows


APPELL_WORDS = re.compile(r"(?i)\b(?:doc|docg|dop|igt|igp|aoc|metodo|brut|nature|extra|pas dos|cremant|crémant|trento|"
                          r"valdobbiadene|prosecco|franciacorta|saten|rosato|rosè|rosé|bianco|rosso|riserva|superiore|"
                          r"orange|frizzante|millesimato|vin\b|blanc|noir|cerasuolo|montepulciano|trebbiano|pecorino)\b")


def _which_producer(a: str, b: str) -> tuple[str, str]:
    """Two halves of 'X - Y': -> (producer, wine). The producer is the half
    without wine words; when both (or neither) look like names, the second."""
    sa = len(APPELL_WORDS.findall(a)) + (2 if _grapey(a) else 0) + len(YEAR_RX.findall(a))
    sb = len(APPELL_WORDS.findall(b)) + (2 if _grapey(b) else 0) + len(YEAR_RX.findall(b))
    if sb > sa:
        return a, b
    return b, a


def n26s_fermenta(venue_id: str, raw: bytes) -> list[WineRow]:
    """Fermenta (page 'Vini'): items 'Wine [year] - Producer' / 'Producer -
    Wine' / 'Wine , Appellation , Producer' (separators vary), an optional
    grapes line, then '€ 38'. The producer is the part without appellation
    words (heuristic, see _which_producer). Glass sections and the eight
    ciders skipped (Paolo)."""
    lines = _html_lines(raw)
    a = next((i for i, l in enumerate(lines) if l == "BOLLICINE"), len(lines))
    rows = []
    for section, grp, m in _price_groups(lines, re.compile(r"€\s?(?P<price>\d{1,4}(?:[.,]\d{1,2})?)"), a,
                                         re.compile(r"(?i)^(?:sidr[oi]|cider|birre|distillati|amari)$"),
                                         lambda t: bool(re.match(r"(?i)vini |bollicine|ancestrali|cerasuolo /|rose wines|"
                                                                 r"red wines|white wines|champagne|campania$|liguria$|"
                                                                 r"marche$|sicilia$|trentino|piemonte$|lombardia$|"
                                                                 r"toscana$|veneto$|friuli|puglia$|sardegna$", t))):
        if _bad_section(section) or re.search(r"(?i)sidr|cider", section):
            continue
        head = grp[0]
        if len(grp) >= 2 and not re.search(r"\s[-–,/]\s?|\s,", head) and not _grapey(grp[1]) and \
                not re.search(r"%", grp[1]):
            head = f"{grp[1]} - {head}"                 # 'Podere della Torre' / 'Cococciola , bianco frizzante…'
        parts = [x.strip() for x in re.split(r"\s+[-–]\s*|\s*,\s+|\s+,\s*|\s+/\s+", head) if x.strip()]
        if len(parts) < 2:
            continue
        cands = [p for p in parts if not APPELL_WORDS.search(p) and not _grapey(p) and not YEAR_RX.search(p)
                 and not re.fullmatch(r"(?i)nd|bio|vin biologique", p)]
        if len(parts) == 2:
            producer, wine = _which_producer(parts[0], parts[1])
        elif cands:
            producer = cands[-1]
            wine = " ".join(p for p in parts if p != producer)
        else:
            continue
        producer = re.sub(rf"\s*{YEAR}$|\s+-\s*ND$", "", producer).strip()
        rows.append(_mk(venue_id, section, wine, producer, " | ".join(grp + [m.group(0)]), _price(m.group("price"))))
    return _dedupe_wine(rows)


def n26s_padella(venue_id: str, raw: bytes) -> list[WineRow]:
    """Dalla Padella alla Brace: 'PRODUCER | REGION' header lines, items
    'Wine [2020] 12,5% CH-PN | 35 €' (Magnum / Jeroboam in the name give the
    format; the grape codes and abv are dropped). Sections bollicine,
    bianchi, rossi, rosati; 'al calice' and 'bevande' skipped (Paolo); the
    two Leclapart listed twice are counted once."""
    lines = _html_lines(raw)
    a = next((i for i, l in enumerate(lines) if l == "bollicine"), len(lines))
    rows, section, producer, region = [], "?", None, None
    for t in lines[a:]:
        if re.fullmatch(r"bollicine|bianchi|rossi|rosati|al calice|bevande|dolci|passiti", t):
            section = t.title()
            if t in ("al calice", "bevande"):
                break
            continue
        hm = re.match(r"^(?P<p>[^|]+?)\s*\|\s*(?P<r>[^|€]+)$", t)
        if hm and _upper(hm.group("p")):
            producer, region = hm.group("p").title(), hm.group("r").strip(" “”\"").title()
            continue
        m = re.match(r"^(?P<wine>.+?)\s*\|\s*(?P<price>\d{1,4}(?:[.,]\d{2})?)\s*€$", t)
        if not m or not producer:
            continue
        wine = m.group("wine")
        fmt = 3000 if re.search(r"(?i)j[ée]roboam", wine) else 1500 if re.search(r"(?i)magnum", wine) else None
        wine = re.sub(r"(?i)\s*\b(?:magnum|j[ée]roboam)\b", "", wine)
        wine = re.sub(r"\s+\d{1,2}(?:[.,]\d)?\s*%.*$", "", wine)        # '12,5% CH-PN'
        wine = re.sub(r"\s+(?:[A-Z]{2}(?:-[A-Z]{2})*)$", "", wine)
        rows.append(_mk(venue_id, section, wine, producer, t, _price(m.group("price")), region=region, fmt=fmt,
                        year=(YEAR_RX.search(m.group("wine")) or [""])[0] if YEAR_RX.search(m.group("wine")) else ""))
    return _dedupe_wine(rows)


MP_ITEM = re.compile(r"^(?P<wine>\S.*?)\s{2,}(?P<year>\d{4,5}|s\.a\.?|n\.v\.?)\s+(?P<region>\S.*?)\s{2,}€\s*(?P<price>\d{1,4}(?:\.\d{3})*,\d{2})$",
                     re.I)


def n26s_materia_prima(venue_id: str, raw: bytes) -> list[WineRow]:
    """Materia Prima: centred type sections (BOLLICINE ITALIANE, BIANCHI
    REGIONALI, ROSSI ESTERI…), PRODUCER header lines, items 'Wine  2019
    Region  € 45,00' followed by a grapes line. Typos in the year column are
    repaired: '20241' -> 2024; a year inside the name ('IGT 2026') is not the
    vintage."""
    rows, section, producer = [], "?", None
    lines = _pdf_lines(raw)
    for i, line in enumerate(lines):
        s = line.strip()
        if not s:
            continue
        m = MP_ITEM.match(s)
        if m:
            if not producer or _bad_section(section):
                continue
            y = m.group("year")
            y = y[:4] if re.fullmatch(r"\d{5}", y) else y
            wine = re.sub(rf"\s+{YEAR}$", "", m.group("wine"))           # 'Vigneti delle Dolomiti IGT 2026'
            nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
            grapes = nxt if nxt and not MP_ITEM.match(nxt) and not _upper(nxt) else None
            fmt = 1500 if re.search(r"(?i)magnum|1,5", wine) else 375 if re.search(r"0,375", wine) else None
            rows.append(_mk(venue_id, section, wine, producer, f"{s} | {grapes or ''}", _price(m.group("price")),
                            year=y, region=m.group("region").strip(), grapes=grapes, fmt=fmt))
            continue
        if _upper(s) and len(s) < 60:
            if len(line) - len(line.lstrip()) > 20:
                section, producer = s.title(), None
            else:
                producer = s.title().replace("’S", "’s")
    return rows


ARDEMUS_PRODUCERS = [
    "Vignamadre", "Illuminati", "Iluminati", "Illumininati", "Torre Zambra", "Pasetti", "Peter Zemmer",
    "Giannicola Di Carlo", "Marchesi De Cordano", "Marchesi dè Cordano", "Marchesi Dè Cordano", "Lunaria", "Massolino",
    "Faraone", "Famiglia Febo", "Cataldi Madonna", "Marramiero", "Rosarubra", "Barba", "Villa Antinori", "Antinori",
    "Monteselva", "Roveri", "Praesidium", "Torre dei beati", "Torre dei Beati", "Chiarieri", "Tenuta del Priore",
    "Poggio Torselli", "POGGIO TORSELLI", "Tenuta San Guido", "Masciarelli", "Orsogna", "Murari", "abbona", "Tiezzi",
    "Emidio Pepe", "Valle Martello", "Tenuta Viglione", "Tenuta Ulisse", "Bernardi", "Paul Chollet",
    "Alessio Brandolini", "MasoMartis", "Mosnel", "Forest-Mariè", "Moet e Chandon", "Ruinart", "Laurent-Perrier",
]


def n26s_ardemus(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ardemus (Wix page 'services-3'): '- Montepulciano Malandrino DOC Cataldi
    Madonna 14%Vol. - Bottiglia 27€' with the producer anywhere in the line;
    found by name from the producers printed in this list (ARDEMUS_PRODUCERS).
    Lines without a known producer (five reds, Paolo) are dropped."""
    lines = _html_lines(raw)
    a = next((i for i, l in enumerate(lines) if l == "ROSSI"), len(lines))
    # join prices split on their own line ('Bottiglia 27' / '€', broken words 'LU C' / 'ò' / 'RI DOC…')
    text, buf = [], ""
    for t in lines[a:]:
        if t in ("I NOSTRI VINI", "SEDE LEGALE"):
            break
        if re.fullmatch(r"ROSSI|ROSATI|Bianchi|Bollicine", t) or t.startswith("-") or t.startswith("Montepulciano"):
            if buf:
                text.append(buf)
            buf = t
        else:
            buf += ("" if len(t) <= 2 or len(buf.split()[-1]) <= 2 else " ") + t
    if buf:
        text.append(buf)
    rows, section = [], "?"
    names = sorted(ARDEMUS_PRODUCERS, key=len, reverse=True)
    for t in text:
        if re.fullmatch(r"ROSSI|ROSATI|Bianchi|Bollicine", t):
            section = t.title()
            continue
        m = re.match(r"^-?\s*(?P<body>.+?)\s*-?\s*Bottiglia\s*(?P<price>\d{1,4})\s*€?$", t)
        if not m:
            continue
        body = re.sub(r"(?i)\bvol\.?\s*\d{1,2}(?:[.,]\d)?\s*%?|\b\d{1,2}(?:[.,]\d)?\s*%\s*(?:vol\.?)?|"
                      r"\b\d{1,2}(?:[.,]\d)?\s+vol\.?|\b\d{1,2}(?:[.,]\d)?\s*$", " ", m.group("body"))
        body = clean_space(re.sub(r"(?i)\bvol\.?", "", body)).strip(" -.,")
        prod = next((n for n in names if re.search(rf"(?<!\w){re.escape(n)}(?!\w)", body)), None)
        if not prod:
            continue
        wine = clean_space(re.sub(rf"(?<!\w){re.escape(prod)}(?!\w)", " ", body, count=1))
        prod = {"Iluminati": "Illuminati", "Illumininati": "Illuminati", "abbona": "Abbona", "POGGIO TORSELLI": "Poggio Torselli",
                "Torre dei beati": "Torre dei Beati", "Marchesi dè Cordano": "Marchesi De Cordano",
                "Marchesi Dè Cordano": "Marchesi De Cordano", "Moet e Chandon": "Moët & Chandon"}.get(prod, prod)
        rows.append(_mk(venue_id, section, wine, prod, t, _price(m.group("price"))))
    return rows


SPONT_PRICE = re.compile(r"_\s*(?P<price>\d{1,4})\s*(?:\([^()]*\))?\s*$|\)\s*(?P<p2>\d{2,3})$|\s(?P<p3>\d{2,3})$")


def n26s_spontaneo(venue_id: str, raw: bytes) -> list[WineRow]:
    """Spontaneo: one upper-case line per wine 'PRODUCER – WINE … (grapes)
    _price' (a few without dash: 'CHAMPAGNE HOMMAGE 1921 … DAMIEN HUGOT',
    'DOMAINE APFFEL PANDAEMONIUM 2024'); producers after 'CHAMPAGNE '. Region
    and type headings set the section; 'Alla mescita', sweet wine by the glass,
    beers, amari and spirits end the list (Paolo), the cider is dropped.
    Names split over two lines are joined; lines without a price kept with
    price_missing."""
    lines = _html_lines(raw)
    a = next((i for i, l in enumerate(lines) if l == "CARTA DEI VINI"), len(lines))
    joined = []
    for t in lines[a + 1:]:
        if joined and (len(joined[-1]) <= 3 or re.fullmatch(r"_\s*\(.*", t)):
            joined[-1] += " " + t
        else:
            joined.append(t)
    rows, section, region = [], "?", None
    for t in joined:
        if re.match(r"ALLA MESCITA|VINO DOLCE|BIRRE|AMARI", t):
            break
        pm = SPONT_PRICE.search(t)
        if _upper(re.sub(r"\(.*?\)", "", t)) and not pm and " – " not in t and len(t) < 40 and not re.search(r"\d", t):
            if re.fullmatch(r"(?:ABRUZZO )?(?:BIANCHI|ROSSI|ROSATI|BIANCO|ROSSO|BOLLICINE|CERASUOLO E ROSATO)", t):
                section = t.title()
            else:
                region, section = t.title(), section
            continue
        if re.search(r"(?i)\bcidro\b", t):
            continue
        price = next((g for g in (pm.groups() if pm else ()) if g), None)
        body = t[:pm.start()] if pm else t
        body = re.sub(r"\s*_\s*$", "", body).strip()
        gm = re.search(r"\(([^()]*)\)?\s*$", body)
        grapes = gm.group(1) if gm else None
        body = body[:gm.start()].strip() if gm else body
        body = re.sub(r"^CHAMPAGNE\s+", "", body)
        parts = [x.strip() for x in re.split(r"\s*[–_]\s*|\s+-|-\s+", body) if x.strip()]
        if len(parts) >= 2:
            producer, wine = parts[0], " ".join(parts[1:])
        else:
            m2 = re.match(r"^(L[AE] FERME DES CONFLUENCES|BOYER-DE BAR|FABIEN DUVEAU|MARCEL LAPIERRE|WIDMANN|"
                          r"(?:DOMAINE|MAISON|CHATEAU|CELLER|TENUTA|CANTINA)\s+\S+(?:\s+(?:DE|DU|LA|DEL)\s+\S+)?|"
                          r"\S+\s+\S+)\s+(.+)$", body)
            if not m2:
                continue
            producer, wine = m2.group(1), m2.group(2)
            hm = re.match(r"^(.*?)\s+(DAMIEN HUGOT)$", body)
            if hm:
                producer, wine = hm.group(2), hm.group(1)
        rows.append(_mk(venue_id, section, _title(wine), _title(producer), t, _price(price) if price else None,
                        region=region, grapes=grapes))
    return rows


def _gazetteer(name: str, producers: list[str]) -> tuple[str, str | None]:
    """Find a known producer anywhere in a free-text name -> (wine, producer)."""
    for p in sorted(producers, key=len, reverse=True):
        m = re.search(rf"(?<![\w’']){re.escape(p)}(?![\w’'])", name, re.I)
        if m:
            wine = clean_space((name[:m.start()] + " " + name[m.end():]).replace(" – ", " ").strip(" –-"))
            return wine or name, p
    return name, None


PEPE_PRODUCERS = [
    "Lidia & Amato", "Pasetti", "Penfolds", "Manincor", "Fernand Engel", "Pfitscher", "Bishop’s Leap", "Bastianich",
    "dr. Loosen", "j.j.prum", "Emidio Pepe", "Domaine Chanson", "Valentini", "Ulisse", "Centorame", "Torre dei Beati",
    "La Petite Perriere", "La Petite Perrière", "whispering angel", "Tenuta Cerrano", "Villa Matilde", "Tiberio",
    "Argiolas", "Le Ragnaie", "Marchesi di Grésy", "Marchesi di Gresy", "Gruhier", "Cantina Gungui",
    "Domaine Bonnardot", "Tenuta San Guido", "tenuta Fratini", "Oddero", "La Collina dei Ciliegi", "Domaine de Bellene",
    "Lorenzo Accomasso", "Ornellaia", "Masseto", "Petrus", "Hofstätter", "Francois Montand", "Fabrice Bertemés",
    "Ferrari", "Pierre Gimonnet & Fils", "Nicola Gatta", "Ca’ del Bosco", "Bollinger", "Ruinart", "Perrier Jouët",
    "Giulio Ferrari", "Krug", "Dom Pérignon", "Louis Roederer", "Testarossa"]


def n26s_pepe(venue_id: str, raw: bytes) -> list[WineRow]:
    """Pepe (menu page): 'Free-text name with the producer somewhere' /
    '€ 27' under 'Vini bianchi', 'Vini rosati', 'Vini rossi', 'Bollicine'.
    The producer is found by name (PEPE_PRODUCERS, the houses printed in
    this list); the three entries without producer (Viognier and Syrah
    'sicilia biologico', Pinot nero Côte de Nuits Villages Vieilles Vignes)
    and the alcohol-free Riesling are dropped (Paolo). Petrus ('trattativa
    riservata') has no price. Beers, cocktails and spirits are other blocks."""
    lines = _html_lines(raw)
    a = next((i for i, l in enumerate(lines) if l == "Vini bianchi"), len(lines))
    rows = []
    for section, grp, m in _price_groups(lines, re.compile(r"€\s?(?P<price>\d{1,3}(?:\.\d{3})?|\d{1,4})|Trattativa riservata"),
                                         a, re.compile(r"^Birre$"), lambda t: t in ("Vini bianchi", "Vini rosati",
                                                                                     "Vini rossi", "Bollicine")):
        name = grp[-1]
        if re.search(r"(?i)alcohol free|analcol", name):
            continue
        wine, producer = _gazetteer(name, PEPE_PRODUCERS)
        if not producer:
            continue
        if producer == "Testarossa":
            producer, wine = "Pasetti", name
        if producer in ("Masseto", "Ornellaia", "Petrus") or producer.lower() == "whispering angel":
            wine = name
            producer = {"Masseto": "Masseto", "Ornellaia": "Tenuta dell'Ornellaia", "Petrus": "Château Petrus",
                        "whispering angel": "Château d'Esclans"}.get(producer, producer)
        price = m.group("price") if m.groupdict().get("price") else None
        rows.append(_mk(venue_id, section, wine, producer, f"{name} | {m.group(0)}",
                        _price(price.replace(".", "")) if price else None))
    return rows


RIBOT_PRODUCERS = [
    "Cantina Orsogna", "Orsogna", "La Valentina", "Marramiero", "Jasci & Marchesani", "jasci e marchesani", "Zaccagnini",
    "Cantina Frentana", "Pasetti", "Cataldi Madonna", "Tenuta Ulisse", "Tenute Ulisse", "Torre dei Beati", "Fontefico",
    "Valle Reale", "Torre Raone", "Illuminati", "Fantini", "Emidio Pepe", "Pepe", "Masciarelli", "San Lorenzo",
    "Fonte Cupa", "Dora Sarchese", "San Michele Appiano", "Zorzon", "Conti Bossi Fedrigotti", "Santa Sofia",
    "Poggio Torselli", "Castello di Perno", "Vigne Marina Coppi", "Drei Donà", "Bertani", "Santi", "Zenato", "Masi",
    "Adrian Romet", "Kriter", "Bellavista", "Ca' del Bosco", "Louis Roederer", "Mooiplaas", "Siaurac",
    "Laurent Perrachon", "Domaine Arnoux Père et Fils", "Marina Cvetic"]


def n26s_ribot(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ristorante Ribot ('menu-qr-vini' page): 'Label Producer' or 'Producer
    Label' in free text / '€18.00' / optional appellation line. The producer
    is found by name (RIBOT_PRODUCERS, the houses printed in this list;
    'Marina Cvetic' and 'Cristal' imply Masciarelli and Louis Roederer);
    entries without one (Amarti sempre, BUVOLI R, Trento DOC, Crémant…) are
    dropped and the gin tonics end the list (Paolo)."""
    lines = _html_lines(raw)
    a = next((i for i, l in enumerate(lines) if l == "VINI ROSSI ABRUZZO"), len(lines))
    rows, section = [], "?"
    for i in range(a, len(lines)):
        t = lines[i]
        if re.match(r"(?i)gin ", t):
            break
        if _upper(t) and re.match(r"VINI |BOLLICINE|CHAMPAGNE$", t):
            section = t
            continue
        m = re.fullmatch(r"€(?P<price>\d{1,4}\.\d{2})", t)
        if not m or i == 0:
            continue
        name = lines[i - 1]
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        appell = nxt if re.match(r"(?i)montepulciano|cerasuolo|pecorino|trebbiano|cabernet|merlot", nxt) and \
            not re.fullmatch(r"€.*", nxt) and i + 2 < len(lines) and not lines[i + 2].startswith("€") else ""
        wine, producer = _gazetteer(name, RIBOT_PRODUCERS)
        if not producer and re.search(r"(?i)cristal", name):
            wine, producer = name, "Louis Roederer"
        if not producer:
            continue
        if producer.lower() == "marina cvetic":
            wine, producer = name, "Masciarelli"
        if producer in ("Pepe",):
            producer = "Emidio Pepe"
        producer = {"jasci e marchesani": "Jasci & Marchesani", "Tenute Ulisse": "Tenuta Ulisse",
                    "Orsogna": "Cantina Orsogna"}.get(producer, producer)
        if re.fullmatch(rf"{YEAR}|", wine.strip()):
            wine = clean_space(f"{appell or ('Montepulciano d’Abruzzo' if 'ROSSI ABRUZZO' in section else section.title())} {wine}")
        grp = [name] + ([appell] if appell else [])
        rows.append(_mk(venue_id, section.title(), _title(wine) or _title(name), producer,
                        " | ".join(grp + [m.group(0)]), _price(m.group("price"))))
    return rows


def n26s_woo_tail_producer(venue_id: str, raw: bytes) -> list[WineRow]:
    """Rêver (ristorantereverwine.it, same 'Best Menu Group' WooCommerce as
    Terrazza Calabritto; "woo_loop" fetcher over the type pages): titles
    'Wine Appellation 2019 Producer' with the producer at the end, after the
    year or the DOC/IGT mark when there is one (else region_centro_sud's
    tail-producer heuristic, flag producer_guess). Titles fully in capitals
    rarely carry a producer: kept only when the tail is a learnt producer.
    Products marked 'Esaurito' / out of stock are skipped (Paolo)."""
    from .region_centro_sud import _fix_producer, _pages, _price_any, _tail_producer
    from .shops import _section_from_words
    items, seen = [], set()
    for pg in _pages(raw):
        cat = pg.get("url", "").rstrip("/").rsplit("/", 1)[-1].replace("-", " ")
        for it in _soup(pg["html"]).select("li.product"):
            pid = next((c for c in it.get("class", []) if c.startswith("post-")), None)
            if pid in seen:
                continue
            seen.add(pid)
            t = it.select_one(".woocommerce-loop-product__title, h2, h3")
            if not t or "outofstock" in it.get("class", []):
                continue
            title = clean_space(t.get_text(" "))
            if re.search(r"(?i)esaurit", title + " " + it.get_text(" ")):
                continue
            pe = it.select_one(".price ins .amount, .price .amount")
            items.append((cat, title, _price_any(pe.get_text(" ")) if pe else None))
    known = set()
    for _, title, _ in items:
        m = re.search(rf"(?:{YEAR}|D\.?O\.?C\.?G?\.?|I\.?G\.?[TP]\.?|DOP|AOC)\s+([A-Z][^\d()]+)$", title)
        if m and not _upper(title):
            known.add(m.group(1).strip().lower())
    rows = []
    for cat, title, price in items:
        body = re.sub(r"\((?:\d+\s*ml|magnum)\)", "", title, flags=re.I)
        fmt = 375 if re.search(r"375\s*ml", title) else 1500 if re.search(r"(?i)magnum|1[.,]5\s*l", title) else None
        m = re.search(rf"(?:{YEAR}|D\.?O\.?C\.?G?\.?|I\.?G\.?[TP]\.?|DOP|AOC)\s+([A-Z][^\d()]+)$", body)
        guessed = False
        hit = next((k for k in sorted(known, key=len, reverse=True) if body.lower().endswith(" " + k)), None)
        if m and not _upper(body):
            producer, wine = m.group(1).strip(), body[:m.start(1)].strip()
        elif hit:
            producer, wine = body[-len(hit):], body[:-len(hit)].strip()
        elif not _upper(body):
            wine, producer = _fix_producer(*_tail_producer(body))
            guessed = True
        else:
            producer, wine = None, body
        if producer:
            producer = re.sub(r"\s*\([A-Za-z]{2}\)$", "", producer)
            wine = re.sub(r"\s*\([A-Za-z]{2}\)", "", wine)
        r = _mk(venue_id, _section_from_words(cat, title), _title(wine), _title(producer) if producer else None,
                f"{title} | {price} | {cat}", price, fmt=fmt, guessed=guessed)
        rows.append(r)
    return rows


ESS_ANCHOR = re.compile(r"(?P<abv>\d{1,2},\d{2}\s*%)\s+€?\s*(?P<price>\d{1,4})\s*$")


def n26s_essentia(venue_id: str, raw: bytes) -> list[WineRow]:
    """Essentia (Pescocostanzo) PDF table 'CANTINA | NOME | VARIETA' UVA |
    ANNO | REGIONE | % Al | €' whose cells wrap over the lines above and
    below the price line; a tasting note follows each wine. Cells are
    rebuilt by x position (producer column < 16, name column 16-37). Glass
    sections ('… AL CALICE') skipped (Paolo). Layout is messy: the producer
    and name columns are swapped in a few rows."""
    lines = _pdf_lines(raw)
    rows, section, i = [], "?", 0
    blocks, cur = [], []
    for l in lines:
        if not l.strip():
            if cur:
                blocks.append(cur)
            cur = []
        else:
            cur.append(l)
    if cur:
        blocks.append(cur)
    for b in blocks:
        for l in b:
            if re.fullmatch(r"VINI [A-Z ]+|BOLLICINE|CHAMPAGNE|ROSATI|BIANCHI|ROSSI", l.strip()) \
                    and len(l) - len(l.lstrip()) > 25:
                section = l.strip()
        b = [l for l in b if not re.fullmatch(r"VINI [A-Z ]+|BOLLICINE|CHAMPAGNE|ROSATI|BIANCHI|ROSSI", l.strip())]
        k = next((j for j, l in enumerate(b) if ESS_ANCHOR.search(l)), None)
        if k is None:
            continue
        if _bad_section(section):
            continue
        cells = {"p": [], "n": [], "y": []}
        for j, l in enumerate(b):
            segs = _segments(l)
            if j > k and len(segs) == 1 and (len(segs[0][1]) >= 30 or ":" in segs[0][1]):
                break                                      # tasting note
            if j < k and len(segs) == 1 and len(segs[0][1]) >= 45:
                continue
            for x, t in segs:
                if x < 16:
                    cells["p"].append(t)
                elif x < 35:
                    cells["n"].append(t)
                ym = re.fullmatch(rf"({YEAR})(?:\s*/)?", t)
                if ym and x > 55:
                    cells["y"].append(ym.group(1))
        pm = ESS_ANCHOR.search(b[k])
        producer = clean_space(" ".join(cells["p"]))
        wine = clean_space(" ".join(x for x in cells["n"] if not re.fullmatch(YEAR, x)))
        if not producer or not wine:
            continue
        year = cells["y"][0] if cells["y"] else ""
        if not year:
            ym = YEAR_RX.search(wine)
            year = ym.group(0) if ym else ""
        rows.append(_mk(venue_id, section.title(), _title(wine), _title(producer), " | ".join(x.strip() for x in b[:k + 2]),
                        _price(pm.group("price")), year=year))
    return rows


def _learnt_splitter(names: list[str]):
    """Producer at the start or the end of free-text names, learnt from the
    list itself: whole names of <= 3 capitalised words (an item that is just
    the house: 'La Valentina', 'Emidio Pepe') and heads/tails of 1-3 words
    repeated in two or more names. Returns fn(name) -> (wine, producer,
    guessed); unknown names fall back to ProducerSplitter (guessed)."""
    from collections import Counter
    from .roma import _is_wine_word
    def ok(toks):
        return toks and all(t[:1].isupper() or t.lower() in ("di", "de", "dei", "del", "della", "&", "e", "la", "le")
                            for t in toks) and toks[0][:1].isupper() and toks[-1][:1].isupper() \
            and not any(_is_wine_word(t) and t.lower() not in ("di", "de", "dei", "del", "della", "e") for t in toks) \
            and not any(APPELL_WORDS.search(t) or _k1(t) in GRAPE_WORDS for t in toks)
    heads, tails, known = Counter(), Counter(), set()
    for n in names:
        toks = YEAR_RX.sub(" ", n).split()
        if 1 <= len(toks) <= 3 and ok(toks):
            known.add(" ".join(toks).lower())
        for k in (1, 2, 3):
            if len(toks) > k:
                if ok(toks[-k:]):
                    tails[" ".join(toks[-k:]).lower()] += 1
                if ok(toks[:k]):
                    heads[" ".join(toks[:k]).lower()] += 1
    known |= {t for t, c in tails.items() if c >= 2} | {h for h, c in heads.items() if c >= 2}
    sp = ProducerSplitter(names)

    def split(name: str):
        low = name.lower()
        for k in sorted(known, key=len, reverse=True):
            if low.endswith(" " + k) or low == k:
                return clean_space(name[:len(name) - len(k)]), name[len(name) - len(k):], False
        for k in sorted(known, key=len, reverse=True):
            if low.startswith(k + " "):
                return clean_space(name[len(k):]), name[:len(k)], False
        return sp.split(name)
    return split


ARAGONA_ITEM = re.compile(r"^(?P<name>\S.*?)\s{2,}(?:(?P<year>(?:19|20)\d{2}(?:\s*-\s*(?:19|20)\d{2})?)\s+)?"
                          r"(?P<abv>\d{1,2},\d{1,2}°)\s+(?P<price>\d{1,4}(?:\.\d{3})?,\d{0,2})\s*€?$")


def n26s_aragona(venue_id: str, raw: bytes) -> list[WineRow]:
    """Castello Aragona (PDF 'settembre-ottobre', uploaded 11/2026): 'Label
    Producer   2025   12,50°   20,00 €' (producer first or last) then 'Town
    (Prov) - grapes'. The producer is learnt from the list (_learnt_splitter);
    an item that is only a house name ('La Valentina') takes the grape of the
    sub-section ('I TREBBIANI') as wine. Year '2026' on the Tenute Ulisse
    Merlot is a typo (kept as printed but flagged by the vintage check);
    '1.5l' / '0,375l' give the format."""
    lines = _pdf_lines(raw)
    items, section, sub = [], "?", None
    for i, line in enumerate(lines):
        s = line.strip()
        m = ARAGONA_ITEM.match(s)
        if m:
            nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
            items.append((section, sub, m, nxt))
            continue
        if re.fullmatch(r"(?i)vini (?:bianchi|rosati|rossi)|le bollicine|champagne|vini dolci.*|vini da dessert", s):
            section, sub = s.title(), None
        elif re.match(r"(?:ABRUZZO|ITALIA|FRANCIA|BOLLE|VINI [A-Z ]+)\b", s) and _upper(s) and len(s) < 50:
            sub = s
            if re.match(r"BOLLE|CHAMPAGNE", s):
                section = "Bollicine"
    split = _learnt_splitter([re.sub(r"(?i)\s*\b(?:1[.,]5\s?l|0,375\s?l)\b.*$", "", x[2].group("name")) for x in items])
    rows = []
    for section, sub, m, nxt in items:
        name = m.group("name")
        fmt = 1500 if re.search(r"(?i)1[.,]5\s?l\b|magnum", name) else 375 if re.search(r"0,375", name) else None
        base = re.sub(r"(?i)\s*\b(?:1[.,]5\s?l|0,375\s?l)\b.*$", "", name)
        wine, producer, guessed = split(base)
        if not wine:
            g = re.search(r"\|\s*I\s+([A-Z]+)", sub or "")
            wine = {"TREBBIANI": "Trebbiano d’Abruzzo", "PECORINI": "Pecorino", "MONTEPULCIANI": "Montepulciano d’Abruzzo",
                    "CERASUOLI": "Cerasuolo d’Abruzzo"}.get(g.group(1), g.group(1).title()) if g else (sub or section).title()
        y = (m.group("year") or "").split("-")[0].strip()
        rows.append(_mk(venue_id, section, wine, producer, f"{m.group(0)} | {nxt}", _price(m.group("price")),
                        year=y, fmt=fmt, region=nxt.split(" - ")[0] if " - " in nxt else None, guessed=guessed))
    return rows


def n26s_micchele(venue_id: str, raw: bytes) -> list[WineRow]:
    """Da Micchele (menu.damicchele.it): wine sections 'Bianchi d'Abruzzo' /
    '16 vini' / description, items 'Producer' / 'Wine · Appellation' /
    '18 euro'. The 'Al calice' section (7 wines) is skipped (Paolo)."""
    lines = _html_lines(raw)
    a = next((i for i, l in enumerate(lines) if l == "Al calice" and i + 1 < len(lines) and re.match(r"\d+ vini", lines[i + 1])),
             len(lines))
    rows, section, pending, skip = [], "?", [], 0
    for i in range(a, len(lines)):
        t = lines[i]
        if skip:
            skip -= 1
            continue
        if i + 1 < len(lines) and re.fullmatch(r"\d+ vin[oi]", lines[i + 1]):
            section, pending, skip = t, [], 2 if i + 2 < len(lines) and not re.search(r"euro$", lines[i + 3] if i + 3 < len(lines) else "") else 1
            continue
        if re.match(r"(?i)informativa|indietro|scriveteci", t):
            break
        m = re.fullmatch(r"(?P<price>\d{1,4}(?:[.,]\d{2})?) euro", t)
        if not m:
            pending.append(t)
            continue
        grp, pending = pending[-2:], []
        if len(grp) < 2 or _bad_section(section) or re.search(r"(?i)al calice", " ".join(grp)):
            continue
        producer, wine = grp[0], grp[1]
        rows.append(_mk(venue_id, section, wine.replace(" · ", " "), producer, " | ".join(grp + [t]), _price(m.group("price"))))
    return rows


def n26s_iltimo(venue_id: str, raw: bytes) -> list[WineRow]:
    """Agriturismo Il Timo: producer headers 'Producer,' followed by
    'zONA: (town, PR)', items 'LABEL - Appellation - 17€' each followed by a
    description; in the Bollicine/Champagne part the producer is in the item
    ('… BANFI - 15 €'). Wines marked 'esaurito' are skipped (Paolo)."""
    lines = _html_lines(raw)
    a = next((i for i, l in enumerate(lines) if l == "VINI ROSSI"), len(lines))
    rows, section, producer = [], "Vini Rossi", None
    for i in range(a, len(lines)):
        t = lines[i]
        if re.match(r"(?i)gestione cookie", t):
            break
        if re.fullmatch(r"(?i)vini rossi|rosati|vini rosati|bianchi|vini bianchi|bollicine|champagne", t):
            section, producer = t.title(), None
            continue
        if i + 1 < len(lines) and re.match(r"(?i)zona\s*:", lines[i + 1]):
            producer = re.sub(r"(?i)^(?:bio\s+)?|(?:soc\.?\s*agr\.?|az\.?\s*agr\.?)\s*|,$", "", t).strip(" ,")
            producer = re.sub(r"(?i)\s+soc\.?\s*agr\.?$", "", producer)
            continue
        m = re.match(r"^(?P<wine>.+?)\s*-\s*(?P<price>\d{1,4})\s*€$", t)
        if not m or re.search(r"(?i)esaurit", t + " " + (lines[i + 1] if i + 1 < len(lines) else "")):
            continue
        wine, prod = m.group("wine"), producer
        if section in ("Bollicine", "Champagne"):
            wine, prod = _gazetteer(wine, ["Banfi", "Cantina Tollo", "Berlucchi", "Comte de Montaigne"])
            wine = wine.strip(" -") or "Champagne"
        if not prod:
            continue
        prod = prod.title() if _upper(prod) or prod[:1].islower() else prod
        rows.append(_mk(venue_id, section, _title(wine).replace(" - ", " ").replace("‘61", "61"), prod, t,
                        _price(m.group("price"))))
    return rows


PAVONE_HEAD = re.compile(r"^(?P<p>[A-ZÀ-Ý0-9][A-ZÀ-Ý0-9 '’&.\-]+?)\s*\((?P<loc>[^()]*)\)\s*$")


def n26s_pavone(venue_id: str, raw: bytes) -> list[WineRow]:
    """Hostaria del Pavone (PDF, uploaded 06/2025, ~1,500 bottles; the type is
    shown by colour only): region headings ('Champagne', 'Provenza', …),
    'PRODUCER (Town - Area)' headers, then per wine: name line ('“Venus” Blanc
    de Blancs … 2017', '1,5 l' / '3 l' = format), lower-case grape and
    'sboccatura 2021' lines, and the price alone on a line. A name followed
    directly by another name shares nothing: only priced lines are kept."""
    lines = [l for l in _pdf_lines(raw)]
    rows, region, producer, name, extra = [], "?", None, None, []
    nonblank = [l.strip() for l in lines if l.strip()]
    for k, t in enumerate(nonblank):
        if re.match(r"(?i)legenda|to be continued", t):
            continue
        hm = PAVONE_HEAD.match(t)
        if hm and _upper(hm.group("p")):
            producer, name, extra = hm.group("p").title().replace("’S", "’s").replace("'S", "'s"), None, []
            continue
        if re.fullmatch(r"\d{2,5}", t):
            if producer and name:
                wine = clean_space(name + (" " + " ".join(extra) if extra else ""))
                fmt = None
                fm = re.search(r"\b(\d(?:,\d)?)\s?l\b", name)
                if fm:
                    fmt = int(float(fm.group(1).replace(",", ".")) * 1000)
                    wine = clean_space(re.sub(r"\b\d(?:,\d)?\s?l\b", "", wine))
                rows.append(_mk(venue_id, region, wine, producer, f"{producer} | {name} | {' '.join(extra)} | {t}",
                                _price(t), fmt=fmt, year=(YEAR_RX.findall(name) or [""])[-1]))
            extra = []
            continue
        nxt = nonblank[k + 1] if k + 1 < len(nonblank) else ""
        if len(t) < 30 and not re.search(r"\d|[“”\"]", t) and t[:1].isupper() and PAVONE_HEAD.match(nxt):
            region = t
            continue
        if t[:1].islower() or _grapey(t):
            if t.startswith("sbocc"):
                extra = [t]
            continue
        name, extra = t, []
    return rows


APRUDIA_ITEM = re.compile(rf"^(?P<year>{YEAR}|NV|MV|SA)(?:\s*\((?P<note>[^)]*)\))?\s{{2,}}(?P<prod>\S.*?)\s{{2,}}(?P<wine>\S.*?)\s{{2,}}"
                          r"(?P<price>\d{1,4})$")


def n26s_aprudia(venue_id: str, raw: bytes) -> list[WineRow]:
    """Aprudia (PDF uploaded 10/2026): 'year [(macerato|rosé)]  Producer  Wine
    [50cl|150cl]  price' under type and region headings. The opening 'La
    Selezione di Aprudia' page repeats wines listed later and is skipped
    (Paolo: import them once)."""
    lines = _pdf_lines(raw)
    start = next((i for i, l in enumerate(lines) if re.match(r"\s*GIULIANOVA\s+\d+", l)), 0)
    rows, section, region = [], "?", None
    for line in lines[start + 1:]:
        s = line.strip()
        if not s or re.match(r"APRUDIA|GIULIANOVA", s):
            continue
        m = APRUDIA_ITEM.match(s)
        if not m:
            if len(s) < 40 and not re.search(r"\d", s):
                if re.search(r"(?i)champagne|bollicine|spumant|bianchi|rossi|rosati|macerati|cerasuolo|dolci|passiti", s):
                    section, region = s, None
                else:
                    region = s
            continue
        wine = m.group("wine")
        fmt = None
        fm = re.search(r"\s(\d{2,3})cl$", wine)
        if fm:
            fmt, wine = int(fm.group(1)) * 10, wine[:fm.start()]
        if _bad_section(section):
            continue
        rows.append(_mk(venue_id, section, wine, m.group("prod"), s, _price(m.group("price")),
                        year=m.group("year") if m.group("year")[0].isdigit() else "", region=region, fmt=fmt))
    return _dedupe_wine(rows)


def _slug(s: str) -> str:
    from .textutil import strip_accents
    return re.sub(r"[^a-z0-9]+", "-", strip_accents(s.lower())).strip("-")


def n26s_woo_tag_producer(venue_id: str, raw: bytes) -> list[WineRow]:
    """L'Angolo d'Abruzzo (cantina.langolodabruzzo.com, WooCommerce/Flatsome,
    "woo_loop" fetcher over its 52 pages): the producer is the product tag
    (class 'product_tag-<slug>'); its words are taken out of the title
    ('10 Vendemmie 3° Rilascio Tenuta Ulisse'). Category from
    'product_cat-*' (sweet and fortified wines kept). The vintage is often
    only in the image file name: not used."""
    from .region_centro_sud import _pages, _price_any
    rows, seen = [], set()
    for pg in _pages(raw):
        for it in _soup(pg["html"]).select("div.product.type-product, li.product"):
            cls = it.get("class", [])
            pid = next((c for c in cls if c.startswith("post-")), None)
            if pid in seen:
                continue
            seen.add(pid)
            t = it.select_one(".woocommerce-loop-product__title, .product-title")
            if not t:
                continue
            title = clean_space(t.get_text(" "))
            cat = next((c[12:].replace("-", " ").title() for c in cls if c.startswith("product_cat-")), "?")
            tag = next((c[12:] for c in cls if c.startswith("product_tag-")), None)
            pe = it.select_one(".price ins .amount, .price .amount")
            price = _price_any(pe.get_text(" ")) if pe else None
            producer, wine = None, title
            if tag:
                toks = title.split()
                best = None
                for i in range(len(toks)):
                    for j in range(i + 1, len(toks) + 1):
                        if _slug(" ".join(toks[i:j])) == tag:
                            best = (i, j)
                if best:
                    producer = " ".join(toks[best[0]:best[1]])
                    wine = clean_space(" ".join(toks[:best[0]] + toks[best[1]:])) or title
                else:
                    producer = tag.replace("-", " ").title()
            if re.search(r"(?i)\bdistillat|grappa|liquore\b", cat + " " + title):
                continue
            r = _mk(venue_id, cat, wine, producer, f"{title} | {price} | {cat} | tag:{tag}", price)
            if "outofstock" in cls:
                r.flags.append("sold_out")
            rows.append(r)
    return rows


CARMINE_ITEM = re.compile(r"^(?P<wine>\S.*?)\s{2,}(?:€\s*)?(?P<price>\d{1,3}(?:\.\d{3})*,\d{2})\s*€?$")


def n26s_carmine(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ristorante Carmine ('carta aggiornata' PDF): 'Producer | Town' headers
    then 'Wine … vol.12%   30,00 €' items, type sections in capitals and
    provinces/regions as sub-headings. The opening 'Vini della casa' block
    (glasses, sfusi, water, coffee) and spirits/beers are skipped (Paolo)."""
    lines = _pdf_lines(raw)
    start = next((i for i, l in enumerate(lines) if re.fullmatch(r"\s*BOLLICINE.*", l)), 0)
    rows, section, region, producer = [], "?", None, None
    for line in lines[start:]:
        s = line.strip()
        if not s:
            continue
        if re.match(r"(?i)distillat|grappe|amari|birre|liquori|whisk", s) and _upper(s):
            break
        m = CARMINE_ITEM.match(s)
        if m:
            if producer and not _bad_section(section):
                wine = re.sub(r"(?i)\s*vol\.?\s*\d{1,2}(?:[.,]\d)?\s*%", "", m.group("wine"))
                rows.append(_mk(venue_id, section, wine, producer, s, _price(m.group("price")), region=region))
            continue
        hm = re.match(r"^(?P<p>[^|]+?)\s*\|\s*(?P<town>.+)$", s) or re.match(r"^(?P<p>.+?)-Champagne$", s)
        if hm:
            producer = hm.group("p").strip()
            continue
        if _upper(s) and len(s) < 50 and len(line) - len(line.lstrip()) > 10:
            section, region, producer = s.title(), None, None
        elif len(s) < 40 and len(line) - len(line.lstrip()) > 10:
            region, producer = s, None
    return rows


# ==========================================================================
# Copenhagen (prices in DKK as printed)
# ==========================================================================
from .region_extra import _dk_fmt  # noqa: E402

# region_extra.DK_SKIP without word boundaries on 'te', 'rom', 'gin', 'vand' also hits 'WHITE', 'Rosé', …
DK_SKIP = re.compile(r"(?i)\bglas\b|\bglass|by the glass|på glas|\bøl\b|\bbeer|\bcider|\bcidre|\bmjød|\bmead|cocktail|\bsake\b|"
                     r"alkoholfri|non.?alc|alcohol.?free|low.?/?.?no\b|\bspirit|spiritus|brændevin|\bsnaps|whisk|\brom\b|"
                     r"\bgin\b|cognac|armagnac|calvados|grappa|\bdrinks\b|\bjuice|\bsaft\b|sodavand|\bvand\b|\bwater\b|"
                     r"\bkaffe|coffee|\bte\b|\btea\b|wine pairing|vinmenu|pairing")

DKC_LINE = re.compile(rf"^(?P<year>{YEAR}|NV|MV|N\.V\.|SA)(?:\s*\(\d{{2}}\))?\s+(?P<body>\S.*?)\s+"
                      r"(?:(?P<fmt>\d(?:[.,]\d)?\s?L|\d{2,3}(?:[.,]\d)?\s?cl\.?|MAGNUM|MG)\s+)?"
                      r"(?:(?P<glass>\d{2,4})\s*(?:/|\s{2,})\s*)?(?:kr\.?\s*)?"
                      r"(?P<price>\d{1,3}(?:[.'’]\d{3})+|\d{2,5})(?:,-|,00)?\s*(?P<tail>[A-Za-zé ]{0,12})$", re.I)


def _dk_cols(venue_id: str, raw: bytes, roles: str, skip_rx: re.Pattern = DK_SKIP, start_rx: str | None = None,
             stop_rx: str | None = None, section_rx: str | None = None, dots: bool = False,
             header_rx: str | None = None, fix=None, sub_rx: str | None = None) -> list[WineRow]:
    """Copenhagen lists 'year  col  col  col  [format]  [glass]  price'. The
    body columns (2+ spaces apart) are given `roles`, one letter each: w =
    wine, p = producer, r = region, g = grapes, x = ignored; extra columns
    are added to the wine. Upper-case short lines (or `section_rx`) are
    sections; glass, beer, cider, spirits and alcohol-free sections skipped."""
    lines = _pdf_lines(raw)
    if start_rx:
        lines = lines[next((i for i, l in enumerate(lines) if re.search(start_rx, l)), 0):]
    rows, section, head, main = [], "?", None, None
    for line in lines:
        t = line.strip()
        if fix:
            t = fix(t)
        if dots:
            t = re.sub(r"\.{3,}", "  ", t)
        if not t:
            continue
        if stop_rx and re.search(stop_rx, t):
            break
        m = DKC_LINE.match(t)
        if not m or len(m.group("body")) < 3:
            hm = re.match(header_rx, t) if header_rx else None
            if hm:
                head = clean_space(hm.group(1))
                continue
            if sub_rx and re.fullmatch(sub_rx, t) and main:
                section = f"{main} {t}"
            elif (section_rx and re.search(section_rx, t)) or (not section_rx and len(t) < 50 and not re.search(r"\d{3}", t)
                                                               and (_upper(t) or "•" in t or " / " in t)):
                section = main = clean_space(t)
            continue
        if skip_rx.search(section) or _bad_section(section):
            continue
        segs = [x for x in re.split(r"\s{2,}", m.group("body").strip()) if x]
        if dots and len(segs) == 1:
            segs = [x.strip() for x in re.split(r",\s+|\s+[–—-]\s+", re.sub(r"(\d),(\d)", r"\1.\2", segs[0])) if x.strip()]
        got = {"w": [], "p": [], "r": [], "g": []}
        for k, sg in enumerate(segs):
            role = roles[k] if k < len(roles) else "w"
            if role in got:
                got[role].append(sg)
        wine = clean_space(" ".join(got["w"]))
        if not wine and sub_rx:
            wine = section.title() if _upper(section) else section      # Enomania: 'Year Producer' under 'Volnay Premier Cru'
        elif sub_rx and main and section.startswith(main):
            wine = f"{section.title() if _upper(section) else section} {wine}"
        producer = clean_space(" ".join(got["p"])) or head
        if skip_rx.search(wine) or re.search(r"(?i)alkoholfri|non.?alc|alcohol.?free|\(beer\)|cider|\bsaft\b", t):
            continue
        fmt = _dk_fmt(m.group("fmt"))
        fm = re.search(r"(?i)\b(?:magnum|mg)\b|\b(\d(?:[.,]\d)?)\s?l\b|\b(37[.,]5|50|150)\s?cl\b", wine)
        if fm and not fmt:
            fmt = 1500 if not (fm.group(1) or fm.group(2)) else int(float((fm.group(1) or "0").replace(",", ".")) * 1000) \
                if fm.group(1) else int(float(fm.group(2).replace(",", ".")) * 10)
            wine = clean_space(wine[:fm.start()] + wine[fm.end():]).strip(" ,")
        y = m.group("year")
        rows.append(_mk(venue_id, section.title() if _upper(section) else section, wine, _title(producer) if producer else None,
                        t, _price(m.group("price").replace("'", ".").replace("’", ".")),
                        year=y if re.fullmatch(YEAR, y) else "", region=" ".join(got["r"]) or None,
                        grapes=" ".join(got["g"]) or None,
                        glass=_price(m.group("glass")) if m.group("glass") else None, fmt=fmt))
    return rows


SILB_LINE = re.compile(rf"^(?P<p>\S.*?)\s{{2,}}(?P<w>\S.*?)\s{{2,}}(?P<y>{YEAR}|N\.V\.|\d\d/\d\d)\s+(?P<g>\S.*?)\s{{2,}}"
                       r"(?P<price>\d{1,2}\.?\d{3}|\d{3})(?:,-)?$")


def n26s_dk_silberbauer(venue_id: str, raw: bytes) -> list[WineRow]:
    """Silberbauers Bistro: 'Producer  Cuvée  2022|N.V.|19/20  Grapes  1150,-'
    one line per wine under type headings; glasses (if any) skipped."""
    rows, section = [], "?"
    for line in _pdf_lines(raw):
        t = line.strip()
        m = SILB_LINE.match(t)
        if not m:
            if t and len(t) < 40 and not re.search(r"\d{3}", t):
                section = t.title() if _upper(t) else t
            continue
        if DK_SKIP.search(section) or _bad_section(section):
            continue
        y = m.group("y")
        y = y if re.fullmatch(YEAR, y) else ("20" + y[:2] if re.fullmatch(r"\d\d/\d\d", y) else "")
        rows.append(_mk(venue_id, section, m.group("w"), m.group("p").split(" - ")[-1], t, _price(m.group("price")),
                        year=y, grapes=m.group("g")))
    return rows


ENO_LINE = re.compile(rf"^(?P<year>{YEAR}|NV|N\.V\.)\s+(?P<body>\S.*?)\s{{2,}}(?P<price>\d{{1,2}}\.?\d{{3}}|\d{{3}})(?:,-)?$")


def n26s_dk_enomania(venue_id: str, raw: bytes) -> list[WineRow]:
    """Enomania (PDF of 30/09/2026, 40+ pages): Burgundy and Piedmont are
    laid out as village (centred) > PREMIER CRU / GRAND CRU > climat (flush
    left) > 'year Producer [- cuvée]   1.700,-' lines, so the wine name is
    rebuilt from the headings ('Nuits Saint Georges 1er Cru Clos de la
    Maréchale'); Champagne and other areas use 'year Producer - Wine - Village'.
    The table of contents (page numbers) is ignored."""
    rows, village, level, climat, area = [], None, None, None, "?"
    for line in _pdf_lines(raw):
        t = line.strip()
        if not t or re.fullmatch(r"\d{1,3}\.?\s.*", t) and not ENO_LINE.match(t):
            continue
        m = ENO_LINE.match(t)
        indent = len(line) - len(line.lstrip())
        if not m:
            if re.search(r"\d", t) or len(t) > 60:
                continue
            if re.fullmatch(r"(?i)premier cru|grand cru|1er cru|village", t):
                level, climat = t.title(), None
            elif indent >= 20:
                if _upper(t) and re.search(r"(?i)champagne|bourgogne|italien|piemonte|toscana|frankrig|rhône|loire|"
                                           r"tyskland|østrig|spanien|danmark|usa|veneto|jura|alsace|barolo|barbaresco", t):
                    area = t.title()
                village, level, climat = t if not _upper(t) else t.title(), None, None
            elif indent < 8 and len(t) < 45:
                climat = t
            continue
        body = m.group("body")
        parts = [x.strip() for x in re.split(r"\s+[-–]\s+", body)]
        producer = parts[0]
        ctx = clean_space(" ".join(x for x in (village, {"Premier Cru": "1er Cru"}.get(level, level), climat) if x))
        wine = clean_space(" ".join([ctx] + parts[1:2])) if len(parts) < 3 else f"{parts[1]} ({parts[2]})"
        if len(parts) >= 3 and re.search(r"(?i)champagne", area or ""):
            wine = parts[1]
        if not wine:
            continue
        rows.append(_mk(venue_id, area, wine, producer, t, _price(m.group("price")),
                        year=m.group("year") if re.fullmatch(YEAR, m.group("year")) else ""))
    return rows


def _lead_producer_rows(venue_id: str, raw: bytes, start_rx: str | None = None, skip_rx: re.Pattern = DK_SKIP,
                        sep_rx: str = r",|\s(?=[“”\"'‘’])") -> list[WineRow]:
    """'year  Producer “Label” grape   price' (single text column): producer =
    text before the first comma or quote, else learnt from the list
    (_learnt_splitter, flag producer_guess)."""
    lines = _pdf_lines(raw)
    if start_rx:
        lines = lines[next((i for i, l in enumerate(lines) if re.search(start_rx, l)), 0):]
    items, section = [], "?"
    for line in lines:
        t = line.strip()
        m = DKC_LINE.match(t)
        if not m or len(m.group("body")) < 3:
            if t and len(t) < 45 and not re.search(r"\d{2}", t) and re.search(r"[A-Za-zÀ-ÿ]{3}", t):
                section = t.title() if _upper(t) else t
            continue
        if skip_rx.search(section) or _bad_section(section):
            continue
        items.append((section, clean_space(m.group("body")), m, t))
    split = _learnt_splitter([b for _, b, _, _ in items])
    rows = []
    for section, body, m, t in items:
        if re.search(r"(?i)alkoholfri|non.?alc|alcohol.?free", body):
            continue
        parts = re.split(sep_rx, body, maxsplit=1)
        if len(parts) == 2 and 2 <= len(parts[0]) <= 40 and parts[0].strip():
            producer, wine, guessed = parts[0].strip(), parts[1].strip(" ,"), False
        else:
            wine, producer, guessed = split(body)
        fmt = _dk_fmt(m.group("fmt"))
        fm = re.search(r"(?i)\b(37[.,]5)\s?cl\b|\bmagnum\b", wine)
        if fm and not fmt:
            fmt = 375 if fm.group(1) else 1500
        y = m.group("year")
        rows.append(_mk(venue_id, section, wine.strip("“”\" "), producer, t, _price(m.group("price").replace("'", ".")),
                        year=y if re.fullmatch(YEAR, y) else "", fmt=fmt, guessed=guessed))
    return rows


def n26s_dk_grim(venue_id: str, raw: bytes) -> list[WineRow]:
    """Grim: centred lines 'year   Producer “Vineyard” Riesling Spätlese   700'
    under country/region headings; the glasses and the 3- and 5-glass wine
    menus at the start are skipped (Paolo)."""
    return _lead_producer_rows(venue_id, raw)


def n26s_dk_barabba(venue_id: str, raw: bytes) -> list[WineRow]:
    """Barabba ('WL 21.11', uploaded 21/11/2026): 'year  Producer Wine - Grape
    *  900' (Italian natural wines); the producer is learnt from the names
    that repeat (Cascina degli Ulivi …); formats 37,5/50/100/150 cl kept as
    separate rows; vintages written '2219' / '22-19' stay as printed (no
    vintage)."""
    return _lead_producer_rows(venue_id, raw, sep_rx=r"\s(?=[“”\"'‘’])")


GEO_EN = re.compile(r"(?i)^(?:france|italy|spain|germany|austria|portugal|usa|africa|south africa|south african republic|"
                    r"australia|new zealand|argentina|chile|denmark|greece|hungary|slovenia|georgia|lebanon|"
                    r"burgundy|bordeaux|champagne|loire|rhône|rhone|northern rhône|southern rhône|alsace|jura|provence|"
                    r"languedoc|roussillon|beaujolais|tuscany|piedmont|piemonte|veneto|sicily|sicilia|friuli|"
                    r"alto adige|trentino|campania|puglia|abruzzo|marche|umbria|sardinia|emilia-romagna|emilia-romana|"
                    r"mosel|rheinhessen|pfalz|nahe|rheingau|wachau|kamptal|douro|duero|rioja|ribera del duero|"
                    r"galicia|priorat|catalonia|california|sonoma county|napa valley|oregon|stellenbosch|"
                    r"swartland|epernay|reims|aÿ|ay|avize|cramant|saint julien|pauillac|margaux|haut-médoc|"
                    r"saint-émilion|pomerol|pessac-léognan|sauternes|chablis|côte de nuits|côte de beaune|"
                    r"cote de nuits|cote de beaune|mâconnais|tokaj|kremstal|steiermark|burgenland)$")
HOUSE_START = re.compile(r"(?i)^(?:ch[âa]teau|ch\.|clos|pavill?on|domaine|dom\.|vieux ch[âa]teau)\b")


def n26s_dk_puk(venue_id: str, raw: bytes) -> list[WineRow]:
    """Restaurant PUK (PDF of 09/08/2026): 'year  Grape, Wine, Producer,
    Region, Country  [37,5cl|150cl]  glass / bottle' with varying numbers of
    parts: trailing places (GEO_EN) are the region, a Bordeaux-style
    'Château X' first part is the producer, otherwise the last remaining part
    ('Bollinger, Special Cuvée Brut' -> the house first). Bottle price kept;
    'Vine på glas' and non-alcoholic wines skipped; wines repeated in two
    sections counted once."""
    rows = []
    for r in _dk_cols(venue_id, raw, "w"):
        parts = [x.strip() for x in re.split(r",\s+(?![^”\"]*[”\"])", r.wine) if x.strip()]
        geo = []
        while len(parts) > 1 and (GEO_EN.match(parts[-1]) or re.fullmatch(r"(?i)igt|igp|aop|aoc|doc|docg|dop", parts[-1])):
            geo.insert(0, parts.pop())
        producer = None
        if parts and HOUSE_START.match(parts[0]):
            producer = re.sub(r"(?i)\s+(?:\d\.?\s?(?:er|e|ème)?\s?cru.*|grand cru.*|premier cru.*)$", "", parts[0])
            wine = ", ".join(parts)
        elif len(parts) >= 2:
            if re.search(r"(?i)champagne|brut|cuv[ée]e|blanc de|ros[ée]\b|extra", parts[-1]) and len(parts) == 2:
                producer, wine = parts[0], parts[1]
            else:
                producer, wine = parts[-1], ", ".join(parts[:-1])
        else:
            wine = parts[0] if parts else r.wine
            w, p, g = ProducerSplitter([wine]).split(wine)
            if p and g:
                producer, wine = p, w
                r.flags.append("producer_guess")
        r.wine, r.producer, r.region = wine, producer, ", ".join(geo) or None
        if producer:
            r.flags = [f for f in r.flags if f != "producer_missing"]
        rows.append(r)
    return _dedupe_wine(rows)


def n26s_dk_labuca(venue_id: str, raw: bytes) -> list[WineRow]:
    """La Buca (36-page PDF, uploaded 09/2026): 'year  Wine (grapes)  PRODUCER,
    Region  1.230,-'. Glasses and spirits skipped (Paolo)."""
    rows = []
    for r in _dk_cols(venue_id, raw, "wp"):
        if r.producer:
            prod, _, region = r.producer.partition(",")
            r.producer = _title(prod.strip()) or None
            r.region = clean_space(region.strip(" ,")) or None
        rows.append(r)
    return rows


def n26s_dk_wpr(venue_id: str, raw: bytes) -> list[WineRow]:
    """'year  Wine  Producer  Region  [format]  price' (Bistro Royal, Marv &
    Ben, The Pescatarian, Admiralgade 26): glasses, beer, cider and
    alcohol-free sections skipped."""
    return _dk_cols(venue_id, raw, "wpr")


def n26s_dk_wp(venue_id: str, raw: bytes) -> list[WineRow]:
    """'year  Wine  Producer  price' (Lumskebugten, Anton)."""
    return _dk_cols(venue_id, raw, "wp")


def n26s_dk_anton(venue_id: str, raw: bytes) -> list[WineRow]:
    """Anton (list uploaded 23/10/2026, titled 'wine list 2024'): 'year  Wine
    Producer  price' under country/village headings. The opening 17 wines by
    the glass and 6 alcohol-free drinks are skipped by starting after the
    'Wines marked with a ⸙' note; the long list that follows is printed under
    a stray 'wines by the glass' title but carries bottle prices (Paolo)."""
    return _dk_cols(venue_id, raw, "wp", start_rx=r"Wines marked with", skip_rx=re.compile(r"(?i)non.?alcoholic"))


def n26s_dk_polly(venue_id: str, raw: bytes) -> list[WineRow]:
    """Restaurant Polly: 'year  WINE  PRODUCER  GRAPES  REGION, COUNTRY
    [glass]  bottle' (bottle price kept, Paolo)."""
    return _dk_cols(venue_id, raw, "wpgr")


def n26s_dk_grimal(venue_id: str, raw: bytes) -> list[WineRow]:
    """Grimal ('winelist 30-10-26'): 'year  Wine  Grape  Producer  Region
    price', one line per wine."""
    return _dk_cols(venue_id, raw, "wgpr")


def n26s_dk_maven(venue_id: str, raw: bytes) -> list[WineRow]:
    """Maven (September 2026): 'year Wine, Producer, Region, Country.....145'
    (or ' - ' separators); only the 'WINE BY BOTTLE' part (glasses and drinks
    before it skipped, Paolo)."""
    return _dk_cols(venue_id, raw, "wprr", dots=True, start_rx=r"WINE BY BOTTLE")


def n26s_dk_baest(venue_id: str, raw: bytes) -> list[WineRow]:
    """Bæst (PDF of 04/2026): 'Producer – Town, Area' headers then 'year  Wine
    Grape  kr 1'100  [style]'; the broken 'g' glyph (Ā) is repaired; items
    whose price wraps to another line are lost."""
    return _dk_cols(venue_id, raw, "wg", header_rx=r"^([^0-9].{2,60}?)\s+[-–]\s+[A-Z].*$",
                    fix=lambda t: t.replace("Ā", "g"), section_rx=r"^[A-Z][A-Za-zÀ-ÿ' &]{2,38}$")


def n26s_vinkort_fetch(list_url: str) -> bytes:
    """Palægade: the wine page embeds a 'vinkort' widget (embed.js from a
    Cloudflare worker, data-restaurant="<slug>") that loads
    '<worker>/api/wines/<slug>' as JSON; the same JSON is fetched here."""
    from urllib.parse import urljoin
    s = requests.Session()
    html = _pget(list_url, s).text
    slug = re.search(r'data-restaurant="([^"]+)"', html).group(1)
    js = re.search(r'src="(https://[^"]+)/embed\.js"', html).group(1)
    return _pget(urljoin(js + "/", f"api/wines/{slug}"), s).content


def n26s_vinkort(venue_id: str, raw: bytes) -> list[WineRow]:
    """Palægade (Formel B group) 'vinkort' JSON: wines {s: section, y: year,
    n: 'Producer "Cuvée", grapes, style, Place', pr: bottle price, gl: glass
    price}; section labels from 'labels'. 'Vin på glas' and alcohol-free
    entries skipped (Paolo); 'Large formats' kept with their size (they are
    separate formats of wines also listed in 75 cl)."""
    d = json.loads(raw)
    labels = d.get("labels", {})
    rows = []
    for w in d.get("wines", []):
        sec = w.get("s", "")
        if sec == "s:glass":
            continue
        name = clean_space(w.get("n", ""))
        if re.search(r"(?i)non.?alcoholic|alkoholfri|0[.,]0\s*%", name):
            continue
        section = (labels.get(sec) or [sec])[-1]
        m = re.match(r'^(?P<p>[^",]+)(?:"(?P<c>[^"]+)")?\s*,?\s*(?P<rest>.*)$', name)
        producer = m.group("p").strip() if m else None
        rest = (m.group("rest") or "").strip(" ,*") if m else ""
        cuvee = m.group("c") if m else None
        fmt = None
        fm = re.search(r"(\d{2,3})\s*cl", name)
        if fm:
            fmt = int(fm.group(1)) * 10
            rest = clean_space(re.sub(r",?\s*\d{2,3}\s*cl", "", rest))
        region = (labels.get(w.get("r", "")) or [None])[-1]
        hier = next(((labels.get(g) or [g[2:]])[-1] for g in w.get("g", []) if g.startswith("h:")), None)
        wine = clean_space(", ".join(x for x in (cuvee, rest) if x)) or (hier.title() if hier and hier.isupper() else hier) \
            or region or name
        y = w.get("y") or ""
        rows.append(_mk(venue_id, section, wine, producer, name, float(w["pr"]) if w.get("pr") else None,
                        year=y if re.fullmatch(YEAR, y) else "", glass=float(w["gl"]) if w.get("gl") else None,
                        region=region, fmt=fmt))
    return rows


def _dk_html_pairs(venue_id: str, raw: bytes, mode: str, start: str | None = None, stop_rx: str | None = None
                   ) -> list[WineRow]:
    """HTML lists 'year Wine – Producer [- Region]' / '1200,-' (or 'glass/bottle'
    on the price line). mode: 'dash' (Wine – Producer), 'dash3' (Wine -
    Producer - Region: producer second to last), 'comma_last' ('NV, Wine, …,
    Producer'). Upper-case lines are sections; glass, alcohol-free, beer and
    cocktail sections skipped."""
    lines = _html_lines(raw)
    a = next((i for i, l in enumerate(lines) if start and l == start), -1) + 1 if start else 0
    rows, section = [], "?"
    price_rx = re.compile(r"(?:(?P<glass>\d{2,4})\s*/\s*)?(?P<price>\d{1,2}[.]?\d{3}|\d{2,4})(?:,-)?")
    for i in range(a, len(lines) - 1):
        t = lines[i]
        if stop_rx and re.search(stop_rx, t):
            break
        nxt = lines[i + 1]
        m = price_rx.fullmatch(nxt)
        ym = re.match(rf"^(?P<y>{YEAR}|NV|N\.V\.)[,\s]+(?P<body>.+)$", t)
        if not m or not ym:
            if _upper(t) and len(t) < 40 and not re.search(r"\d", t):
                section = t
            continue
        if DK_SKIP.search(section) or _bad_section(section) or re.search(r"(?i)non.?alc|alkoholfri|0%", t):
            continue
        body = ym.group("body").strip()
        if mode == "comma_last":
            parts = [x.strip() for x in re.split(r",\s+(?![^“”\"]*[”\"])", body) if x.strip()]
            producer, wine = (parts[-1], ", ".join(parts[:-1])) if len(parts) >= 2 else (None, body)
        else:
            parts = [x.strip() for x in re.split(r"\s+[–—-]\s*|\s*[–—]\s+", body) if x.strip()]
            if mode == "dash3" and len(parts) >= 3:
                producer, wine = parts[-2], " ".join(parts[:-2])
            elif len(parts) >= 2:
                producer, wine = parts[1] if mode == "dash" else parts[-1], " ".join([parts[0]] + parts[2:])
            else:
                producer, wine = None, body
        fmt = 1500 if re.search(r"(?i)\b(?:mg|magnum)\b", body) else None
        wine = re.sub(r"(?i)\s*\b(?:mg|magnum)\b", "", wine)
        y = ym.group("y")
        rows.append(_mk(venue_id, section.title() if _upper(section) else section, wine.strip(" ,"),
                        re.sub(r"(?i)\s*\b(?:mg|magnum)\b", "", producer).strip() if producer else None,
                        f"{t} | {nxt}", _price(m.group("price")), year=y if re.fullmatch(YEAR, y) else "",
                        glass=_price(m.group("glass")) if m.group("glass") else None, fmt=fmt))
    return rows


def n26s_dk_koefoed(venue_id: str, raw: bytes) -> list[WineRow]:
    """Koefoed ('vin' page, tabs Champagne / white / rosé / red / sweet / Rare
    Bordeaux): 'year Wine – Producer' / '1200,-'. Rare Bordeaux entries that
    are only the château name keep it as wine and producer."""
    rows = _dk_html_pairs(venue_id, raw, "dash")
    for r in rows:
        if not r.producer and re.match(r"(?i)ch[âa]teau|clos|domaine", r.wine):
            r.producer = re.sub(rf"\s+{YEAR}.*$", "", r.wine)
            r.flags = [f for f in r.flags if f != "producer_missing"]
    return rows


def n26s_dk_gorilla(venue_id: str, raw: bytes) -> list[WineRow]:
    """Gorilla ('vine' page): 'year Wine - Producer - Region' / '500'; the
    six alcohol-free Muri drinks are skipped (Paolo)."""
    return _dk_html_pairs(venue_id, raw, "dash3")


def n26s_dk_esmee(venue_id: str, raw: bytes) -> list[WineRow]:
    """Esmée (menu page, 'WINE' block): 'NV, Wine, style, Producer' /
    'glass/bottle' -> bottle price kept; the two alcohol-free drinks and the
    old 2021 PDF linked from the page are not used (Paolo)."""
    lines = _html_lines(raw)
    start = next((l for l in lines if l == "See the whole wine list"), None)
    return _dk_html_pairs(venue_id, raw, "comma_last", start=start, stop_rx=r"^COCKTAILS$|^DRINKS$")


REGION_IMPORTERS = {
    "n26s_block_pdf": n26s_block_pdf,
    "n26s_romeo_pdf": n26s_romeo_pdf,
    "n26s_woo_prod_dash": n26s_woo_prod_dash,
    "n26s_classico": n26s_classico,
    "n26s_partage": n26s_partage,
    "n26s_nartigiana": n26s_nartigiana,
    "n26s_rosebery": n26s_rosebery,
    "n26s_dash_line_pdf": n26s_dash_line_pdf,
    "n26s_joca": n26s_joca,
    "n26s_tittina": n26s_tittina,
    "n26s_menunapoli": n26s_menunapoli,
    "n26s_erm_menu": n26s_erm_menu,
    "n26s_argenteria": n26s_argenteria,
    "n26s_elementor_cards": n26s_elementor_cards,
    "n26s_ryvah": n26s_ryvah,
    "n26s_cantina_label": n26s_cantina_label,
    "n26s_bisteccheria": n26s_bisteccheria,
    "n26s_hawaii": n26s_hawaii,
    "n26s_muulab": n26s_muulab,
    "n26s_teatro_carni": n26s_teatro_carni,
    "n26s_barmixer": n26s_barmixer,
    "n26s_alcyone": n26s_alcyone,
    "n26s_woo_wine_dash": n26s_woo_wine_dash,
    "n26s_taverna_antica": n26s_taverna_antica,
    "n26s_item_producer_pdf": n26s_item_producer_pdf,
    "n26s_bullet_cards": n26s_bullet_cards,
    "n26s_producer_header_pdf": n26s_producer_header_pdf,
    "n26s_fermenta": n26s_fermenta,
    "n26s_padella": n26s_padella,
    "n26s_materia_prima": n26s_materia_prima,
    "n26s_ardemus": n26s_ardemus,
    "n26s_spontaneo": n26s_spontaneo,
    "n26s_pepe": n26s_pepe,
    "n26s_ribot": n26s_ribot,
    "n26s_woo_tail_producer": n26s_woo_tail_producer,
    "n26s_essentia": n26s_essentia,
    "n26s_aragona": n26s_aragona,
    "n26s_micchele": n26s_micchele,
    "n26s_iltimo": n26s_iltimo,
    "n26s_pavone": n26s_pavone,
    "n26s_aprudia": n26s_aprudia,
    "n26s_woo_tag_producer": n26s_woo_tag_producer,
    "n26s_carmine": n26s_carmine,
    "n26s_dk_enomania": n26s_dk_enomania,
    "n26s_dk_silberbauer": n26s_dk_silberbauer,
    "n26s_dk_grim": n26s_dk_grim,
    "n26s_dk_barabba": n26s_dk_barabba,
    "n26s_dk_puk": n26s_dk_puk,
    "n26s_dk_labuca": n26s_dk_labuca,
    "n26s_dk_wpr": n26s_dk_wpr,
    "n26s_dk_wp": n26s_dk_wp,
    "n26s_dk_anton": n26s_dk_anton,
    "n26s_dk_polly": n26s_dk_polly,
    "n26s_dk_grimal": n26s_dk_grimal,
    "n26s_dk_maven": n26s_dk_maven,
    "n26s_dk_baest": n26s_dk_baest,
    "n26s_vinkort": n26s_vinkort,
    "n26s_dk_koefoed": n26s_dk_koefoed,
    "n26s_dk_gorilla": n26s_dk_gorilla,
    "n26s_dk_esmee": n26s_dk_esmee,
}

REGION_FETCHERS = {
    "n26s_wpgb": n26s_wpgb_fetch,
    "n26s_vinkort": n26s_vinkort_fetch,
}
