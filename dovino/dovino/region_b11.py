"""Importers for Paolo's batch 11 (Emilia-Romagna: Parma, Modena, Ferrara, Ravenna, Bologna).
Sources are in sources_b11.json (ids ``n<census>_<slug>``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]`` and is registered in
``REGION_IMPORTERS`` under a ``b11_`` name. Sources that need more than one HTTP request use the
``b11_pages`` fetcher (``url1 | url2``: shops.pages_fetch, robots.txt checked, 1.5 s between requests).

Paolo's per-venue notes (no glasses, spirits, beer, food, half bottles or large formats where he says so)
are applied in each importer; pipeline.keep_row removes the rest.
"""
from __future__ import annotations

import json
import re

from bs4 import BeautifulSoup

from .importers import pdf_to_text
from .model import WineRow
from .shops import _is_not_wine, _pages, _row, _section_from_words, _soup, pages_fetch, woo_store
from .textutil import clean_space, find_vintage, parse_price

YEAR_RX = re.compile(r"(?<!\d)(?:19[4-9]\d|20[0-3]\d)(?!\d)")
GLASS_RX = re.compile(r"calic[ei]|al bicchiere|by the glass|mescita|coravin|bicchierozzo|caraff", re.I)
SKIP_RX = re.compile(r"birr|beer|cocktail|distillat|spirit|liquor|amar[io]\b|grapp|whisk|\brum\b|\bgin\b|vodka|cognac|"
                     r"armagnac|calvados|analcol|alcol.?free|sidr|cider|cidre|sfuso|acqua\b|caff[eè]|gastronom", re.I)
BIG_RX = re.compile(r"magnum|jeroboam|mathusalem|grandi formati|grande formato|\b1[.,]5\s*l|\b3\s*l\b|\bmgm\b|"
                    r"doppi formati|formati doppi", re.I)
HALF_RX = re.compile(r"\bbott\.?\s*0[.,](?:375|5)|\b0[.,]375|\b37[.,]5\s*cl|\bmezz[ae]\b|half bottle|piccoli formati|\bcl\.?\s*37", re.I)


def _t(el) -> str:
    return clean_space(el.get_text(" ")) if el is not None else ""


def _tidy(s: str | None) -> str:
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*]+|[\s,;:–—\-|·•*]+$", "", s or ""))


def _strip_year(s: str) -> str:
    return _tidy(YEAR_RX.sub(" ", s))


# ==========================================================================
# WooCommerce Store API (shops.woo_store) with out-of-stock and food dropped, names tidied
# ==========================================================================
FOOD_RX = re.compile(r"condimento|aceto|balsamic|olio\b|pasta\b|cioccolat|panettone|confettur|miele|salum|formagg|"
                     r"biscott|tortellin|confezion|regalo|gift|cesto|box\b|degustazione|cass(?:a|etta)\b|"
                     r"\b\d+\s*bottiglie|cofanett", re.I)


def _woo(venue_id: str, raw: bytes, no_big: bool) -> list[WineRow]:
    d = json.loads(raw)
    d["products"] = [p for p in d["products"] if p.get("in_stock") is not False
                     and not FOOD_RX.search(p.get("name", "") + " " + " ".join(p.get("categories") or []))
                     and not SKIP_RX.search(" ".join(p.get("categories") or []))]
    out = []
    for r in woo_store(venue_id, json.dumps(d).encode()):
        r.wine = _tidy(re.sub(r"[‘’'\"“”]\s*[‘’'\"“”]", " ", r.wine))
        r.wine = _tidy(re.sub(r"\s[–-]\s*$", "", r.wine))
        m = re.search(r"\s[–-]\s*([^–-]+)$", r.wine)                # 'Tignanello – Antinori'
        norm = lambda x: re.sub(r"[\s-]+", " ", x).strip().lower()  # noqa: E731
        if m and r.producer and norm(m.group(1)) in norm(r.producer):
            r.wine = _tidy(r.wine[:m.start()])
        if r.vintage and str(r.vintage) in r.wine:
            r.wine = _tidy(re.sub(r"(?<!\d)" + str(r.vintage) + r"(?!\d)", " ", r.wine))
        if not r.wine or SKIP_RX.search(r.wine) or FOOD_RX.search(r.wine):
            continue
        if no_big and (r.format_ml >= 1500 or BIG_RX.search(r.raw)):
            continue
        out.append(r)
    return out


def b11_woo(venue_id: str, raw: bytes) -> list[WineRow]:
    return _woo(venue_id, raw, False)


def b11_woo_nobig(venue_id: str, raw: bytes) -> list[WineRow]:
    return _woo(venue_id, raw, True)


# ==========================================================================
# 1060 Vinoteca Modena: tabs (#tab-bollicine...), one <td> per wine 'Name – Producer – 2021 – Euro 35'
# ==========================================================================
def b11_vinoteca(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for tab in soup.select("div.edgtf-tab-container"):
        tid = tab.get("id", "")
        section = {"bollicine": "Bollicine", "rosso": "Rossi", "bianchi": "Bianchi", "rosati": "Rosati",
                   "dolci": "Dolci"}.get(next((k for k in ("bollicine", "rosso", "bianchi", "rosati", "dolci")
                                               if k in tid), ""), "Vini")
        for panel in tab.select(".vc_tta-panel"):
            region = _t(panel.select_one(".vc_tta-title-text")) or None
            big = False
            for td in panel.select("td"):
                for sub in td.select("sub"):
                    sub.decompose()
                txt = _t(td)
                if not txt:
                    continue
                m = re.search(r"\bEuro\s*([\d.,]+)", txt)
                if not m:
                    big = bool(BIG_RX.search(txt) or HALF_RX.search(txt) or re.search(r"formato", txt, re.I))
                    continue
                if big or BIG_RX.search(txt) or HALF_RX.search(txt):
                    continue
                price = parse_price(m.group(1))
                body = txt[:m.start()]
                vintage = find_vintage(re.sub(r"\([^)]*\)", " ", body))
                body = re.sub(r"\([^)]*\)", " ", body)
                body = re.sub(r"\bvend\.?\s*(?:19|20)\d{2}", " ", body)
                parts = [_strip_year(p) for p in re.split(r"\s*[–—]\s*|\s+-\s+|(?<=\d)-\s", body)]
                parts = [p for p in parts if p and not re.fullmatch(r"agricoltura biologica|biologico|bio", p, re.I)]
                if len(parts) < 2:
                    continue                               # no producer (Paolo: skip those)
                producer = parts[-1]
                wine = " ".join(parts[:-1])
                r = _row(venue_id, section, wine, producer, txt, price=price, vintage_src="", region=region)
                r.vintage = vintage
                rows.append(r)
    return rows


# ==========================================================================
# 1070 I Picari: .box cards (h4 wine, span.name producer, span.city region, .price)
# ==========================================================================
def b11_picari(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for box in soup.select("div.box"):
        name = _t(box.select_one("h4"))
        if not name or re.search(r"esaurit", name, re.I):
            continue
        h = box.find_previous(["h2", "h3"])
        sec = _t(h)
        if GLASS_RX.search(sec) or SKIP_RX.search(sec):
            continue
        price = parse_price(_t(box.select_one(".price")))
        fmt_txt = _t(box)
        r = _row(venue_id, _section_from_words(sec), name, _t(box.select_one(".name")) or None, fmt_txt,
                 price=price, region=_t(box.select_one(".city")) or None,
                 fmt=1500 if re.search(r"\b1[.,]5\s*L\b|magnum", sec + " " + fmt_txt, re.I) else None)
        rows.append(r)
    return rows


# ==========================================================================
# 1069 Antica Trattoria Cervetta: WP 'fwfm' food menu, one item per wine (producer inside the name)
# ==========================================================================
def b11_cervetta(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    section = ""
    for el in soup.select(".fwfm-subcategory-item, .fwfm-category-item, .fwfm-menu-item"):
        cls = " ".join(el.get("class", []))
        if "fwfm-menu-item" not in cls or "subcategory" in cls or "category-item" in cls:
            section = _t(el)
            continue
        name = _t(el.select_one(".fwfm-menu-item-title > span"))
        price = parse_price(_t(el.select_one(".fwfm-menu-item-price")))
        if not name or GLASS_RX.search(section + " " + name) or SKIP_RX.search(section):
            continue
        if BIG_RX.search(section + " " + name) or HALF_RX.search(section + " " + name):
            continue
        rows.append(_row(venue_id, _section_from_words(section, name), name, None, f"{section} | {name} | {price}",
                         price=price))
    return rows


# ==========================================================================
# 1098 Materia / 1099 Este Bar 1975 (same list): <section id> > h3 > h4 region > li (name+price, 'grapes · producer')
# ==========================================================================
SECTION_IDS = {"bollicine": "Bollicine", "champagne": "Champagne", "champagne-rose": "Champagne rosé",
               "bianchi": "Bianchi", "rose": "Rosati", "rosati": "Rosati", "rossi": "Rossi", "dessert": "Dolci"}


def b11_materia(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for sec in soup.select("section[id]"):
        sid = sec.get("id")
        title = _t(sec.select_one("h2"))
        if GLASS_RX.search(title) or SKIP_RX.search(title):
            continue
        for li in sec.select("li"):
            ps = li.find_all("p", recursive=False)
            if not ps:
                continue
            spans = ps[0].find_all("span", recursive=False)
            if len(spans) < 2:
                continue
            name, price = _t(spans[0]), parse_price(_t(spans[-1]))
            by = _t(ps[1]) if len(ps) > 1 else ""
            grapes, _, producer = by.rpartition(" · ")
            if not producer and by:
                producer, grapes = by, ""
            h3 = li.find_previous("h3")
            h4 = li.find_previous("h4")
            sub = _t(h3) if h3 and sec in h3.parents else ""
            section = SECTION_IDS.get(sid) or _section_from_words(sub, name, grapes)
            if BIG_RX.search(name) or GLASS_RX.search(name):
                continue
            r = _row(venue_id, section, _strip_year(name), producer or None, f"{title} | {sub} | {name} | {by} | {price}",
                     price=price, vintage_src=name, region=_t(h4) or None, grapes=grapes or None)
            rows.append(r)
    return rows


# ==========================================================================
# 1100 Trattoria Le Nuvole: .wine-group (h2) > .wine-region (h3 country, h4 zone) > article.wine
# ==========================================================================
def b11_nuvole(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for grp in soup.select(".wine-group"):
        gtitle = _t(grp.select_one("h2"))
        if GLASS_RX.search(gtitle) or SKIP_RX.search(gtitle):
            continue
        for art in grp.select("article.wine"):
            name = _t(art.select_one(".wine__name"))
            price = parse_price(_t(art.select_one(".wine__price")))
            by = _t(art.select_one(".wine__by"))
            if not name or BIG_RX.search(name) or HALF_RX.search(name + " " + by):
                continue
            bits = re.split(r"\s*·\s*", by)
            grapes, sep, rest = (" · ".join(bits[:-1]), True, bits[-1]) if len(bits) > 1 else ("", False, by)
            # 'Producer - Village (PR)'; producer itself may hold ' – ' ('Les Vins Pirouettes – Binner')
            producer = re.split(r"\s+-\s*|\s*-\s+", rest)[0] if rest else ""
            if not sep and " - " in rest and len(re.split(r"\s+-\s+", rest)) == 3:
                grapes, producer = re.split(r"\s+-\s+", rest)[:2]
            h4 = art.find_previous("h4")
            section = _section_from_words(gtitle)
            if re.search(r"bianchi e rosati", gtitle, re.I):
                section = "Rosati" if re.search(r"rosat|ros[eé]\b|cerasuolo|chiaretto", name, re.I) else "Bianchi"
            name = re.sub(r"\s*Bott\.?\s*0[.,]\d+", " ", name)
            r = _row(venue_id, section, _strip_year(name), _tidy(producer) or None, f"{gtitle} | {name} | {by} | {price}",
                     price=price, vintage_src=name, region=_t(h4) or None, grapes=_tidy(grapes) or None)
            rows.append(r)
    return rows


# ==========================================================================
# 1618 Yun: Elementor tabs; producer heading, then loop items (name, grapes, price)
# ==========================================================================
def b11_yun(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    titles = {}
    for t in soup.select(".e-n-tab-title"):
        tid = t.get("id") or ""
        titles[tid.replace("e-n-tab-title-", "")] = _t(t)
    rows = []
    for panel in soup.select('[role="tabpanel"]'):
        ptitle = titles.get((panel.get("id") or "").replace("e-n-tab-content-", ""), "")
        if GLASS_RX.search(ptitle) or SKIP_RX.search(ptitle):
            continue
        producer = None
        for el in panel.select('.elementor-widget-heading, [data-elementor-type="loop-item"]'):
            if el.get("data-elementor-type") == "loop-item":
                bits = list(el.stripped_strings)
                if len(bits) < 2:
                    continue
                price = parse_price(bits[-1]) if re.fullmatch(r"[\d.,\s€]+", bits[-1]) else None
                name = bits[0]
                grapes = " ".join(bits[1:-1]) if price is not None else " ".join(bits[1:])
                if GLASS_RX.search(name) or SKIP_RX.search(name):
                    continue
                section = _section_from_words(ptitle) if not re.search(r"ross|ester", ptitle, re.I) else \
                    _section_from_words(name, grapes)
                if section == "Vini" and re.search(r"ross", ptitle, re.I):
                    section = "Rossi"
                rows.append(_row(venue_id, section, _strip_year(name), producer, f"{ptitle} | {producer} | {bits}",
                                 price=price, vintage_src=name, grapes=grapes or None))
            elif not el.find_parent(attrs={"data-elementor-type": "loop-item"}):
                txt = _t(el)
                if txt and not txt.isupper() and not re.search(r"scorri|filtra|vini|champagne$", txt, re.I):
                    producer = re.sub(r"\s*\([^)]*\)\s*$|\s+-\s+\w+$", "", txt).strip() or None
                elif txt.isupper():
                    producer = None
    return rows


# ==========================================================================
# 1118 Salsedine367: .title h2 sections, .notes 'Producer - ZONE', .dish (name, description, price)
# ==========================================================================
def b11_salsedine(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    section, producer, region = "", None, None
    for el in soup.select("div.title, div.notes, div.dish"):
        cls = el.get("class", [])
        if "title" in cls:
            section, producer = _t(el), None
            continue
        if "notes" in cls:
            producer, _, region = _t(el).partition(" - ")
            continue
        if GLASS_RX.search(section) or BIG_RX.search(section) or re.search(r"vinelli pop", section, re.I):
            continue
        name_el = el.select_one(".name")
        for q in name_el.select(".product-quantity") if name_el else []:
            q.decompose()
        name = _t(name_el)
        desc = _t(el.select_one(".description"))
        price = parse_price(_t(el.select_one(".price")))
        if not name or SKIP_RX.search(name) or BIG_RX.search(name):
            continue
        if re.search(r"vermouth|chinato|sak[eè]\b", name + " " + desc, re.I):
            continue
        yrs = YEAR_RX.findall(desc)
        sec = "Bianchi" if re.search(r"bianchi e orange", section, re.I) else _section_from_words(section)
        r = _row(venue_id, sec, _strip_year(name), _tidy(producer) or None,
                 f"{section} | {producer} | {name} | {desc} | {price}", price=price, vintage_src="",
                 region=_tidy(region).title() or None, grapes=_strip_year(re.sub(r"millesimato", "", desc)) or None)
        r.vintage = int(yrs[0]) if len(yrs) == 1 else find_vintage(name)
        rows.append(r)
    return rows


# ==========================================================================
# 1099 Este Bar 1975: schema.org Menu in JSON-LD; description 'grapes · producer'
# ==========================================================================
def b11_ld_menu(venue_id: str, raw: bytes) -> list[WineRow]:
    return _ld_menu(venue_id, raw, False)


def b11_ld_menu_pw(venue_id: str, raw: bytes) -> list[WineRow]:
    """1121 Zabariona: same JSON-LD, but the item name is 'PRODUCER — Wine' and the description
    'Region · Zone · Denomination (grapes) · tasting note'."""
    return _ld_menu(venue_id, raw, True)


def _ld_menu(venue_id: str, raw: bytes, producer_in_name: bool) -> list[WineRow]:
    soup = _soup(raw)
    rows = []

    def walk(o, section=""):
        if isinstance(o, list):
            for x in o:
                walk(x, section)
            return
        if not isinstance(o, dict):
            return
        t = o.get("@type")
        if t == "MenuSection":
            section = o.get("name") or section
        if t == "MenuItem":
            name = clean_space(o.get("name"))
            desc = clean_space(o.get("description"))
            offers = o.get("offers") or {}
            offers = offers[0] if isinstance(offers, list) and offers else offers
            price = parse_price(str(offers.get("price") or "")) if isinstance(offers, dict) else None
            if not name or GLASS_RX.search(section + " " + name) or SKIP_RX.search(section) or BIG_RX.search(name):
                return
            if producer_in_name:
                producer, _, name = name.partition(" — ")
                if not name:
                    return
                producer = producer.title() if producer.isupper() else producer
                m = re.search(r"(?:^|·)\s*([^·(]*?)\s*\(([^)]*)\)", desc)
                grapes = m.group(2) if m else ""
                denom = clean_space(m.group(1)) if m else ""
                if denom and re.search(r"\b(?:DOCG?|IGT|IGP|AOC|AOP|DOP|DO|Champagne)\b", denom) \
                        and re.sub(r"\s*\b(?:DOCG?|IGT|IGP|AOC|AOP|DOP|DO)\b\s*", " ", denom).strip().lower() \
                        not in name.lower():
                    name = f"{name} {denom}"
                if re.search(r"ross[io] e rosat", section, re.I):
                    head = desc.split(". ")[0]
                    section = "Rosati" if re.search(r"\brosat|\bros[eé]\b", head, re.I) else "Rossi"
            else:
                grapes, sep, producer = desc.rpartition(" · ")
            sec = section if not re.search(r"triple|selezion", section, re.I) else _section_from_words(name, grapes)
            if sec == "Vini" and grapes:
                sec = _section_from_words(grapes)
            rows.append(_row(venue_id, sec, _strip_year(name), producer or None, f"{section} | {name} | {desc} | {price}",
                             price=price, vintage_src=name, grapes=grapes or None))
            return
        for v in o.values():
            if isinstance(v, (list, dict)):
                walk(v, section)

    for sc in soup.select('script[type="application/ld+json"]'):
        try:
            walk(json.loads(sc.string or sc.get_text()))
        except ValueError:
            continue
    return rows


# ==========================================================================
# 1123 Bello al Rustichello: wine cards (h3 name, 'grapes — Producer, Region.' and '€ 22'), h2 sections
# ==========================================================================
def b11_rustichello(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for h3 in soup.find_all("h3"):
        d = h3.find_next_sibling("div")
        desc = _t(d)
        if " — " not in desc:
            continue
        box = h3.parent
        pe = box.find_next_sibling("div") if box else None
        ptxt = _t(pe)
        if "€" not in ptxt:
            continue
        h2 = h3.find_previous("h2")
        sec = _t(h2)
        name = _t(h3)
        if GLASS_RX.search(desc + " " + ptxt) or SKIP_RX.search(sec + " " + name) or re.search(r"vermouth|sherry", name, re.I):
            continue
        if BIG_RX.search(name) or HALF_RX.search(sec + " " + name + " " + desc):
            continue
        grapes, _, rest = desc.partition(" — ")
        producer, _, region = rest.rstrip(".").partition(", ")
        vintage = find_vintage(name)
        name = _tidy(re.sub(r"\s[’'](\d{2})\b", " ", name))
        section = "Bollicine" if re.fullmatch(r"bolle", sec, re.I) else _section_from_words(sec)
        r = _row(venue_id, section, name, producer or None, f"{sec} | {name} | {desc} | {ptxt}",
                 price=parse_price(ptxt), vintage_src="", region=region or None, grapes=grapes or None)
        r.vintage = vintage
        rows.append(r)
    return rows


# ==========================================================================
# 1129 Valentino: accordions (type > region), li 'Name 2023' + notes 'grapes - Producer' + price
# ==========================================================================
VALENTINO_SECTIONS = {"bolle": "Bollicine", "bianchi": "Bianchi", "vini macerati": "Orange", "rosati": "Rosati",
                      "rossi": "Rossi", "vini passiti": "Dolci"}


def b11_valentino(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for li in soup.select("li.valentino_menu__item"):
        titles = [_t(a.select_one(".valentino_acc__title")) for a in li.find_parents("div", class_="valentino_acc")]
        if not titles:
            continue
        section = VALENTINO_SECTIONS.get(titles[-1].lower())
        if not section:
            continue
        port = li.select_one(".menu_portata")
        notes_el = port.select_one(".menu_wagyu_notes") if port else None
        notes = _t(notes_el)
        if notes_el:
            notes_el.extract()
        name = _t(port)
        price = parse_price(_t(li.select_one(".menu_portata_price")))
        if not name or BIG_RX.search(name) or GLASS_RX.search(name + " " + notes):
            continue
        grapes, sep, producer = notes.rpartition(" - ")
        if not sep:
            grapes, producer = "", notes
        rows.append(_row(venue_id, section, _strip_year(name), _tidy(producer) or None,
                         f"{' > '.join(reversed(titles))} | {name} | {notes} | {price}", price=price, vintage_src=name,
                         region=titles[0].title() if len(titles) > 1 else None, grapes=grapes or None))
    return rows


# ==========================================================================
# 1065 Bar Manà: Elementor text widgets, bold span = 'Producer Wine 2023', <em> = grapes; h2 = type. No prices.
# ==========================================================================
MANA_SECTIONS = {"maison": "Champagne", "récoltant manipulant": "Champagne", "alta langa": "Bollicine",
                 "bollicine": "Bollicine", "trento doc": "Bollicine", "franciacorta": "Bollicine",
                 "oltrepò pavese": "Bollicine", "metodo classico": "Bollicine", "lambrusco": "Lambrusco",
                 "bianco": "Bianchi", "vini bianchi": "Bianchi", "rosso": "Rossi", "vini rossi": "Rossi",
                 "rosato": "Rosati", "rosati": "Rosati", "dolci": "Dolci", "passiti": "Dolci"}


def b11_mana(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for w in soup.select(".elementor-widget-text-editor"):
        h2 = w.find_previous(lambda t: t.name in ("h1", "h2") and _t(t).lower() in MANA_SECTIONS)
        section = MANA_SECTIONS.get(_t(h2).lower())
        if not section:
            continue
        for b in w.select('span[style*="font-weight: 700"], strong, b'):
            name = _t(b)
            if not name or len(name) < 3:
                continue
            em = b.find_next_sibling()
            grapes = _t(em) if em is not None and em.name == "em" else ""
            if not grapes and not YEAR_RX.search(name) and section not in ("Champagne", "Bollicine", "Lambrusco"):
                continue                                   # a region heading, not a wine
            if BIG_RX.search(name) or HALF_RX.search(name):
                continue
            sec = "Rosati" if re.search(r"rosat", grapes, re.I) and section != "Bollicine" else section
            wine = _strip_year(name)
            if grapes and not re.search(r"[\d,]", grapes) and len(grapes.split()) <= 3 and len(wine.split()) <= 2 \
                    and grapes.lower() not in wine.lower():
                wine = f"{wine} {grapes}"                 # 'Donnhoff' + 'Riesling'
            rows.append(_row(venue_id, sec, wine, None, f"{_t(h2)} | {name} | {grapes}",
                             vintage_src=name, grapes=grapes or None))
    return rows


# ==========================================================================
# 1124 La Trattoria: Jetpack food menu in tabs; li.menu-list__item (h4 name, price, desc, label = producer)
# ==========================================================================
def b11_jetpack_menu(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    tabs = {a.get("href", "").lstrip("#"): _t(a) for a in soup.select(".c-tabs__nav a")}
    rows = []
    for li in soup.select("li.menu-list__item"):
        pane = li.find_parent(class_="c-tabs__content-pane")
        tab = tabs.get(pane.get("id"), "") if pane else ""
        if GLASS_RX.search(tab) or SKIP_RX.search(tab) or (tabs and not tab):
            continue
        name = _t(li.select_one(".item_title"))
        desc = _t(li.select_one(".menu-list__item-content"))
        price = parse_price(_t(li.select_one(".menu-list__item-price")))
        lab = li.select_one(".menu-item-labels")
        if lab:
            for sr in lab.select(".screen-reader-text"):
                sr.decompose()
        producer = _t(lab) or None
        if not name or BIG_RX.search(name + " " + desc) or HALF_RX.search(name + " " + desc):
            continue
        h = li.find_parent("section")
        region = _t(h.select_one(".menu-group__title")) if h else ""
        wine = name if not desc or YEAR_RX.fullmatch(desc) else f"{name} {_strip_year(desc)}"
        rows.append(_row(venue_id, _section_from_words(tab), _tidy(wine), producer,
                         f"{tab} | {region} | {name} | {desc} | {producer} | {price}", price=price,
                         vintage_src=desc + " " + name, region=region or None))
    return rows


# ==========================================================================
# 1127 Bagno Ruvido: Enfold toggles under h3 types; <p><strong>Producer</strong> – Wine – grapes <strong>€ 25,00</strong>
# ==========================================================================
GRAPE_PART = re.compile(r"\d+\s*%|^naturale$|^macerat[oa]$|^tradizionale$|^\(?naturale\)?$", re.I)


def b11_ruvido(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for p in soup.select(".toggle_content p"):
        strongs = p.find_all("strong")
        txt = _t(p)
        m = re.search(r"€\s*([\d.,]+)\s*$", txt)
        if not m:
            continue
        price = parse_price(m.group(1))
        h3 = p.find_previous("h3")
        sec = _t(h3)
        if GLASS_RX.search(sec) or SKIP_RX.search(sec):
            continue
        body = txt[:m.start()]
        first = _t(strongs[0]) if strongs and "€" not in _t(strongs[0]) else ""
        parts = [_tidy(x) for x in re.split(r"\s+[–-]\s*|\s*[–]\s+", body) if _tidy(x)]
        producer = None
        if first and parts and len(parts) > 1 and (_tidy(first) == parts[0] or first.count("–") >= 2):
            producer = parts.pop(0)
        wine_parts = [x for x in parts if not GRAPE_PART.search(x)] or parts[:1]
        grapes = ", ".join(x for x in parts if GRAPE_PART.search(x)) or None
        if producer and producer.isupper():
            producer = producer.title()
        section = "Bollicine" if re.search(r"\bbolle", sec, re.I) else _section_from_words(sec)
        if section == "Bianchi" and re.search(r"\brosat|\bros[eè]\b", body, re.I):
            section = "Rosati"
        if section == "Bollicine" and re.search(r"francesi|champagne", sec, re.I):
            section = "Champagne"
        wine = re.sub(r"\s*\bmgm\b", "", " ".join(wine_parts), flags=re.I)
        rows.append(_row(venue_id, section, wine, producer, f"{sec} | {txt}", price=price,
                         grapes=grapes, fmt=1500 if re.search(r"\bmgm\b|magnum", body, re.I) else None))
    return rows


# ==========================================================================
# 1066 Molto / 1068 Il Luppolo e l'Uva: Wix Restaurants menus, one page per menu (b11_pages).
# Item name 'Region - Producer' (wine in the description) or 'WINE 2021 > PRODUCER' (grapes in the description).
# ==========================================================================
def b11_wix_menu(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for url, html in _pages(raw):
        m = re.search(r"[?&]menu=([^&#]+)", url)
        menu = m.group(1) if m else ""
        if GLASS_RX.search(menu) or SKIP_RX.search(menu) or not re.search(r"vin|bolle|bollicin|lambrus|bianc|ross|champ",
                                                                           menu, re.I):
            continue
        section = "Lambrusco" if "lambrus" in menu else _section_from_words(menu.replace("bolle", "bollicine"))
        soup = _soup(html)
        for sec in soup.select('[data-hook="section.container"]'):
            sname = _t(sec.select_one('[data-hook="section.name"]'))
            for it in sec.select('[data-hook="item.root"]'):
                name = _t(it.select_one('[data-hook="item.name"]'))
                desc = _t(it.select_one('[data-hook="item.description"]'))
                price = parse_price(_t(it.select_one('[data-hook="item.price"]')))
                if not name or GLASS_RX.search(name) or BIG_RX.search(name + " " + desc):
                    continue
                if " > " in name:                      # 'SAN VINCENZO 2025 > ANSELMI' / 'TRENTODOC > BRUT > X'
                    bits = [b.strip() for b in name.split(" > ")]
                    producer, wine, grapes, region = bits[-1], " ".join(bits[:-1]), desc, sname.title()
                elif re.search(r"\s-\s", name):         # "Valle d'Aosta - Ermes pavese" + 'Blanc de Morgex'
                    region, _, producer = name.partition(" - ")
                    wine, grapes = desc, None
                else:
                    producer, wine, grapes, region = None, name, desc, sname.title()
                if not wine:
                    continue
                producer = _tidy(producer) or None
                if producer and producer.isupper():
                    producer = producer.title()
                sec_ = section
                if section in ("Bianchi", "Rossi") and re.search(r"\brosat|\bros[eé]\b", wine + " " + (grapes or ""), re.I):
                    sec_ = "Rosati"
                rows.append(_row(venue_id, sec_, _strip_year(wine), producer, f"{menu} | {sname} | {name} | {desc} | {price}",
                                 price=price, vintage_src=wine, region=_tidy(region) or None, grapes=grapes or None))
    return rows


# ==========================================================================
# PDF lists
# ==========================================================================
def _pdf_lines(raw: bytes) -> list[str]:
    return [ln.rstrip() for ln in pdf_to_text(raw).splitlines()]


def _price_tok(s: str) -> float | None:
    return parse_price(re.sub(r"(?<=\d)[Oo]|[Oo](?=[\d,])", "0", s))   # '4O,00' typo


# 1101 Makorè: 'REGION / PRODUCER - WINE 2019     €. 80,00', centred upper-case section headings
def b11_makore(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    section = ""
    for ln in _pdf_lines(raw):
        st = ln.strip()
        if not st:
            continue
        m = re.match(r"^(.*?)\s+€\.?\s*([\dOo.,]+)\s*$", st)
        if not m:
            if st.isupper() and len(st) < 40:
                section = st
            continue
        if GLASS_RX.search(section) or GLASS_RX.search(st):
            continue
        body = m.group(1).strip()
        region, _, rest = body.rpartition(" / ")
        pm = re.match(r"^(.*?)\s*-\s+(.*)$", rest) or re.match(r"^(.*?)\s+([“\"].*)$", rest)
        producer, wine = (pm.group(1), pm.group(2)) if pm else (None, rest)
        if BIG_RX.search(wine) or SKIP_RX.search(wine):
            continue
        vintage = find_vintage(wine)
        wine = _tidy(re.sub(r"\bS\.A\.?$", "", _strip_year(wine)))
        sec = "Champagne" if section == "CHAMPAGNE" else _section_from_words(section)
        r = _row(venue_id, sec, wine, producer.title() if producer else None, f"{section} | {st}",
                 price=_price_tok(m.group(2)), vintage_src="", region=region.title() or None)
        r.vintage = vintage
        rows.append(r)
    return rows


# 1693 Cesarina: two columns per page, entry = wine line(s) + producer line, price at the column's right edge.
# Read word boxes (pdftotext -bbox-layout) and split the columns at x = 295.
DENOM_RX = re.compile(r"\bD\.?O\.?C|\bD\.?O\.?P|\bI\.?G\.?[TP]\b|\bAOC\b|\bA\.O\.C|champagne|metodo|millesimat|brut|"
                      r"(?<!\d)(?:19|20)\d{2}(?!\d)|\d+\s*%|\bBIO\b|riserva|superiore|\bda uve\b", re.I)
GRAPE_RX = re.compile(r"chardonnay|pinot|cabernet|sangiovese|merlot|nebbiolo|barbera|riesling|sauvignon|glera|"
                      r"trebbiano|albana|malvasia|lambrusco|sorbara|petit verdot|syrah|corvina|in purezza|lieviti|"
                      r"fermentato|sboccatura|dosaggio|zero\b|frizzante|spumante|passito|verdot|\bfranc\b|colorino|canaiolo|"
                      r"sangioveto|ciliegiolo|rondinella|corvinone|aglianico|primitivo|negroamaro|nero d.avola|zibibbo|"
                      r"moscato|grechetto|vermentino|garganega|friulano|ribolla|schiava|lagrein|teroldego|refosco|"
                      r"carm[eè]n[eè]re|meunier|\bmalbec", re.I)
PROD_RX = re.compile(r"^(?:Az\.|Azienda|Soc\.|Societ|Cantin[ae]|Tenut[ae]|Fattoria|Poder[ei]|Produttore|Maison|Domaine|"
                     r"Ch[aâ]teau|Marchesi|Vignai|Agricola|Viticoltori|Famiglia|Casa |Cav\.|Bodega)|\([A-Z]{2}\)\s*$|"
                     r"\s-\s[A-Z][\w'’. ]+$")
SECTION_WORDS = [("mezze bottiglie", "MEZZE"), ("spumant", "Bollicine"), ("champagne", "Champagne"),
                 ("vini bianchi", "Bianchi"), ("rosati", "Rosati"), ("vini rossi", "Rossi"), ("super tuscan", "Rossi"),
                 ("dolci", "Dolci"), ("passit", "Dolci"), ("dessert", "Dolci")]


def _bbox_lines(raw: bytes) -> list[list[tuple[float, float, str]]]:
    import subprocess
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        out = subprocess.run(["pdftotext", "-bbox-layout", f.name, "-"], capture_output=True, check=False)
    soup = BeautifulSoup(out.stdout.decode("utf-8", errors="replace"), "html.parser")
    pages = []
    for pg in soup.find_all("page"):
        lines = []
        for ln in pg.find_all("line"):
            words = [w.get_text() for w in ln.find_all("word")]
            if words:
                lines.append((float(ln["xmin"]), float(ln["ymin"]), clean_space(" ".join(words))))
        pages.append(lines)
    return pages


def b11_cesarina(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    section, half = "", False
    for lines in _bbox_lines(raw):
        section = section
        tops = " ".join(t for x, y, t in lines if y < 70).lower()
        if "mezze bottiglie" in tops:
            half = True
        elif any(w in tops for w, _ in SECTION_WORDS):
            half = False
        heads = []                                             # section headings span both columns
        for x, y, t in sorted(lines, key=lambda v: v[1]):
            head = next((name for w, name in SECTION_WORDS if w in t.lower()), None)
            if head and head != "MEZZE" and t.upper() == t:
                heads.append((y, head))
        start_section = section
        for col in (0, 1):
            section = start_section
            cl = sorted([(y, x, t) for x, y, t in lines if (x < 295) == (col == 0)])
            prices = [(y, parse_price(t)) for y, x, t in cl if t.startswith("€")]
            cur: list[tuple[float, str]] = []
            last_prod_y = last_head_y = -99.0
            for y, x, t in cl:
                if t.startswith("€") or re.fullmatch(r"\d{1,2}|ti", t):
                    continue
                section = next((h for hy, h in reversed(heads) if hy <= y + 2), section)
                if t.upper() == t and not re.search(r"\d", t) and len(t) < 45:
                    cur, last_head_y = [], y
                    continue                                   # section / region heading
                if re.match(r"^[A-Z][A-Z'’ -]{3,} - [A-ZÀ-Ü][a-zà-ü]", t) or \
                        (re.match(r"^[A-Z][A-Z'’-]{3,}\b", t) and t.count(" - ") >= 2 and not DENOM_RX.search(t)):
                    cur, last_head_y = [], y
                    continue                                   # 'PIEMONTE - Piedmont - Piamonte'
                if not cur and y - last_head_y < 16 and not DENOM_RX.search(t):
                    continue                                   # second line of a region heading ('Julienne')
                if not cur and y - last_prod_y < 16 and re.search(r"\([A-Z]{2}\)$|^[A-Z][a-z]+ \(", t) \
                        and not DENOM_RX.search(t):
                    continue                                   # 'Terme (BO)': end of the producer line
                if not cur and re.match(r"^(?:Az\.|Azienda|Soc\.|Societ)", t):
                    continue                                   # producer line whose wine is on the previous page
                is_prod = bool(cur) and re.search(r"\s[-–]\s.*\([A-Z]{2}\)\s*$", t) or bool(cur) and not DENOM_RX.search(t) and not GRAPE_RX.search(t) and not t[0] in "-–(" \
                    and not t[0].islower() and (PROD_RX.search(t) or DENOM_RX.search(" ".join(c for _, c in cur)))
                if not is_prod:
                    cur.append((y, t))
                    continue
                y0 = cur[0][0]
                cand = [(abs(py - y0), pv) for py, pv in prices if y0 - 12 <= py <= y + 2]
                price = min(cand)[1] if cand else None
                name = clean_space(" ".join(c for _, c in cur))
                cur, last_prod_y = [], y
                if GLASS_RX.search(name) or not name or not section:
                    continue
                vintage = find_vintage(re.sub(r"sboccatura\s*(?:19|20)\d{2}", " ", name, flags=re.I))
                wine = _tidy(re.sub(r"\s*[-–]\s*(?=[-–]|$)", " ", YEAR_RX.sub(" ", name)))
                wine = _tidy(re.sub(r"\s+[-–]\s+[-–]\s+", " - ", wine))
                wine = _tidy(re.split(r"\s*[-–]?\s*\bda uve\b", wine, flags=re.I)[0])
                sec = section
                if sec == "Bianchi" and re.search(r"rosat|chiaretto|ros[eè]\b", name, re.I):
                    sec = "Rosati"
                producer = re.split(r"\s+[-–]\s+(?=[A-Z][\w'’. ]+(?:\([A-Z]{2}\))?$)", t)[0]
                r = _row(venue_id, sec, wine, _tidy(producer) or None, f"{section} | {name} | {t} | {price}",
                         price=price, vintage_src="", fmt=375 if half else None)
                r.vintage = vintage
                rows.append(r)
    return rows


# ==========================================================================
# 1073 Nuova Drogheria / 1103 Bottiglieria Estense: PrestaShop miniatures (shops.prestashop_fetch blob)
# manufacturer line when present, else 'Wine - Producer' in the title; 'Non disponibile' dropped
# ==========================================================================
HOUSE_RX = re.compile(r"^(?:domaine|ch[aâ]teau|maison|cantin[ae]|tenut[ae]|azienda|az\.|podere|fattoria|bodegas?|"
                      r"weingut|champagne)\b", re.I)


def b11_presta(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for blk in soup.select("section[data-cat]") or [soup]:
        cat = blk.get("data-cat") or ""
        for a in blk.select("article.js-product-miniature, article.product-miniature"):
            title = _t(a.select_one(".product-title"))
            if not title:
                continue
            if re.search(r"non disponibile|esaurit|out of stock", _t(a.select_one(".product-miniature-actions, "
                                                                                  ".product-availability")), re.I):
                continue
            price = parse_price(_t(a.select_one(".price, .product-price")))
            producer = _t(a.select_one(".product-manufacturer")) or None
            wine = title
            if producer:
                wine = _tidy(re.sub(r"^" + re.escape(producer) + r"\b", "", title, flags=re.I)) or title
            elif " - " in title:
                parts = [x.strip() for x in title.split(" - ")]
                i = next((k for k, x in enumerate(parts) if HOUSE_RX.match(x)), len(parts) - 1)
                producer = parts[i]
                wine = " - ".join(parts[:i] + parts[i + 1:])
                if re.fullmatch(r"(?:19|20)\d{2}", producer):
                    producer, wine = None, title
            if _is_not_wine(title, cat) or SKIP_RX.search(title + " " + cat) or FOOD_RX.search(title):
                continue
            sec = _section_from_words(cat)
            if sec in ("Bianchi", "Rossi", "Vini") and re.search(r"\bros[eéè]\b|rosato|rosado", title, re.I):
                sec = "Rosati"
            if sec == "Bianchi" and re.search(r"^champagne\b", title, re.I):
                sec = "Champagne"
            r = _row(venue_id, sec, _strip_year(wine), producer, f"{cat} | {title} | {price}", price=price,
                     vintage_src=title, fmt_src=title)
            if r.format_ml >= 1500 or r.format_ml < 700:
                continue
            rows.append(r)
    return rows


# 1126 Bagno Torakiki: 'Wine - Producer' (or 'Producer - Wine'), a 'grapes | zone | notes' line, then
# '25 | 45 magnum | 6 calice' (bottle first)
TORAKIKI_HEADS = re.compile(r"^(?:bollicine|bianchi|rossi|ros[eèé]|rosati|orange|dolci|vini dall.\s*italia|vini dal mondo|"
                            r"romagna i vini di casa.*|francia|portogallo|spagna|germania|austria|slovenia|italia|"
                            r"carta vini)$", re.I)


def b11_torakiki(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [clean_space(x) for x in _pdf_lines(raw) if x.strip()]
    entries, name, desc, section = [], [], [], ""
    for ln in lines:
        if TORAKIKI_HEADS.match(ln):
            if re.match(r"bollicine|bianchi|rossi|ros[eèé]|rosati|orange|dolci", ln, re.I):
                section = ln
            elif re.match(r"francia|portogallo|spagna|germania|austria|slovenia|italia", ln, re.I):
                section = ""                                   # a new country: type comes next (or is unknown)
            name, desc = [], []
            continue
        m = re.match(r"^(\d{1,4}(?:[.,]\d{1,2})?)(?:\s*\|.*)?$", ln)
        if m and name:
            entries.append((section, " ".join(name), " ".join(desc), parse_price(m.group(1)), ln))
            name, desc = [], []
            continue
        if "|" in ln or desc:
            desc.append(ln)
        else:
            name.append(ln)
    counts: dict[str, int] = {}
    for _, n, *_ in entries:
        for part in re.split(r"\s+-\s+|\s+-$|^-\s+", n):
            if part.strip():
                counts[part.strip().lower()] = counts.get(part.strip().lower(), 0) + 1
    rows = []
    for section, n, desc, price, pl in entries:
        parts = [x.strip() for x in re.split(r"\s+-\s*|\s*-\s+", n) if x.strip()]
        producer = None
        if len(parts) >= 2:
            i = 0 if counts.get(parts[0].lower(), 0) > 1 and counts.get(parts[-1].lower(), 0) <= 1 else len(parts) - 1
            producer = re.sub(r"\s+[a-zà-ù]+,.*$", "", parts.pop(i))
        wine = " ".join(parts)
        if SKIP_RX.search(wine) or GLASS_RX.search(wine):
            continue
        sec = "Champagne" if re.search(r"champagne", wine + " " + desc, re.I) else _section_from_words(section)
        rows.append(_row(venue_id, sec, _strip_year(wine), producer, f"{section} | {n} | {desc} | {pl}", price=price,
                         vintage_src=wine, grapes=desc.split("|")[0].strip() or None))
    return rows


# 1071 Parì: upper-case 'PRODUCER WINE 2024 30 €' lines (grapes on the next line), 'Bianchi/White' headings;
# '*IN ARRIVO*' (not yet in the cellar) dropped. Producer = prefix repeated across the list (roma.ProducerSplitter).
def b11_pari(venue_id: str, raw: bytes) -> list[WineRow]:
    from .roma import ProducerSplitter
    items, section = [], ""
    for ln in _pdf_lines(raw):
        st = clean_space(ln)
        if re.fullmatch(r"[A-Za-zèé ]+/[A-Za-z ]+", st):
            section = st
            continue
        m = re.match(r"^(.*?)\s+(\d{1,4}(?:[.,]\d{1,2})?)\s*€\s*(\*.*\*)?$", st)
        if not m or (m.group(3) and re.search(r"arrivo", m.group(3), re.I)):
            continue
        if GLASS_RX.search(section + " " + st) or HALF_RX.search(st) or re.search(r"\bcl\s*37", st, re.I):
            continue
        items.append((section, m.group(1), parse_price(m.group(2)), st))
    sp = ProducerSplitter([YEAR_RX.sub(" ", t) for _, t, _, _ in items])
    rows = []
    for section, body, price, st in items:
        vintage = find_vintage(body)
        text = clean_space(re.sub(r"\bBIO\b", " ", YEAR_RX.sub(" ", body)))
        wine, producer, guessed = sp.split(text)
        if guessed:                                            # one-off prefix: keep the whole text as the name
            wine, producer = text, None
        if producer:
            producer = producer.title()
        sec = "Champagne" if "CHAMPAGNE" in body else _section_from_words(section)
        r = _row(venue_id, sec, wine, producer, f"{section} | {st}", price=price, vintage_src="")
        r.vintage = vintage
        rows.append(r)
    return rows


# ==========================================================================
# 1117 Corte Cabiria: WP restaurant price list (wprpl): h2 type+country, h3 'Producer (Region)', item title,
# grapes, then one row per vintage with its price
# ==========================================================================
def b11_cabiria(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for item in soup.select(".wprpl_item"):
        h2 = item.find_previous("h2")
        sec = _t(h2)
        if GLASS_RX.search(sec) or SKIP_RX.search(sec) or BIG_RX.search(sec) or \
                not re.search(r"vini|spumant", sec, re.I):
            continue
        h3 = item.find_previous("h3", class_="wprpl_categoryTitle")
        ptxt = _t(h3)
        m = re.match(r"^(.*?)\s*\(([^)]*)\)\s*$", ptxt)
        producer, region = (m.group(1), m.group(2)) if m else (ptxt, None)
        sub = item.find_previous("p", class_="subtitle")
        region = _t(sub) or region
        name = _t(item.select_one(".wprpl_title"))
        grapes = _t(item.select_one(".wprpl_descr"))
        if not name or BIG_RX.search(name) or HALF_RX.search(name):
            continue
        row = item.find_parent(class_="wprpl_row")
        section = _section_from_words(sec.replace("spumanti", "spumanti "))
        if re.search(r"spumanti", sec, re.I) and re.search(r"francia", sec, re.I) and re.search(r"champagne", name + " " + (region or ""), re.I):
            section = "Champagne"
        for var in (row.select(".wprpl_rowVar") if row else []):
            vn = _t(var.select_one(".wprpl_varName"))
            price = parse_price(_t(var.select_one(".wprpl_varPrice")))
            if HALF_RX.search(vn) or BIG_RX.search(vn):
                continue
            r = _row(venue_id, section, name, producer or None, f"{sec} | {ptxt} | {name} | {grapes} | {vn} | {price}",
                     price=price, vintage_src=vn, region=region, grapes=grapes or None)
            rows.append(r)
    return rows


# 1063 Anna: 'Region, grapes, “Wine”, PRODUCER € 20,00' one per line; producer = the upper-case run
REGION_NAMES = re.compile(r"^(?:abruzzo|basilicata|calabria|campania|emilia|friuli|lazio|liguria|lombardia|marche|molise|"
                          r"piemonte|puglia|sardegna|sicilia|toscana|trentino|umbria|valle d.aosta|veneto|francia|"
                          r"germania|grecia|slovenia|georgia|spagna|turchia|austria|portogallo|italia)\b", re.I)
UP_STOP = {"DOC", "DOCG", "IGT", "IGP", "AOC", "GC", "BIO", "S.P", "II", "III", "AC"}


def _upper_run(text: str) -> tuple[str | None, str]:
    """Longest run of upper-case words (the producer, as Anna prints it) and the text without it."""
    toks = text.split()
    best, cur = (0, 0), None
    for i, t in enumerate(toks + [""]):
        core = re.sub(r"[^\wÀ-Ü’'&.+-]", "", t)
        up = len(re.sub(r"[^A-Za-zÀ-ÿ]", "", core)) >= 2 and core == core.upper() and core not in UP_STOP \
            or (cur is not None and re.fullmatch(r"\d{2,4}|&|E|DI|DE|DEL|DELLA|LA|LE|IL", core))
        if up and cur is None:
            cur = i
        if not up and cur is not None:
            while cur < i and re.fullmatch(r"\d+|&|E|DI|DE|DEL|DELLA|LA|LE|IL", re.sub(r"[^\w&]", "", toks[i - 1])):
                i -= 1
            if i - cur > best[1] - best[0]:
                best = (cur, i)
            cur = None
    if best[1] == best[0]:
        return None, text
    prod = " ".join(toks[best[0]:best[1]])
    rest = " ".join(toks[:best[0]] + toks[best[1]:])
    return _tidy(re.sub(r"[,.]+$", "", prod)), rest


def b11_anna(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section = [], ""
    for ln in _pdf_lines(raw):
        st = clean_space(ln)
        m = re.search(r"€?\s*(\d{1,4}[.,]\d{2})\s*(?:€\s*)?(.*)$", st)
        if not m or not re.search(r"€|\d,\d{2}\s*$", st):
            if st and len(st) < 30 and not re.search(r"\d", st):
                section = st
            continue
        tail = m.group(2)
        if re.search(r"non disponibile", tail, re.I) or GLASS_RX.search(section + " " + st):
            continue
        body = st[:m.start()].strip().rstrip(",")
        body_np = re.sub(r",?\s*\b[A-Z][a-zà-ù’']+(?:\s+(?:in|di|del|S\.|[A-Z][a-zà-ù’']+))*\s*\([A-Z]{2}\)", " ", body)
        producer, rest = _upper_run(body_np)
        vintage = find_vintage(rest) or find_vintage(body)
        rest = re.sub(r"\([A-Z]{2}\)", " ", rest)
        segs = [x.strip(" .") for x in re.split(r",|\s[–-]\s", rest) if x.strip(" .")]
        if segs and REGION_NAMES.match(segs[0]) and len(segs) > 1:
            region = segs.pop(0)
            while segs and REGION_NAMES.match(segs[0]) and len(segs) > 1:
                segs.pop(0)
        else:
            region = None
        wine = _tidy(YEAR_RX.sub(" ", " ".join(segs)).replace("“", "“").strip())
        wine = _tidy(re.sub(r"[“”\"‘’']{2,}", "\"", wine))
        wine = re.sub(r"\s+([”\"’])(?=\s|$)", r"\1", re.sub(r"([“])\s+", r"\1", wine))
        if not wine:
            continue
        sec = _section_from_words(section) if not re.search(r"lambrusc", section, re.I) else "Lambrusco"
        if sec in ("Bianchi", "Rossi") and re.search(r"\brosat|cerasuolo|\bros[eé]\b", body, re.I):
            sec = "Rosati"
        if re.search(r"bianchi|white", section, re.I) is None and section == "Bianchi":
            sec = "Bianchi"
        if producer and producer.isupper():
            producer = producer.title()
        r = _row(venue_id, "Champagne" if re.search(r"champagne", body, re.I) and sec == "Bollicine" else sec,
                 wine, producer, f"{section} | {st}", price=parse_price(m.group(1)), vintage_src="", region=region)
        r.vintage = vintage
        rows.append(r)
    return rows


# 1104 Castello di Fossadalbero: '“Name” Denomination, Producer      24', then tasting notes; some prices
# sit alone on a later line (given to the oldest entry still without a price)
FOSSA_HEAD = re.compile(r"^(?:vini\s+)?(?:bianchi|rossi|rosati|bollicine|dolci|passiti)\b|^(?:metodo (?:charmat|classico)|"
                        r"champagne)\b", re.I)


def b11_fossadalbero(venue_id: str, raw: bytes) -> list[WineRow]:
    entries, section, open_prod = [], "", False
    for ln in _pdf_lines(raw):
        st = clean_space(ln)
        if not st:
            continue
        if re.fullmatch(r"\d{1,4}", st):
            todo = next((e for e in entries if e["price"] is None), None)
            if todo:
                todo["price"] = float(st)
            continue
        if FOSSA_HEAD.match(st) and len(st) < 40 and not re.search(r"\d{2}\s*$", st):
            section, open_prod = st, False
            continue
        if open_prod and not re.search(r"%|;", st) and not st[0].islower():
            entries[-1]["text"] += " " + st                    # producer wrapped on the next line
            open_prod = False
            continue
        open_prod = False
        if re.search(r"%|;", st) or st[0].islower() or st.startswith(("+39", "“Siamo", "e al ")) or "," not in st:
            continue
        m = re.match(r"^(.*?)\s+(\d{1,4})$", st)
        text, price = (m.group(1), float(m.group(2))) if m else (st, None)
        entries.append({"section": section, "text": text.rstrip(), "price": price})
        open_prod = text.rstrip().endswith(",")
    rows = []
    for e in entries:
        text = e["text"].rstrip(", ")
        wine, _, producer = text.rpartition(", ")
        if not wine:
            continue
        producer, _, denom = producer.partition(" – ")           # 'La Tordera – Prosecco Valdobbiadene DOCG Brut'
        if denom:
            wine = f"{wine} {denom}"
        sec = e["section"]
        section = "Champagne" if re.fullmatch(r"champagne", sec, re.I) else \
            "Bollicine" if re.match(r"metodo", sec, re.I) else _section_from_words(sec)
        if GLASS_RX.search(sec + " " + wine) or BIG_RX.search(wine):
            continue
        r = _row(venue_id, section, _strip_year(wine), producer.strip(), f"{sec} | {text} | {e['price']}",
                 price=e["price"], vintage_src=wine)
        rows.append(r)
    return rows


# 1119 Mercato Coperto (enoteca): 'Wine – Denomination 2024      28' then 'Producer | grapes | Magnum 1,5 L.';
# the table of contents ('Champagne  pag. 8') names the sections; glasses, cocktails and spirits skipped
def _mc_section(name: str, prev: str) -> str | None:
    n = name.lower()
    if re.search(r"calice|cocktail|distillat|grapp|limoncell|bibite|acqua|spadoni|amari", n):
        return None
    if "champagne" in n:
        return "Champagne"
    if re.search(r"spumant|franciacorta|bollicin", n):
        return "Bollicine"
    if "bianch" in n:
        return "Bianchi"
    if re.search(r"\brosa\b|rosat", n):
        return "Rosati"
    if "ross" in n:
        return "Rossi"
    if "dolc" in n:
        return "Dolci"
    if "oltre confine" in n:
        return prev
    return None


MC_HEAD = re.compile(r"^(?:champagne|spumanti\b.*|altri vini spumanti|i (?:bianchi|rossi|rosa|rosati)\b.*|oltre confine|"
                     r"vini dolci\b.*|distillati\b.*|.*\bcalice|cocktails?|per iniziare.*|dalla francia.*|"
                     r".*selezione leonardo spadoni.*|grappa\b.*|limoncello\b.*|le bibite|acqua|amari\b.*)$", re.I)


def b11_mercato(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [clean_space(x) for x in _pdf_lines(raw)]
    toc = {}
    rows, section, active = [], None, False
    started = False
    i = 0
    while i < len(lines):
        st = lines[i]
        i += 1
        if not st or re.search(r"\bpag\.\s*\d+$", st):
            continue
        if MC_HEAD.match(st) and len(st) < 60:
            started = True
            new = _mc_section(st, section or "")
            active = new is not None
            section = new or section
            continue
        if not started or not active:
            continue
        m = re.match(r"^(.*?)\s+(\d{1,3}(?:,\d{1,2})?)(?:\s+\d{1,3})?$", st)
        if not m or not re.search(r"[A-Za-z]{3}", m.group(1)):
            continue
        body = m.group(1)
        nxt = next((x for x in lines[i:i + 2] if x), "")
        producer, extra = None, ""
        if "|" in nxt or (nxt and len(nxt) < 50 and not nxt.endswith(".") and not re.search(r"\s\d{1,4}(?:,\d)?$", nxt)
                          and not MC_HEAD.match(nxt)):
            parts = [x.strip() for x in nxt.split("|")]
            producer, extra = re.split(r"\s+-\s+", parts[0])[0], " ".join(parts[1:])
        if BIG_RX.search(extra + " " + body) or HALF_RX.search(extra + " " + body) or re.search(r"demi\b|mathusalem",
                                                                                                   extra, re.I):
            continue
        if SKIP_RX.search(body) or GLASS_RX.search(body):
            continue
        vintage = find_vintage(re.sub(r"[’'‘]\d{2}\b", " ", body)) if YEAR_RX.search(body) else None
        wine = _tidy(re.sub(r"\s+[–-]\s+", " ", YEAR_RX.sub(" ", body)))
        sec = section
        if sec in ("Bianchi", "Rossi") and re.search(r"\brosat|\bros[eé]\b", body, re.I):
            sec = "Rosati"
        if sec == "Champagne" and re.search(r"franciacorta|trento", body, re.I):
            sec = "Bollicine"
        r = _row(venue_id, sec, wine, _tidy(producer) or None, f"{section} | {st} | {nxt}",
                 price=parse_price(m.group(2)), vintage_src="", grapes=extra or None)
        r.vintage = vintage
        rows.append(r)
    return rows


# 1061 Strada Facendo: column layout 'NAME   denomination   Producer   2021   € 36.00'; 'VINI A CALICE' and
# 'I GRANDI FORMATI' pages skipped, vintage-only rows (other vintages / formats of the line above) skipped
SF_HEAD = re.compile(r"^(?:segue\s+)?(?:vini\b.*|spumanti\b.*|champagnes?|il barolo|il barbaresco|i grandi formati)$", re.I)


def b11_stradafacendo(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, skip, calice = [], "", True, False
    for ln in _pdf_lines(raw):
        st = clean_space(ln)
        if not st:
            continue
        if SF_HEAD.match(st):
            h = st.lower()
            if re.search(r"calice|grandi formati", h):
                skip = calice = True
                continue
            if calice and len(h.split()) < 2:
                continue
            calice = False
            if h.startswith("segue") or h in ("il barolo", "il barbaresco"):
                if h.startswith("segue") and not re.search(r"vini|spumant|champ", h):
                    continue
            skip = False
            section = re.sub(r"^segue\s+", "", st, flags=re.I)
            continue
        if skip:
            continue
        m = re.search(r"(?:(\d{4})\s+)?(½\s*)?€\s*([\d.,]+)\s*$", ln)
        if not m:
            continue
        body = ln[:m.start()].rstrip()
        if not re.search(r"[A-Za-z]{2}", body) or m.group(2) or re.search(r"lt\.?\s*[0-9]", body):
            continue
        price_txt = m.group(3)
        price = parse_price(price_txt if re.search(r"[.,]\d{2}$", price_txt) else price_txt[:-2] + "." + price_txt[-2:])
        vintage = m.group(1)
        vm = re.search(r"\s((?:19|20)\d{2})\s*$", body)        # 'Produttori Di Barbaresco 2019'
        if vm and not vintage:
            vintage, body = vm.group(1), body[:vm.start()]
        cols = [c.strip(" .") for c in re.split(r"\s{2,}", body.strip()) if c.strip(" .")]
        if len(cols) >= 2:
            producer, wine = cols[-1], " ".join(cols[:-1])
        else:
            producer, wine = None, cols[0] if cols else ""
        if producer and producer.isupper():
            wine, producer = f"{wine} {producer}", None
        wine = _tidy(wine)
        if not wine:
            continue
        sec = "Champagne" if re.match(r"champagne", section, re.I) else \
            "Dolci" if re.search(r"dolce", section, re.I) else \
            "Rossi" if re.match(r"il bar", section, re.I) else _section_from_words(section)
        if sec == "Champagne":
            producer = None                                    # that column is the village (Epernay, Oger...)
        if re.match(r"vini rossi", section, re.I) is None and re.search(r"bianch", section, re.I) is None \
                and sec in ("Bianchi", "Rossi") and re.search(r"\bros[eè]\b", wine, re.I):
            sec = "Rosati"
        r = _row(venue_id, sec, wine, producer, f"{section} | {st}", price=price, vintage_src="")
        r.vintage = int(vintage) if vintage else None
        rows.append(r)
    return rows


# 1062 Ristretto: 'Producer and wine   2022   €35' one per line under CHAMPAGNE / CREMANT / BOLLICINE / BIANCHI /
# ROSSI headings; producer is inside the name (producer_from_name), magnums skipped
def b11_ristretto(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section = [], ""
    for ln in _pdf_lines(raw):
        st = clean_space(ln)
        if not st:
            continue
        flat = st.replace(" ", "").upper()
        if "€" not in st:
            if re.match(r"^(CHAMPAGNE|CREMANT|BOLLICINE|BIANCHI|ROSSI|ROSATI|DOLCI|PASSITI)", flat):
                section = "Champagne" if flat.startswith("CHAMPAGNE") else \
                    "Bollicine" if flat.startswith(("CREMANT", "BOLLICINE")) else _section_from_words(st)
            continue
        m = re.match(r"^(.*?)\s*(?:((?:19|20)\d{2})\s*)?€\s*(\d+(?:[.,]\d{1,2})?)\s*$", st)
        if not m or not section:
            continue
        name = m.group(1).strip()
        if BIG_RX.search(name) or HALF_RX.search(name) or GLASS_RX.search(name):
            continue
        sec = section
        if sec in ("Bianchi", "Rossi") and re.search(r"\brosat|\bros[eé]\b", name, re.I):
            sec = "Rosati"
        r = _row(venue_id, sec, _tidy(name), None, f"{section} | {st}", price=parse_price(m.group(3)), vintage_src="")
        r.vintage = int(m.group(2)) if m.group(2) else None
        rows.append(r)
    return rows


# 1125 La Rustica: menu PDF; after 'Carta dei Vini' lines '“Wine” Denomination 2024 (grapes) Producer    22'
# under 'Spumanti e Frizzanti / Vini Bianchi / Vini Rossi ... 75 cl'; the 37,5 cl block and dishes skipped
RUS_SPLIT = re.compile(r"(?:\b(?:19|20)\d{2}\b|\)|\b(?:DOCG|DOC|IGT|IGP|ZGP|Bio|Brut|Riserva|Superiore)\b)(?!.*(?:\b(?:19|20)\d{2}\b|"
                       r"\)|\b(?:DOCG|DOC|IGT|IGP|ZGP|Bio|Brut|Riserva|Superiore)\b))")


def b11_rustica(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, started = [], None, False
    for ln in _pdf_lines(raw):
        st = clean_space(ln)
        if not st:
            continue
        if re.fullmatch(r"carta dei vini", st, re.I):
            started = True
            continue
        if not started:
            continue
        hm = re.match(r"^(mezze bottiglie|spumanti.*?|vini .*?)\s+(\d+(?:,\d)?\s*cl)$", st, re.I)
        if hm:
            section = None if hm.group(2).startswith("37") else \
                "Bollicine" if re.match(r"spumant", st, re.I) else _section_from_words(hm.group(1))
            continue
        if section is None:
            continue
        m = re.match(r"^(.*?)\s+(\d{1,3}(?:,\d{1,2})?)$", st)
        if not m or "cl" in m.group(1).split()[-1:]:
            continue
        body = m.group(1)
        sm = None
        for sm in re.finditer(r"\b(?:19|20)\d{2}\b(?:\s*\([^)]*\))?|\)", body):
            pass
        if not sm:
            for sm in RUS_SPLIT.finditer(body):
                pass
        if sm and sm.end() < len(body):
            wine, producer = body[:sm.end()], body[sm.end():].strip()
        else:
            wine, producer = body, None
        vintage = find_vintage(body)
        wine = _tidy(YEAR_RX.sub(" ", wine))
        sec = section
        if re.search(r"spumante|frizzante", body, re.I):
            sec = "Bollicine"
        r = _row(venue_id, sec, wine, producer or None, f"{section} | {st}", price=parse_price(m.group(2)), vintage_src="")
        r.vintage = vintage
        rows.append(r)
    return rows


# 1105 Cusina e Butega: ThimPress menu widget; the 'cantina' widget has items with data-filter = category,
# name, price and a short info 'Denomination - Producer' (or just the producer)
def b11_butega(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    box = soup.find(id="cantina")
    rows = []
    for it in (box.select("div.item[data-filter]") if box else []):
        cat = it.get("data-filter", "")
        if not re.match(r"vini|spumant", cat) or "calice" in cat or "caraff" in cat:
            continue
        name = _t(it.select_one(".name a"))
        price = parse_price(_t(it.select_one(".price")))
        info = _t(it.select_one(".short-info")).replace("\xad", "")
        if HALF_RX.search(info + " " + name) or re.search(r"1/2", info + name) or not name:
            continue
        info = re.sub(r"\.?\s*Bicchiere.*$", "", info).strip()
        parts = re.split(r"\s+[-–]\s*|\s*[-–]\s+|(?<=IGT)-", info)
        m = re.match(r"^(.*\b(?:IGT|IGP|DOCG|DOC|DOP|ros[eè]|Sauvignon))\s+(\S.+)$", info)
        if len(parts) == 1 and m and not re.match(r"^(?:Blanc|100|fermo|Emilia)\b", m.group(2)):
            parts = [m.group(1), m.group(2)]
        if len(parts) > 1:
            denom, producer = " ".join(parts[:-1]), parts[-1]
        elif re.search(r"\b(?:az\.|cantin|tenuta|poderi|san patrignano|cesari|lombardini|mattarelli)", info, re.I) \
                or (info and not re.search(r"\b(?:DOC|DOCG|IGT|IGP|DOP|brut|riserva|sangiovese|sauvignon|lambrusco)\b",
                                          info, re.I)):
            denom, producer = "", info
        else:
            denom, producer = info, None
        wine = _tidy(f"{name} {denom}" if denom and denom.lower() not in name.lower() else name)
        section = {"vini-rossi": "Rossi", "vini-bianchi": "Bianchi", "spumanti-2": "Bollicine",
                   "vini-dolci-2": "Dolci"}.get(cat, _section_from_words(cat))
        if section in ("Bianchi", "Rossi") and re.search(r"\bros[eè]\b|rosato", wine, re.I):
            section = "Rosati"
        if section == "Rossi" and re.search(r"lambrusco|frizzante", wine, re.I):
            section = "Lambrusco" if "lambrusco" in wine.lower() else section
        lead = re.match(r"^(?:19|20)\d{2}\s", wine)               # '1978 Cabernet Franc' is San Patrignano's label
        rows.append(_row(venue_id, section, wine if lead else _strip_year(wine), producer,
                         f"{cat} | {name} | {info} | {price}", price=price, vintage_src="" if lead else wine))
    return rows


REGION_IMPORTERS = {
    "b11_butega": b11_butega,
    "b11_rustica": b11_rustica,
    "b11_ristretto": b11_ristretto,
    "b11_stradafacendo": b11_stradafacendo,
    "b11_mercato": b11_mercato,
    "b11_fossadalbero": b11_fossadalbero,
    "b11_anna": b11_anna,
    "b11_cabiria": b11_cabiria,
    "b11_pari": b11_pari,
    "b11_torakiki": b11_torakiki,
    "b11_presta": b11_presta,
    "b11_cesarina": b11_cesarina,
    "b11_makore": b11_makore,
    "b11_wix_menu": b11_wix_menu,
    "b11_ruvido": b11_ruvido,
    "b11_jetpack_menu": b11_jetpack_menu,
    "b11_mana": b11_mana,
    "b11_valentino": b11_valentino,
    "b11_rustichello": b11_rustichello,
    "b11_ld_menu": b11_ld_menu,
    "b11_ld_menu_pw": b11_ld_menu_pw,
    "b11_woo": b11_woo,
    "b11_woo_nobig": b11_woo_nobig,
    "b11_vinoteca": b11_vinoteca,
    "b11_picari": b11_picari,
    "b11_cervetta": b11_cervetta,
    "b11_materia": b11_materia,
    "b11_nuvole": b11_nuvole,
    "b11_yun": b11_yun,
    "b11_salsedine": b11_salsedine,
}

REGION_FETCHERS = {
    "b11_pages": pages_fetch,
}
