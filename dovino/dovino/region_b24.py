"""Importers for Paolo's batch 24 (Catania, Etna, Taormina, Cefalù and one
Sardinian venue; census numbers 730-760 and 1617). Sources are in
sources_b24.json (ids ``n<census>_<slug>``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``REGION_IMPORTERS`` under a ``b24_`` name. Sources that
need more than one HTTP request have a fetcher in ``REGION_FETCHERS``
(``fn(list_url) -> bytes``): requests go through ``region_extra._pget``
(robots.txt checked for each URL, 401/403/429 -> Blocked, >= 1.5 s between
requests or the site's Crawl-delay).

Paolo's per-venue notes (skip glasses, Coravin, sweet/fortified wines when he
says so, beer, spirits, items marked unavailable, repeated entries) are applied
in each importer; pipeline.keep_row removes the rest.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urljoin

import requests

from .model import WineRow
from .region_centro_sud import _blob, _page_text, _pages
from .region_extra import _is_glass, _mk, _pget, _price, _skip, _tidy, YEAR_RX
from .roma import ProducerSplitter
from .shops import _is_not_wine, _pdf_text, _soup, _split_urls
from .textutil import clean_space

PRICE_TAIL = re.compile(r"^(.*?\S)\s*(?:€\s*)?(\d{1,4}(?:[.,]\d{2})?)\s*(?:€|,-)?\s*$")
EURO_TAIL = re.compile(r"^(.*?\S)\s+€\s*(\d{1,4}(?:[.,]\d{2})?)\s*$")
EURO_TAIL_LOOSE = re.compile(r"^(.*?\S)\s*€\s*(\d{1,4}(?:[.,]\d{2})?)\s*$")
UNAVAILABLE = re.compile(r"non\s+disponibil|esaurit|sold\s*out|out of stock", re.I)


def _dedup(rows: list[WineRow]) -> list[WineRow]:
    """Drop repeated entries (same wine, producer, vintage, format, price)."""
    out, seen = [], set()
    for r in rows:
        k = (r.wine.lower(), (r.producer or "").lower(), r.vintage, r.format_ml, r.price_bottle)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def _no_year_keep(s: str) -> str:
    """Wine name without the vintage (a name that is only a year stays)."""
    t = _tidy(YEAR_RX.sub(" ", s))
    return t or s


def _html_lines(html: str | bytes) -> list[str]:
    s = _soup(html)
    for x in s(["script", "style", "svg", "noscript"]):
        x.decompose()
    return [t for t in (clean_space(x) for x in s.get_text("\n").split("\n")) if t]


def _pdf_lines(raw: bytes, layout: bool | str = True) -> list[str]:
    return [ln.rstrip() for ln in _pdf_text(raw, layout=layout).splitlines()]


def _polite_pages(urls: list[str]) -> bytes:
    s = requests.Session()
    return _blob([{"url": u, "html": _page_text(_pget(u, s))} for u in urls])


def _sec_ok(sec: str) -> bool:
    return not (_is_glass(sec) or _skip(sec) or re.search(r"dolc|passit|liquoros|fortific|meditaz|sweet|dessert", sec, re.I))


# ==========================================================================
# 730 Uzeta Bistrò: Salient/Nectar food-menu items
# ==========================================================================
def b24_uzeta(venue_id: str, raw: bytes) -> list[WineRow]:
    """h1 colour (Spumanti/Bianchi/Rossi...), h2 sub-section; item name
    'Label | 2024', price, description 'Producer - Town (CT)<br> grapes.'"""
    soup = _soup(raw)
    rows = []
    for item in soup.select(".nectar_food_menu_item"):
        ne, pe = item.select_one(".item_name"), item.select_one(".item_price")
        if not ne or not pe:
            continue
        h1, h2 = item.find_previous("h1"), item.find_previous("h2")
        sec = clean_space(f"{h1.get_text(' ') if h1 else ''} - {h2.get_text(' ') if h2 else ''}")
        name = clean_space(ne.get_text(" "))
        de = item.select_one(".item_description")
        dl = [clean_space(x) for x in de.get_text("\n").split("\n") if clean_space(x)] if de else []
        prod = re.split(r"\s+[-–]\s+", dl[0])[0] if dl else None
        grapes = dl[1].rstrip(".") if len(dl) > 1 else None
        wine, _, year = name.partition("|")
        rows.append(_mk(venue_id, sec, wine, prod, f"{name} | {pe.get_text()} | {' / '.join(dl)}",
                        _price(pe.get_text(strip=True)), year=year.strip() or "-", grapes=grapes))
    return rows


# ==========================================================================
# 731 Il Sale: six WordPress pages (rossi/bianchi regionali+nazionali, rosati, spumanti)
# ==========================================================================
def b24_ilsale_fetch(list_url: str) -> bytes:
    return _polite_pages(_split_urls(list_url))


# ==========================================================================
# 745 Etna Quota Mille: leggimenu, wine sub-categories crawled from the menu tree
# ==========================================================================
LEGGI_SKIP = re.compile(r"spirit|distillat|formati speciali|calic|birr|cocktail", re.I)


def b24_leggimenu_tree_fetch(list_url: str) -> bytes:
    """list_url = the 'Carta dei vini' category. Follow its sub-categories
    (side-menu links cat-pl-1 / cat-pl-2 after it), skipping spirits and
    special formats (Paolo's note)."""
    s = requests.Session()
    html = _page_text(_pget(list_url, s))
    soup = _soup(html)
    cat_id = list_url.rstrip("/").rsplit("/", 1)[-1]
    links = soup.select("a.cat-link")
    start = next((i for i, a in enumerate(links) if a["href"].rstrip("/").endswith("/" + cat_id)), None)
    pages = []
    if start is None:
        return _blob([{"url": list_url, "cat": "", "html": html}])
    path: dict[int, str] = {}
    for a in links[start + 1:]:
        cls = " ".join(a.get("class", []))
        if "main-lev" in cls:
            break
        lev = int((re.search(r"cat-pl-(\d)", cls) or [0, 1])[1])
        label = clean_space(a.get_text(" "))
        path[lev] = label
        for k in list(path):
            if k > lev:
                del path[k]
        full = " - ".join(path[k] for k in sorted(path))
        if LEGGI_SKIP.search(full):
            continue
        href = urljoin(list_url, a["href"])
        pages.append({"url": href, "cat": full, "html": _page_text(_pget(href, s))})
    return _blob(pages)


def b24_leggimenu_caps(venue_id: str, raw: bytes) -> list[WineRow]:
    """Generic leggimenu rows, then 'PRODUCER, Wine' names split."""
    from .region_centro_sud import leggimenu
    rows = leggimenu(venue_id, raw)
    out = []
    for r in rows:
        if not r.producer:
            m = re.match(r"^([^,a-z]{2,}?),\s*(.+)$", r.wine)
            if m:
                r.producer, r.wine = _tidy(m.group(1)).title(), _tidy(m.group(2))
                r.flags = [f for f in r.flags if f != "producer_missing"]
        if LEGGI_SKIP.search(r.section or ""):
            continue
        out.append(r)
    return _dedup(out)



def b24_ilsale(venue_id: str, raw: bytes) -> list[WineRow]:
    """eltdf pricing items (title / price / producer) inside accordions named
    after the grape or the denomination. Section from the page URL."""
    rows = []
    for pg in _pages(raw):
        slug = pg.get("url", "").rstrip("/").rsplit("/", 1)[-1]
        sec = {"rossi": "Rossi", "bianchi": "Bianchi", "rosati": "Rosati", "spumanti": "Bollicine"}.get(
            next((k for k in ("rossi", "bianchi", "rosati", "spumanti") if k in slug), ""), slug)
        soup = _soup(pg["html"])
        items = soup.select(".eltdf-pricing-item")
        in_acc = any(it.find_parent(class_="elementor-accordion-item") for it in items)
        for it in items:
            t, p, d = (it.select_one(c) for c in (".eltdf-pricing-title", ".eltdf-pricing-price", ".eltdf-pricing-desc"))
            if not t or not p:
                continue
            title, prod = clean_space(t.get_text(" ")), clean_space(d.get_text(" ")) if d else None
            box = it.find_parent(class_="elementor-accordion-item")
            if in_acc and box is None:
                continue                                   # same list repeated outside the accordions
            acc = box.select_one(".elementor-accordion-title") if box else None
            group = clean_space(acc.get_text(" ")) if acc else ""
            mg = re.match(r"^(.*?)\s*\(([^)]+)\)$", prod or "")
            if mg:
                prod = mg.group(1)
            h = it.find_previous(["h2", "h3", "h4"])
            sub = clean_space(h.get_text(" ")) if h else ""
            if _is_glass(group, sub, title):
                continue
            wine, grapes = title, None
            if re.search(r"(?i)\betna\b|\bdoc|\bcru\b|cerasuolo|franciacorta|champagne|barolo|chianti", group):
                if group.lower().split()[0] not in title.lower():
                    g = re.sub(r"(?i)\s*cru$", "", group)
                    wine = f"{g.title() if g.isupper() else g} {title}"
            elif group and "nazional" not in slug and not re.search(r"(?i)blend|altri|vari|bollicin", group):
                grapes = group
            if prod and len(prod) > 40:                         # a note, not a producer
                prod = None
            sec1 = "Bollicine" if re.search(r"(?i)bollicin", group) else sec
            s2 = sec1 if sec1 != "Bollicine" else ("Champagne" if "champagne" in sub.lower() else
                                                 "Bollicine rosé" if re.search(r"(?i)rosat|rosé", sub + group) else "Bollicine")
            rows.append(_mk(venue_id, f"{s2} {group}".strip(), wine, prod, f"{group} | {title} | {p.get_text()} | {prod}",
                            _price(p.get_text(strip=True)), grapes=grapes,
                            region=group.title() if "nazional" in slug else None))
    return _dedup(rows)


# ==========================================================================
# 735 / 739 Curtigghiu: Elementor price lists, 'NON DISPONIBILE' items skipped
# ==========================================================================
def b24_curtigghiu(venue_id: str, raw: bytes) -> list[WineRow]:
    """Title 'WINE NAME (GRAPE)', price '€30', description 'Producer (CT)'
    possibly followed by 'NON DISPONIBILE' (Paolo: exclude)."""
    soup = _soup(raw)
    rows = []
    for item in soup.select(".elementor-price-list-item"):
        te, pe = item.select_one(".elementor-price-list-title"), item.select_one(".elementor-price-list-price")
        if not te or not pe:
            continue
        de = item.select_one(".elementor-price-list-description")
        title, desc = clean_space(te.get_text(" ")), clean_space(de.get_text(" ")) if de else ""
        if UNAVAILABLE.search(title + " " + desc):
            continue
        h = item.find_previous(["h1", "h2", "h3", "h4"])
        sec = clean_space(h.get_text(" ")) if h else ""
        if not _sec_ok(sec) or _is_not_wine(title):
            continue
        grapes = None
        m = re.search(r"\(\s*([^)]+?)\s*\)\s*$", title)
        if m:
            grapes, title = m.group(1).title(), title[:m.start()]
        prod = _tidy(re.sub(r"\(\s*[A-Z]{2}\s*\)", "", desc)) or None
        if prod and prod.isupper():
            prod = prod.title()
        wine = _tidy(title)
        wine = wine.title() if wine.isupper() else wine
        rows.append(_mk(venue_id, sec, wine, prod, f"{title} | {pe.get_text()} | {desc}",
                        _price(pe.get_text(strip=True)), grapes=grapes))
    return _dedup(rows)


# ==========================================================================
# 734 Ciauru i Mari: Duda restaurant menu, 'Producer Wine' names
# ==========================================================================
CIAURU_FIX = {"Fleury Fleur": "Fleury", "Domini Mediterranei Magnus Siculus": "Domini Mediterranei",
              "Ciauru i Mari Ciauru": "Ciauru i Mari"}


def b24_duda_menu(venue_id: str, raw: bytes) -> list[WineRow]:
    """.menuCategory (title BOLLICINE / CHAMPAGNE / VINI BIANCHI ...) with
    .menuItemBox name 'Producer Wine', desc 'grapes | town (PR)', price '40€'.
    Producer split learnt from repeated prefixes (ProducerSplitter)."""
    soup = _soup(raw)
    items = []
    for cat in soup.select(".menuCategory"):
        te = cat.select_one(".menuCategroyTitle, .menuCategoryTitle")
        sec = clean_space(te.get_text(" ")) if te else ""
        if not sec or not _sec_ok(sec) or re.search(r"(?i)bevande|alcolic|caff", sec):
            continue
        for box in cat.select(".menuItemBox"):
            ne, pe = box.select_one(".menuItemName"), box.select_one(".menuItemPrice")
            if not ne or not pe:
                continue
            de = box.select_one(".menuItemDesc")
            items.append((sec, clean_space(ne.get_text(" ")), clean_space(de.get_text(" ")) if de else "",
                          clean_space(pe.get_text(" "))))
    sp = ProducerSplitter([n for _, n, _, _ in items])
    rows = []
    for sec, name, desc, price in items:
        if _is_glass(name) or _is_not_wine(name):
            continue
        wine, prod, guessed = sp.split(name)
        for full, short in CIAURU_FIX.items():            # prefixes the splitter cuts too long
            if prod == full:
                prod, wine = short, f"{full[len(short):].strip()} {wine}"
        grapes, _, place = desc.partition("|")
        rows.append(_mk(venue_id, sec, wine, prod, f"{name} | {desc} | {price}", _price(price),
                        grapes=_tidy(grapes) or None, region=_tidy(place) or None, guessed=guessed))
    return _dedup(rows)


# ==========================================================================
# 737 Cortile Siciliano: U-Menu (WooCommerce loop + Elementor price list)
# ==========================================================================
UMENU_SECTIONS = [("spumant", "Spumanti"), ("francia", "Spumanti"), ("bianchi", "Bianchi"), ("rosati", "Rosati"),
                  ("rossi", "Rossi")]


def b24_umenu(venue_id: str, raw: bytes) -> list[WineRow]:
    """Loop items classed product_cat-vini; title 'PRODUCER (Town • PR)',
    price, description 'Wine (grapes) Denomination'. Coravin and liquorosi
    (fortified) skipped as Paolo asks; the same product listed in 'Vini in
    sconto' too is kept once."""
    soup = _soup(raw)
    rows, seen = [], set()
    for li in soup.select(".e-loop-item"):
        cls = li.get("class", [])
        cats = {c[len("product_cat-"):] for c in cls if c.startswith("product_cat-")}
        if "vini" not in cats or any("coravin" in c or "liquoros" in c for c in cats):
            continue
        pid = next((c for c in cls if re.match(r"post-\d+$", c)), None)
        if pid in seen:
            continue
        seen.add(pid)
        sec = next((name for key, name in UMENU_SECTIONS if any(key in c for c in cats)), "")
        te, pe = li.select_one(".elementor-price-list-title"), li.select_one(".elementor-price-list-price")
        de = li.select_one(".elementor-price-list-description")
        if not te or not pe:
            continue
        title, desc = clean_space(te.get_text(" ")), clean_space(de.get_text(" ")) if de else ""
        prod = _tidy(re.sub(r"\(.*?\)", "", title))
        prod = prod.title() if prod.isupper() else prod
        m = re.match(r"^(.*?)\s*\(([^)]*)\)\s*(.*)$", desc)
        wine, grapes = (f"{m.group(1)} {m.group(3)}", m.group(2)) if m else (desc, None)
        if _is_not_wine(wine):
            continue
        rows.append(_mk(venue_id, sec, wine, prod, f"{title} | {pe.get_text(' ')} | {desc}",
                        _price(pe.get_text("", strip=True)), grapes=grapes))
    return _dedup(rows)


# ==========================================================================
# Text PDFs: one wine per line with the price at the end
# ==========================================================================
def _price_lines(lines: list[str], head_rx: re.Pattern, tail: re.Pattern = PRICE_TAIL):
    """Yield (section, text, price_text) for 'text ... price' lines; headings
    are the lines matching head_rx (section kept until the next one)."""
    sec = ""
    for ln in lines:
        s = clean_space(ln)
        if not s:
            continue
        if head_rx.search(s):
            sec = s
            continue
        m = tail.match(s)
        if m and len(m.group(1)) > 3:
            yield sec, m.group(1), m.group(2)


MATERIA_HEAD = re.compile(r"^(?:[A-ZÀ-Ü&’'|/ ,–-]{6,}|Vini al Calice|IN BOLLE|IN APERITIVO)$")
MATERIA_REGION = re.compile(r"(?i)sicilia|toscana|piemonte|lombardia|emilia|campania|umbria|friuli venezia giulia|"
                            r"trentino alto adige|alto adige|jura|loira|borgogna|beaujolais|francia|germania|spagna|"
                            r"austria|croazia(?:, dalmazia)?|slovenia(?:, \w+)?|nuova zelanda|c[oô]te du rhone|"
                            r"pantelleria|salina")
MATERIA_SKIP = re.compile(r"calice|aperitiv|birr|kombucha|analcol|perpetuum|zuccheri|distillat|amari", re.I)


def b24_materia_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'Name 2024 – grapes | Producer - Region   38'; Champagne lines
    'Producer – Wine   115' with the grapes on the next line."""
    rows = []
    for sec, text, price in _price_lines(_pdf_lines(raw), MATERIA_HEAD):
        if MATERIA_SKIP.search(sec) or not sec:
            continue
        text = re.sub(r"\s{2,}", " ", text)
        if "champagne" in sec.lower() and "|" not in text:
            sp = re.split(r"\s+[–-]\s+", text, maxsplit=1)
            prod, wine = (sp[0], sp[1]) if len(sp) == 2 else (None, text)
        else:
            if "|" in text:
                left, _, right = text.rpartition("|")
            else:
                left, right = text, ""
            parts = [p for p in re.split(r"\s+[–-]\s+|\s*[–-]\s+|\s+[–-]\s*(?=[A-Z])|\s*\|\s*", left) if p.strip()]
            rparts = [p for p in re.split(r"\s*[–-]\s*(?=[A-ZÀ-Ü])|\s+[–-]\s+", right) if p.strip()]
            rparts = [p for p in rparts if not MATERIA_REGION.fullmatch(p.strip())] or rparts[:1]
            if not right and len(parts) >= 3:              # 'Wine 20 mesi – Catarratto – Elios - Sicilia'
                parts = [p for p in parts if not MATERIA_REGION.fullmatch(p.strip())]
                prod, parts = parts[-1], parts[:-1]
            elif len(rparts) > 1:                          # '| Nerello Mascalese – Frank Cornelissen'
                prod = rparts[-1]
                parts += rparts[:-1]
            else:
                prod = rparts[0] if rparts else None
            wine, grapes = parts[0], ", ".join(x.strip() for x in parts[1:]) or None
            y = YEAR_RX.search(wine)
            rows.append(_mk(venue_id, sec, YEAR_RX.sub(" ", wine), prod, text, _price(price),
                            year=y.group(0) if y else "-", grapes=grapes))
            continue
        rows.append(_mk(venue_id, sec, wine, prod, text, _price(price)))
    return _dedup(rows)


# ==========================================================================
# 744 Vico Astemio: 'Producer – Wine 2021   € 45' under 'Rossi – ETNA'
# ==========================================================================
VICO_HEAD = re.compile(r"^(?:Bollicine|Bianchi|Rosati|Rossi|Dolci|Passiti)\s*[–-]", re.I)


def b24_vico_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for sec, text, price in _price_lines(_pdf_lines(raw), VICO_HEAD, EURO_TAIL_LOOSE):
        if not sec or not _sec_ok(sec):
            continue
        sp = re.split(r"\s*[–]\s*|\s+-\s+", text, maxsplit=1)
        prod, wine = (sp[0], sp[1]) if len(sp) == 2 else (None, text)
        y = YEAR_RX.search(wine)
        rows.append(_mk(venue_id, re.sub(r"\s+", " ", sec), _no_year_keep(wine), prod, text, _price(price),
                        year=y.group(0) if y else "-"))
    return _dedup(rows)


# ==========================================================================
# 743 Sabir Gourmanderie: PRODUCER / place / '# Wine – Denomination 2022' / grapes / '€ 55'
# ==========================================================================
def b24_sabir_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    sec, prod, cur = "", None, None
    stop = False
    for ln in _pdf_lines(raw):
        s = clean_space(ln)
        if not s or stop:
            continue
        if re.search(r"(?i)^birr|beer", s):
            stop = True                                    # craft beers close the list (Paolo: exclude)
            continue
        if " / " in s and re.search(r"(?i)vini|spumanti|metodo", s):
            sec = s if re.search(r"(?i)vini|spumanti", s) else (sec.split(" — ")[0] + " — " + s)
            continue
        if s.startswith("#"):
            cur = {"name": s.lstrip("# ").strip(), "grapes": None}
            continue
        m = re.fullmatch(r"€\s*(\d{1,5}(?:[.,]\d{2})?)", s)
        if m and cur:
            name = cur["name"]
            y = YEAR_RX.search(name)
            wine = re.sub(r"\s*[–-]\s*$", "", _no_year_keep(name))
            rows.append(_mk(venue_id, sec, wine, prod, f"{prod} | {name} | {cur['grapes']} | {s}", _price(m.group(1)),
                            year=y.group(0) if y else "-", grapes=cur["grapes"]))
            cur = None
            continue
        if cur and cur["grapes"] is None:
            cur["grapes"] = s
            continue
        if re.fullmatch(r"[A-ZÀ-Ü0-9’'&.\- ]{3,}", s) and not re.fullmatch(r"\d+", s):
            prod = s.title()
            continue
    return _dedup(rows)


# ==========================================================================
# 754 Al Porticciolo: table PDF 'code  Producer  Wine  Grapes  € 30,00'
# ==========================================================================
PORT_TYPE = re.compile(r"^(VINI (?:BIANCHI|ROSSI|ROSATI|FRIZZANTI|DOLCI)|SPUMANTI[A-Z ]*|CHAMPAGNE|MEZZE BOTTIGLIE|"
                       r"BIRRE?[A-Z ]*)$")
PORT_ROW = re.compile(r"^\s*(\d{3})\s+(\S.*?)\s{2,}(\S.*?)\s{2,}(\S.*?)(?:\s+€\s*(\d[\d.]*,\d{2}))?\s*$")


def b24_porticciolo_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Half bottles (MEZZE BOTTIGLIE) and beer skipped (Paolo); a price on
    the continuation line (long grape lists) is picked up; repeated wines once."""
    rows, typ, cur = [], "", None

    def flush():
        if cur and cur["price"]:
            rows.append(_mk(venue_id, cur["sec"], cur["wine"], cur["prod"], cur["raw"], _price(cur["price"]),
                            grapes=cur["grapes"]))

    for ln in _pdf_lines(raw):
        s = clean_space(ln)
        if PORT_TYPE.match(s):
            typ = s
            continue
        m = PORT_ROW.match(ln)
        if m:
            flush()
            cur = None
            if typ.startswith(("MEZZE", "BIRR")) or not typ:
                continue
            cur = {"sec": typ, "prod": m.group(2), "wine": m.group(3), "grapes": m.group(4), "price": m.group(5),
                   "raw": s}
            continue
        if cur and not cur["price"]:
            mm = re.match(r"^(.*?)\s*€\s*(\d[\d.]*,\d{2})\s*$", s)
            if mm:
                cur["grapes"] = clean_space(f"{cur['grapes']} {mm.group(1)}")
                cur["price"] = mm.group(2)
                cur["raw"] += " " + s
            elif s:
                cur["grapes"] = clean_space(f"{cur['grapes']} {s}")
    flush()
    return _dedup([r for r in rows if not _is_not_wine(r.wine)])


# ==========================================================================
# 755 Porta Terra: 'Producer – Wine 2024' / 'Vol 12,5% ... grapes. Place' / '45,00€'
# ==========================================================================
PORTA_HEAD = re.compile(r"^(?:BOLLICINE|BIANCHI|ROSSI|ROSATI|DOLCI|PASSITI|ORANGE|MACERATI)[A-Z ]*$")


def b24_portaterra_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, sec, name_buf, in_desc, desc = [], "", [], False, []
    for ln in _pdf_lines(raw):
        s = clean_space(ln)
        if not s:
            continue
        if PORTA_HEAD.match(s):
            sec, name_buf, in_desc, desc = s, [], False, []
            continue
        m = re.fullmatch(r"(\d{1,4}(?:[.,]\d{2})?)\s*€", s)
        if m:
            name = clean_space(" ".join(name_buf))
            if name and sec and _sec_ok(sec):
                sp = re.split(r"\s+[–-]\s+", name, maxsplit=1)
                prod, wine = (sp[0], sp[1]) if len(sp) == 2 else (None, name)
                y = YEAR_RX.search(wine)
                wine = re.sub(r"(?i)\s+s\.?\s?a\.?$", "", _no_year_keep(wine))
                rows.append(_mk(venue_id, sec, wine, prod, f"{name} | {' '.join(desc)[:200]} | {s}", _price(m.group(1)),
                                year=y.group(0) if y else "-"))
            name_buf, in_desc, desc = [], False, []
            continue
        if re.match(r"(?i)^vol\b", s):
            in_desc = True
        if in_desc:
            desc.append(s)
        else:
            name_buf.append(s)
    return _dedup(rows)


# ==========================================================================
# 1617 Da Thomas: 'Wine <tabs> Producer <spaces> €450', then denomination/place and grapes lines
# ==========================================================================
THOMAS_HEAD = re.compile(r"^[A-ZÀ-Ü' &/]{4,}$")


def b24_thomas_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Sweet wines and the by-the-glass selection at the end skipped; large
    format rows carry '1,5L'."""
    rows, sec, last = [], "", None
    for ln in _pdf_lines(raw):
        s = ln.strip()
        if not s:
            continue
        if THOMAS_HEAD.match(clean_space(s)):
            sec = clean_space(s)
            last = None
            continue
        m = re.match(r"^(.*?\S)\s*(?:(\d+(?:,\d+)?\s*(?:cl|L|lt))\s*)?€\s*(\d{1,5}(?:[.,]\d{2})?)\s*$", s)
        if m:
            last = None
            if not sec or not _sec_ok(sec) or re.search(r"(?i)dose|servizio|calice|glass", sec):
                continue
            parts = [p.strip() for p in re.split(r"\t+|\s{3,}", m.group(1)) if p.strip()]
            wine, prod = (" ".join(parts[:-1]), parts[-1]) if len(parts) > 1 else (parts[0], None)
            size = m.group(2) or ""
            fmt = 1500 if re.search(r"1,5\s*l", size, re.I) else 375 if "375" in size else 500 if "500" in size else None
            y = YEAR_RX.search(wine)
            wine = re.sub(r"(?i)^magnum\s+", "", _no_year_keep(wine)) if fmt == 1500 else _no_year_keep(wine)
            r = _mk(venue_id, sec, wine, prod, clean_space(s), _price(m.group(3)), year=y.group(0) if y else "-",
                    fmt=fmt)
            rows.append(r)
            last = [r, 0]
            continue
        if last is not None:                               # denomination/place, then grapes
            last[1] += 1
            r = last[0]
            if last[1] == 1:
                den = re.split(r"\t+|\s{3,}", s)[0].strip()
                r.region = re.split(r"\t+|\s{3,}", s)[-1].strip() if re.search(r"\t|\s{3,}", s) else None
                if den and " ".join(den.lower().split()[:2]) not in r.wine.lower():
                    r.wine = f"{r.wine} {den}"
                r.raw = clean_space(f"{r.raw} | {s}")
            elif last[1] == 2:
                r.grapes = clean_space(s)
                last = None
    return _dedup(rows)


# ==========================================================================
# 751 Osteria RossoDiVino: '2022 Wine DOC (grapes) Producer € 60'
# ==========================================================================
RDV_HEAD = re.compile(r"^[A-ZÀ-Ü][A-ZÀ-Ü' &/’-]{4,}$")
RDV_DENOM = re.compile(r"\b(?:DOCG|DOC|IGT|IGP|DOP|AOC|AOP|Riserva|Superiore|Classico|Brut|Nature|Extra Brut|Pas Dos[eéè])\b",
                       re.I)


def _rdv_split(text: str) -> tuple[str, str | None, str | None]:
    """-> (wine, producer, grapes). Producer = what follows the grapes in
    brackets, else what follows the last denomination word."""
    m = re.match(r"^(.*)\(([^()]*)\)\s*[-–,]?\s*(.*)$", text)
    if m and m.group(3).strip():
        return _tidy(m.group(1)), _tidy(m.group(3)), _tidy(m.group(2))
    if m:
        return _tidy(m.group(1)), None, _tidy(m.group(2))
    last = None
    for last in RDV_DENOM.finditer(text):
        pass
    if last and text[last.end():].strip() and len(text[last.end():].split()) <= 5:
        return _tidy(text[:last.end()]), _tidy(text[last.end():]), None
    return text, None, None


def b24_rossodivino_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [clean_space(x) for x in _pdf_lines(raw)]
    lines = [x for x in lines if x]
    # join a wrapped line with the next one when only the next has the price
    joined, i = [], 0
    while i < len(lines):
        ln = lines[i]
        if (re.match(r"^(?:\d{4,5}|NV|S\.?A\.?)\s", ln) and "€" not in ln and i + 1 < len(lines)
                and "€" in lines[i + 1] and not re.match(r"^(?:\d{4}|NV)\s", lines[i + 1])):
            ln = f"{ln} {lines[i + 1]}"
            i += 1
        joined.append(ln)
        i += 1
    sec, champ, items = "", True, []
    for ln in joined:
        if RDV_HEAD.match(ln):
            if not re.search(r"(?i)^(?:ITALIAN|SICILIAN|FRANCE|AUSTRIAN|SPARKLING SICILIAN)", ln) or not sec:
                sec = ln
            if re.search(r"(?i)white|red|bianch|rossi", ln):
                champ = False
            continue
        m = re.match(r"^(?:(\d{4,5}|NV|S\.?A\.?)\s+)?(.*?\S)\s*€\s*(\d{1,5}(?:[.,]\d{2})?)\s*$", ln)
        if not m or not sec or _is_glass(sec, ln) or _skip(m.group(2)):
            continue
        year = m.group(1) if m.group(1) and re.fullmatch(r"(?:19|20)\d{2}", m.group(1)) else "-"
        items.append((sec, champ, year, m.group(2), m.group(3), ln))
    sp = ProducerSplitter([t for _, c, _, t, _, _ in items if c])
    rows = []
    for sec, champ, year, text, price, ln in items:
        if champ and "(" not in text:
            wine, prod, guessed = sp.split(re.sub(r"[,]", " ", text))
            grapes = None
        else:
            (wine, prod, grapes), guessed = _rdv_split(text), False
        if not _sec_ok(sec):
            continue
        rows.append(_mk(venue_id, sec, wine.strip(" “”\""), prod, ln, _price(price), year=year, grapes=grapes,
                        guessed=guessed))
    return _dedup(rows)


# ==========================================================================
# 758 Al Capone: 'Zone - Producer Wine 2024   45' / grapes line
# ==========================================================================
CAPONE_HEAD = re.compile(r"^[A-ZÀ-Ü][A-ZÀ-Ü' &/’-]{4,}$")


def b24_capone_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    items, sec = [], ""
    for ln in _pdf_lines(raw):
        s = clean_space(ln)
        if not s:
            continue
        if re.search(r"(?i)al calice|by the glass", s):
            break                                          # glasses (and sweet wines) close the list
        if CAPONE_HEAD.match(s):
            sec = s if "CARTA DEI VINI" not in s else sec
            continue
        m = re.match(r"^(.+?)\s+[-–]\s*(\S.*?)\s+(\d{2,4})$", ln.strip())
        if not m or not sec or not _sec_ok(sec):
            continue
        zone, rest, price = m.group(1).strip(), m.group(2), m.group(3)
        if YEAR_RX.fullmatch(price):
            continue
        y = YEAR_RX.search(rest)
        items.append((sec, zone, _tidy(YEAR_RX.sub(" ", rest)) if y else rest, price, s, y.group(0) if y else "-"))
    def _split(rest: str):
        cols = re.split(r"\s{2,}", rest.strip())
        if len(cols) >= 2:
            return " ".join(cols[1:]), cols[0], False
        return None
    sp = ProducerSplitter([clean_space(r) for _, _, r, _, _, _ in items])
    rows = []
    for sec, zone, rest, price, s, year in items:
        rest = rest.replace(" + ", " & ")
        got = _split(rest)
        wine, prod, guessed = got if got else sp.split(clean_space(rest))
        rows.append(_mk(venue_id, sec, wine, prod, s, _price(price), year=year, region=zone, guessed=guessed))
    return _dedup(rows)


# ==========================================================================
# 742 San Giorgio e il Drago: producer headers, 'Wine DOC 2021   € 35' / '(grapes - vol.)'
# ==========================================================================
SGD_HEAD = re.compile(r"^(Bollicine di Sicilia|Cantine dell.Etna|Cantine di Sicilia|Cantine d.Italia|"
                      r"Vini Liquorosi e Passiti)$")
SGD_EN = re.compile(r"^(?:(?:Sicilian|Etna|Italian) (?:Sparkling Wines|Wineries)|Liqueur and Passito|Wines|"
                    r"MAGNUM.*|Magnum/Jeroboam|Bicchiere/Glass)$")


def b24_sangiorgio_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Index pages skipped (until the first section heading); large formats
    (GRANDI FORMATI, the same wines in magnum/jeroboam) skipped as Paolo asks;
    the list stops at the digestives/spirits pages."""
    sec, prod, grand, items, last = "", None, False, [], None
    for ln in _pdf_lines(raw):
        s = clean_space(ln)
        if not s or re.fullmatch(r"\d{1,3}", s) or SGD_EN.match(s):
            continue
        if re.match(r"(?i)^amari\b|^carta dell", s) and sec:
            break
        if SGD_HEAD.match(s):
            sec, prod, grand, last = s, None, False, None
            continue
        if not sec:
            continue
        if s.startswith("(") and last is not None:
            last["grapes"] = re.split(r"\s+[-–]\s*vol|\s*[-–]\s*\d", s.strip("() "), maxsplit=1)[0].strip(" -–")
            last = None
            continue
        if s == "GRANDI FORMATI":
            grand = True
            continue
        m = re.match(r"^(.*?\S)\s*€\s*(\d{1,5}(?:[.,]\d{2})?)(/\d+)?\s*$", s)
        if m:
            last = None
            if grand or m.group(3):
                continue
            last = {"sec": sec, "prod": prod, "text": m.group(1), "price": m.group(2), "grapes": None, "raw": s}
            items.append(last)
            continue
        if re.search(r"\([A-Z ]{2,4}\)$|^\(", s):            # 'Randazzo (CT)'
            continue
        prod, grand, last = (s.title() if s.isupper() else s), False, None
    sp = ProducerSplitter([it["text"] for it in items if not it["prod"]])
    rows = []
    for it in items:
        text, prod, guessed = it["text"], it["prod"], False
        if not prod:
            text, prod, guessed = sp.split(text)
        elif text.lower().startswith(prod.lower() + " "):
            text = text[len(prod):]
        y = YEAR_RX.search(text)
        wine = _no_year_keep(re.sub(r"\b((?:19|20)\d{2})/(?:19|20)?\d{2}\b", r"\1", text))
        wine = re.sub(r"\s*\(cl\.?\s*\d+\)", "", wine)
        rows.append(_mk(venue_id, it["sec"], wine, prod, it["raw"], _price(it["price"]),
                        year=y.group(0) if y else "-", grapes=it["grapes"], guessed=guessed,
                        fmt=1500 if re.search(r"cl\.?\s*150\b", it["raw"]) else None))
    return _dedup(rows)


# ==========================================================================
# 750 Bàtu: producer line / '2019 Wine   € 180,00' / indented grapes
# ==========================================================================
BATU_TYPE = re.compile(r"(VINI (?:ROSSI|BIANCHI|ROSATI|DA DESSERT|AL CALICE)|SPUMANTI(?: ROSATI)?|CHAMPAGNE|ACQUE|TASTINGS)")


def b24_batu_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """The list stops at 'VINI AL CALICE' (glasses, then water and beer)."""
    rows, typ, prod, last = [], "", None, None
    for ln in _pdf_lines(raw):
        s = clean_space(ln)
        if not s:
            continue
        core = re.sub(r"^\d+\s+|\s+\d+$", "", s)
        if re.fullmatch(r"[A-ZÀ-Ü][A-ZÀ-Ü' &/’()-]{3,}", core):
            m = BATU_TYPE.search(core)
            if m:
                if m.group(1).startswith(("VINI AL CALICE", "ACQUE")):
                    break
                typ = m.group(1)
            last = None
            continue
        if re.fullmatch(r"\d{1,3}", s):
            continue
        m = re.match(r"^(\d{4}|NV|S\.?A\.?)\s+(.*?\S)\s+€\s*(\d[\d.]*,\d{2})\s*$", s)
        if m:
            last = None
            if not typ or typ == "TASTINGS" or not prod:
                continue
            wine = re.sub(r"\s*-\s*(\d+[.,]?\d*\s*lt?)\s*$", r" \1", re.sub(r"\s*-\s*\d+\s*ml$", "", m.group(2)))
            last = _mk(venue_id, typ.title(), re.sub(r"\s+\d+[.,]?\d*\s*lt?$", "", wine), prod, s,
                       _price(m.group(3)), year=m.group(1) if m.group(1)[0].isdigit() else "-",
                       fmt=1500 if re.search(r"1[,.]5\s*lt?\b", wine) else 3000 if re.search(r"\b3\s*lt?\b", wine)
                       else None)
            rows.append(last)
            continue
        if last is not None and ln.startswith((" ", "\t")) and not last.grapes:
            last.grapes = s
            continue
        if not ln.startswith(("  ", "\t")) and "€" not in s and len(s) < 60:
            prod, last = s, None
    return _dedup(rows)


# ==========================================================================
# 748 Glass Enoteca: several Shopify collections in one blob
# ==========================================================================
def b24_shopify_multi_fetch(list_url: str) -> bytes:
    """shops.shopify_fetch for each ' | ' collection, products merged once
    (sold-out variants are dropped by the importer)."""
    import time
    from .shops import PAUSE, shopify_fetch
    out, seen, src = [], set(), None
    for i, u in enumerate(_split_urls(list_url)):
        if i:
            time.sleep(PAUSE)
        d = json.loads(shopify_fetch(u))
        src = src or d.get("source")
        for p in d.get("products", []):
            if p.get("handle") in seen:
                continue
            seen.add(p.get("handle"))
            out.append(p)
    return json.dumps({"source": src, "products": out}, ensure_ascii=False).encode()


def b24_glass_shopify(venue_id: str, raw: bytes) -> list[WineRow]:
    """Title 'Wine Denomination 2023 Cl.75 - Producer'; vendor = producer;
    sold-out products skipped (Paolo); spirits/food never in these collections
    but filtered anyway. The product type is sometimes wrong (an Etna bianco
    typed VINO ROSSO), so the colour words in the name win."""
    d = json.loads(raw)
    rows = []
    for p in d.get("products", []):
        vs = [v for v in p.get("variants", []) if v.get("available")]
        if not vs:
            continue
        title, vendor, typ = clean_space(p.get("title")), clean_space(p.get("vendor")), clean_space(p.get("type"))
        if _is_not_wine(title, typ) or re.search(r"(?i)distillat|liquor|birr|gastronom", typ):
            continue
        wine = title
        mm = re.match(r"^(.*?)\s*[-–]\s*([^-–]+)$", title)
        if mm and not YEAR_RX.fullmatch(mm.group(2).strip()):
            wine = mm.group(1)
        prod = vendor.title() if vendor.isupper() else vendor
        fmt = 1500 if re.search(r"(?i)magnum|cl\.?\s*150|1[.,]5\s*l", title) else \
            375 if re.search(r"(?i)cl\.?\s*37[.,]?5", title) else 500 if re.search(r"(?i)cl\.?\s*50\b", title) else None
        y = YEAR_RX.search(wine)
        wine = re.sub(r"(?i)\s*\bcl\.?\s*\d+[.,]?\d*|\s*\bmagnum\b", "", _no_year_keep(wine))
        sec = typ
        wine = re.sub(r"(?i)\s*\b1[.,]5\s*l(?:t)?\b", "", wine)
        low = wine.lower()
        if re.search(r"brut|cr[eé]mant|spumante|metodo classico|pas dos|extra dry|champagne|franciacorta|trento doc|"
                     r"prosecco", low):
            sec = "Spumante" if "champagne" not in low else "Champagne"
        elif re.search(r"\bbianco\b|\bblanc\b", low) and "blanc de" not in low:
            sec = "Vino bianco"
        elif re.search(r"\brosato\b|\bros[ée]\b", low):
            sec = "Vino rosato"
        elif re.search(r"\brosso\b|\brouge\b", low):
            sec = "Vino rosso"
        rows.append(_mk(venue_id, sec, wine, prod, f"{title} | {vendor} | {typ} | {vs[0].get('price')}",
                        _price(str(vs[0].get("price"))), year=y.group(0) if y else "-", fmt=fmt))
    return _dedup(rows)


# ==========================================================================
# 752 Ethica Chef's Table: tables (wine / Calice / Bottiglia) under h3 headings
# ==========================================================================
def b24_ethica(venue_id: str, raw: bytes) -> list[WineRow]:
    """Only the 'Bottiglia' price is used (Paolo: not the glass price).
    h3 'Sicilia' / 'Italia' are sub-sections of the last colour heading."""
    soup = _soup(raw)
    rows, colour = [], ""
    for h in soup.select("h3"):
        t = clean_space(h.get_text(" "))
        if re.search(r"(?i)spumant|champagne|bianchi|rosati|rossi|dessert|fortificat", t):
            colour = t
        sec = t if t == colour else f"{colour} - {t}"
        table = h.find_next("table")
        if table is None or (table.find_previous("h3") is not h):
            continue
        for tr in table.select("tbody tr"):
            n5, n6 = tr.select_one(".h5"), tr.select_one(".h6")
            bot = tr.select_one('td[data-label="Bottiglia"] .price')
            if not n5 or not bot:
                continue
            name = clean_space(n5.get_text(" "))
            parts = [p.strip() for p in (n6.get_text(" ") if n6 else "").split("|") if p.strip()]
            prod = parts[0] if parts else None
            y = YEAR_RX.search(name)
            wine = _no_year_keep(name)
            wine = wine.title() if wine.isupper() else wine
            rows.append(_mk(venue_id, sec, wine, prod, f"{name} | {' | '.join(parts)} | {bot.get_text()}",
                            _price(bot.get_text(strip=True)), year=y.group(0) if y else "-",
                            region=parts[1] if len(parts) > 1 else None))
    return _dedup([r for r in rows if _sec_ok(r.section) or "dessert" in r.section.lower()])


# ==========================================================================
# 757 Saccharum: Nectar menu items under h4 colour/zone and h3 producer headings
# ==========================================================================
SACCH_COLOUR = re.compile(r"(?i)^(bolle|mossi|bianchi|rossi|rosati|dolci|liquori|infusi|amari|grappe|distillati)\b")


def b24_saccharum(venue_id: str, raw: bytes) -> list[WineRow]:
    """Item name = wine, description 'Denomination, 2022<br>grapes'.
    Paolo: sweet wines by the glass excluded (the Dolci are glass pours);
    vintages after the current year next to sparkling wines are not trusted
    (kept as text)."""
    import datetime
    soup = _soup(raw)
    rows = []
    this_year = datetime.date.today().year
    for item in soup.select(".nectar_food_menu_item"):
        ne, pe = item.select_one(".item_name"), item.select_one(".item_price")
        if not ne or not pe:
            continue
        colour, zone = "", ""
        for h in item.find_all_previous("h4", class_="vc_custom_heading"):
            t = clean_space(h.get_text(" "))
            if SACCH_COLOUR.match(t):
                colour = t
                break
            zone = zone or t
        if not colour or re.match(r"(?i)dolci|liquori|infusi|amari|grappe|distillati", colour):
            continue
        h3 = item.find_previous("h3", class_="vc_custom_heading")
        prod = re.sub(r"\s*\([^)]*\)\s*$", "", clean_space(h3.get_text(" "))) if h3 else None
        name = clean_space(ne.get_text(" "))
        de = item.select_one(".item_description")
        dl = [clean_space(x) for x in de.get_text("\n").split("\n") if clean_space(x)] if de else []
        den = dl[0] if dl else ""
        y = YEAR_RX.search(den)
        year = y.group(0) if y else "-"
        if y and int(year) >= this_year and colour.lower() in ("bolle", "mossi"):
            year = f"!{year}"                             # 'Brut 36 mesi, 2026': not a vintage
        den = _tidy(re.sub(r",?\s*(?:19|20)\d{2}", "", den))
        wine = f"{name} {den}" if den and not re.match(r"(?i)^(?:brut|extra|pas|metodo|vino|selezione)", den) else name
        grapes = dl[-1] if len(dl) > 1 else None
        r = _mk(venue_id, f"{colour} - {zone}", wine, prod, f"{prod} | {name} | {' / '.join(dl)} | {pe.get_text()}",
                _price(pe.get_text(strip=True)), year=year.lstrip("!") if not year.startswith("!") else "-", grapes=grapes)
        if year.startswith("!"):
            r.flags.append(f"vintage_text:{year[1:]}")
        rows.append(r)
    return _dedup(rows)


# ==========================================================================
# 759 22 Cucina Isolana: Cooperto menu, 'Producer – Wine' / 'grape · zone' / price
# ==========================================================================
def b24_cooperto(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows, sec = [], ""
    for i, ln in enumerate(lines):
        if re.fullmatch(r"(?i)bollicine|bianchi|rosati|rossi|spumanti|champagne|dolci|passiti|calici?.*|"
                        r"vini al calice|birre|bevande", ln):
            sec = ln
            continue
        if not re.fullmatch(r"€?\s*\d{1,4}(?:[.,]\d{2})?\s*€?", ln) or i < 2:
            continue
        name, desc = lines[i - 2], lines[i - 1]
        if "·" not in desc or not sec or not _sec_ok(sec):
            continue
        sp = re.split(r"\s+[–-]\s+", name, maxsplit=1)
        prod, wine = (sp[0], sp[1]) if len(sp) == 2 else (None, name)
        grape, _, zone = desc.partition("·")
        grape = grape.strip(" —-") or None
        y = YEAR_RX.search(wine)
        rows.append(_mk(venue_id, sec, _no_year_keep(wine), prod, f"{name} | {desc} | {ln}", _price(ln),
                        year=y.group(0) if y else "-", grapes=grape, region=_tidy(zone) or None))
    return _dedup(rows)


# ==========================================================================
# 749 Mien: 'Wine 2019 – Producer' / '€50' / 'Denomination – grapes - sboccatura 2024 ...'
# ==========================================================================
MIEN_HEAD = re.compile(r"(?i)^(bollicine.*|vini (?:bianchi|rosati|rossi).*|bianchi internazionali|rossi internazionali|"
                       r"francia|germania.*|nuova zelanda|austria|spagna|vini dolci.*|passiti)$")


def b24_mien(venue_id: str, raw: bytes) -> list[WineRow]:
    """Vintage from the name only: the description's tirage/disgorgement
    dates are not vintages (Paolo)."""
    lines = _html_lines(raw)
    rows, colour, sub = [], "", ""
    for i, ln in enumerate(lines):
        if MIEN_HEAD.match(ln):
            if re.search(r"(?i)bollicine|bianchi|rosati|rossi|dolci|passiti", ln):
                colour, sub = ln, ""
            else:
                sub = ln
            continue
        m = re.fullmatch(r"€\s*(\d{1,5}(?:[.,]\d{2})?)", ln)
        if not m or i == 0 or not colour:
            continue
        name = lines[i - 1]
        desc = lines[i + 1] if i + 1 < len(lines) else ""
        sp = re.split(r"\s+[–-]\s+(?=[^–-]+$)", name)
        prod, wine = (sp[1], sp[0]) if len(sp) == 2 else (None, name)
        y = YEAR_RX.search(wine)
        den, _, grapes = desc.partition("–")
        sec = f"{colour} - {sub}" if sub else colour
        if not _sec_ok(sec):
            continue
        rows.append(_mk(venue_id, sec, _no_year_keep(wine), prod, f"{name} | {ln} | {desc[:200]}", _price(m.group(1)),
                        year=y.group(0) if y else "-", grapes=_tidy(re.split(r"\s+-\s+", grapes)[0]) or None))
    return _dedup(rows)


# ==========================================================================
# 760 Passafiume: Wix Restaurants menu, sections Bianchi/Rossi/Rosati/Spumanti
# ==========================================================================
def b24_wix_menu_dash(venue_id: str, raw: bytes) -> list[WineRow]:
    """Item name 'WINE - Producer', description 'grapes - Vol. 13 -
    DENOMINAZIONE : Etna DOC - ORIGINE : ... - ANNATA : 2021'."""
    soup = _soup(raw)
    rows = []
    for sec in soup.select('[data-hook="section.container"]'):
        sn = sec.select_one('[data-hook="section.name"]')
        section = clean_space(sn.get_text(" ")) if sn else ""
        if not _sec_ok(section):
            continue
        for it in sec.select('[data-hook="item.root"]'):
            ne, de, pe = (it.select_one(f'[data-hook="item.{k}"]') for k in ("name", "description", "price"))
            name = clean_space(ne.get_text(" ")) if ne else ""
            desc = clean_space(de.get_text(" ")) if de else ""
            if not name or not pe or _is_not_wine(name):
                continue
            sp = re.split(r"\s*[-–]\s+(?=[^-–]+$)", name)
            wine, prod = (sp[0], sp[1]) if len(sp) == 2 else (name, None)
            wine = wine.title() if wine.isupper() else wine
            den = re.search(r"DENOMINAZIONE\s*:\s*(.+?)\s*-\s*ORIGINE", desc, re.I)
            if den and den.group(1).lower() not in wine.lower():
                wine = f"{wine} {den.group(1)}"
            yr = re.search(r"ANNATA\s*:?\s*((?:19|20)\d{2})", desc, re.I)
            grapes = _tidy(re.split(r"\s*-\s*vol", desc, flags=re.I)[0]) or None
            rows.append(_mk(venue_id, section, wine, prod, f"{name} | {desc} | {pe.get_text()}",
                            _price(pe.get_text(strip=True)), year=yr.group(1) if yr else "-", grapes=grapes))
    return _dedup(rows)


# ==========================================================================
# 753 Cortile Pepe: producer line / 'Wine  2020 Grapes  50' / continuation lines
# ==========================================================================
PEPE_ITEM = re.compile(r"^(\S.*?)\s{2,}(?:((?:19|20)\d{2}|s\.\s?a\.?)\s+)?(\S.*?)\s{2,}(\d{2,4})\s*$")
PEPE_ITEM2 = re.compile(r"^(\S.*?)\s+((?:19|20)\d{2}|s\.\s?a\.?)\s+(\S.*?)\s{2,}(\d{2,4})\s*$")


def b24_pepe_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Layout: a producer line, then rows 'name  vintage  grapes  price';
    long names and grapes wrap onto the next lines (a second name line such
    as 'Metodo Classico', or indented grape lines). Indented one-column lines
    followed by a producer are zones (Palermo, Francia - Bordeaux)."""
    raw_lines = [ln.rstrip() for ln in _pdf_lines(raw) if ln.strip()]
    cls = []
    for ln in raw_lines:
        s = ln.strip()
        lead = len(ln) - len(ln.lstrip())
        if " / " in s and lead < 20:
            cls.append("H")
        elif lead < 5 and (PEPE_ITEM.match(ln.strip()) or PEPE_ITEM2.match(ln.strip())):
            cls.append("I")
        elif lead >= 5:
            cls.append("Z")
        else:
            cls.append("N")

    def nxt(i):
        j = i + 1
        while j < len(cls) and cls[j] == "Z":
            j += 1
        return cls[j] if j < len(cls) else ""

    rows, sec, prod, cur = [], "", None, None
    started = False

    def flush():
        if cur:
            rows.append(_mk(venue_id, sec, cur["wine"], prod_of_cur[0], cur["raw"], _price(cur["price"]),
                            year=cur["year"], grapes=clean_space(cur["grapes"]) or None))

    prod_of_cur = [None]
    for i, (c, ln) in enumerate(zip(cls, raw_lines)):
        s = ln.strip()
        if c == "H":
            flush()
            cur, sec, started = None, clean_space(s), True
            continue
        if not started:
            continue
        if c == "I":
            flush()
            m = PEPE_ITEM.match(s) or PEPE_ITEM2.match(s)
            yr = m.group(2) or "-"
            cur = {"wine": m.group(1), "year": yr if YEAR_RX.fullmatch(yr) else "-", "grapes": m.group(3),
                   "price": m.group(4), "raw": clean_space(s)}
            prod_of_cur[0] = prod
            continue
        if c == "Z":
            j = i + 1
            if j < len(cls) and cls[j] == "N" and nxt(j) == "I":
                continue                                  # zone heading before a producer
            if cur:
                cur["grapes"] += " " + s
                cur["raw"] += " " + clean_space(s)
            continue
        # N
        cols = re.split(r"\s{2,}", s)
        is_cont = cur is not None and (len(cols) > 1 or re.match(r"(?i)^metodo\b", s) or nxt(i) == "N")
        if is_cont:
            cur["wine"] += " " + cols[0]
            if len(cols) > 1:
                cur["grapes"] += " " + " ".join(cols[1:])
            cur["raw"] += " " + clean_space(s)
            continue
        flush()
        cur, prod = None, s
    flush()
    return _dedup(rows)


# ==========================================================================
# 740 Cave Ox: the cellar page embeds the whole list as JSON ('w' rows)
# ==========================================================================
def b24_caveox(venue_id: str, raw: bytes) -> list[WineRow]:
    """Row: [slug, name, producer, category, zone, region, vintage, 'Lt. 0.75',
    price, type, area, sub, country, litres, ...]. 'meditazione' (sweet and
    fortified) is left out, like the sweet sections elsewhere."""
    s = raw.decode("utf-8", "replace")
    i = s.find('{"c":{')
    if i < 0:
        return []
    data = json.loads(s[i:s.find("</script>", i)])
    rows = []
    for w in data.get("w", []):
        name, prod, cat, zone, reg, yr, fmt_s, price, tipo = w[1:10]
        litres = w[13] if len(w) > 13 else 0.75
        if tipo == "meditazione" or not _sec_ok(cat or ""):
            continue
        ml = int(round(float(litres or 0.75) * 1000))
        region = ", ".join(x for x in (zone, reg) if x) or None
        rows.append(_mk(venue_id, cat or tipo, name, prod, f"{name} | {prod} | {cat} | {zone} | {yr} | {fmt_s} | {price}",
                        float(price) if price else None, year=str(yr) if yr and str(yr)[:2] in ("19", "20") else "-",
                        region=region, fmt=ml))
    return _dedup(rows)


# ==========================================================================
# 738 La Curva: Salient tabs; producer <p> then nectar menu items
# ==========================================================================
def b24_lacurva(venue_id: str, raw: bytes) -> list[WineRow]:
    """Wine tabs only (vini bianchi / rossi / champagne / bollicine). A text
    column paragraph names the producer for the items after it; items before
    any producer, house/bulk wine and passiti are left out (Paolo)."""
    soup = _soup(raw)
    rows = []
    for tab in soup.select("div.wpb_tab"):
        tid = tab.get("id", "")
        if not re.search(r"vini|champagne|bollicine", tid):
            continue
        sec = tid.replace("tab-", "").replace("-", " ").title()
        prod = None
        for el in tab.select(".wpb_text_column p, .nectar_food_menu_item"):
            if el.name == "p":
                t = clean_space(el.get_text(" "))
                if t:
                    prod = t
                continue
            ne, pe = el.select_one(".item_name"), el.select_one(".item_price")
            if not ne or not pe or not prod:
                continue
            name = clean_space(ne.get_text(" "))
            de = el.select_one(".item_description")
            desc = clean_space(de.get_text(" ")) if de else ""
            if re.search(r"(?i)\blocale\b|\b75 ?cl\b|sfuso", name + " " + prod) or re.search(r"(?i)passito", desc + name):
                continue
            rows.append(_mk(venue_id, sec, name, prod, f"{prod} | {name} | {pe.get_text(strip=True)} | {desc}",
                            _price(pe.get_text(strip=True)), grapes=desc or None))
    return _dedup(rows)


# ==========================================================================
# 756 Bastione & Costanza: PDF, 'PRODUCER' / 'WINE — 45' / description lines
# ==========================================================================
BAST_SEC = re.compile(r"(?i)^(vini rossi e bianchi fuori isola|vini al calice|.*al calice|vini in bottiglia|"
                      r"spumanti e vini frizzanti|vini bianchi|vini rosati|vini rossi|bollicine italia|vini rossi e bianchi fuori isola|vini passiti.*|vini marsala.*|birre.*|"
                      r"i nostri prodotti)\b")
BAST_ITEM = re.compile(r"^(.+?)\s*[—–-]\s*(\d{1,4}(?:[.,]\d{2})?)\s*(?:€)?\s*$")


def b24_bastione_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Bottles start at 'vini in bottiglia'; glasses before it, passiti,
    Marsala/grappa and beer after the wines are left out (Paolo)."""
    lines = [clean_space(x) for x in _pdf_lines(raw) if clean_space(x)]
    rows, sec, zone, on = [], "", None, False
    cur = None

    def flush():
        if cur:
            desc = " ".join(cur["desc"])
            y = YEAR_RX.search(cur["wine"]) or YEAR_RX.search(desc)
            rows.append(_mk(venue_id, sec, cur["wine"], cur["prod"], f"{cur['prod']} | {cur['line']} | {desc}",
                            _price(cur["price"]), year=y.group(0) if y else "-", region=zone,
                            grapes=_tidy(re.sub(r"(?i)\b(?:19|20)\d{2}\b", "", desc)) or None))

    for i, ln in enumerate(lines):
        m = BAST_SEC.match(ln)
        if m:
            flush()
            cur = None
            h = m.group(1).lower()
            if "in bottiglia" in h:
                on = True
                continue
            if re.search(r"passit|marsala|birr|nostri prodotti|calice", h):
                on = False if on and re.search(r"birr|nostri", h) else on
                sec = "SKIP"
                continue
            sec = m.group(1).split(" Sparkling")[0]
            continue
        if not on:
            continue
        if re.match(r"(?i)^zona\b", ln):
            flush()
            cur = None
            zone = _tidy(re.sub(r"(?i)^zona\s*(?:dell[a’']\s*)?", "", ln)) or None
            continue
        mi = BAST_ITEM.match(ln)
        if mi and re.fullmatch(r"(?:19|20)\d{2}", mi.group(1).strip()):
            mi = None                                     # '2023-2024' vintage line
        if mi and i > 0 and lines[i - 1].upper() == lines[i - 1] and not BAST_ITEM.match(lines[i - 1]):
            flush()
            cur = None
            if sec == "SKIP" or not _sec_ok(sec):
                continue
            wine = mi.group(1)
            if wine.isupper():
                wine = wine.title()
            prod = lines[i - 1].title()
            cur = {"wine": wine, "prod": prod, "price": mi.group(2), "line": ln, "desc": []}
            continue
        if mi and i + 1 < len(lines) and lines[i + 1].upper() == lines[i + 1] and not BAST_ITEM.match(lines[i + 1]) \
                and mi.group(1).upper() == mi.group(1):
            flush()                                       # 'PRODUCER – 45' / 'WINE NAME'
            cur = None
            if sec == "SKIP" or not _sec_ok(sec):
                continue
            cur = {"wine": lines[i + 1].title(), "prod": mi.group(1).title(), "price": mi.group(2), "line": ln, "desc": [],
                   "skip1": True}
            continue
        if re.match(r"(?i)^(selezione di vini|selection of|red and white|and the world|bottled wine|sparkling wine$)", ln):
            continue
        if cur and cur.pop("skip1", False):
            continue
        if cur and not (ln.upper() == ln and i + 1 < len(lines) and BAST_ITEM.match(lines[i + 1])):
            cur["desc"].append(ln)
    flush()
    return _dedup(rows)


# ==========================================================================
# 746 4 Archi: <div id="rossi-etna"><h4>; li.cantina producer; li h5 em wine; span grapes. No prices.
# ==========================================================================
def b24_4archi(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for h4 in soup.select("div[id] > h4"):
        div = h4.parent
        sec = clean_space(h4.get_text(" ").replace('"', ""))
        if not _sec_ok(sec):
            continue
        prod, town = None, None
        for li in div.select("li"):
            if "cantina" in (li.get("class") or []):
                st = li.find("strong")
                prod = clean_space(st.get_text(" ")).title() if st else None
                town = clean_space(li.get_text(" ").replace(st.get_text(" ") if st else "", "")).strip(" -–") or None
                continue
            em = li.select_one("h5 em") or li.select_one("h5")
            if not em or not prod:
                continue
            wine = clean_space(em.get_text(" ")).strip("• ").replace("“", '"').replace("”", '"')
            sp = li.find("span")
            grapes = clean_space(sp.get_text(" ")).strip("() ") if sp else None
            rows.append(_mk(venue_id, sec, wine.replace('"', ""), prod, f"{prod} | {town} | {wine} | {grapes}", None,
                            region=town, grapes=grapes or None))
    return _dedup(rows)


# ==========================================================================
# 741 Monaci delle Terre Nere: PDF without prices. Producer line (+ prose),
# rows 'Wine   Grapes   [Magnum]   2019', extra vintages on their own lines.
# ==========================================================================
MONACI_SEC = re.compile(r"(?i)^(sicilian sparkling|italian sparkling|english sparkling|bollicine inglesi|french sparkling.*|"
                        r".*etna wines|rest of sicily|the continent|francia|spagna|slovenia|austria|germania|libano|"
                        r"sud africa|portogallo|australia|usa|georgia|grecia|meditation wines|vini al calice|wine by the glass)$")
MONACI_PLACE = re.compile(r"(?i)^(piemonte|lombardia|veneto|liguria|toscana|friuli.*|trentino.*|alto adige|emilia.*|marche|"
                          r"umbria|lazio|abruzzo|campania|puglia|basilicata|calabria|sardegna|valle d.aosta|molise|"
                          r"coteaux champenois|champagne|borgogna|bourgogne|bordeaux|loira|loire|alsazia|alsace|jura|"
                          r"rodano|rh[oô]ne|provenza|languedoc.*|savoia|beaujolais|sud ovest|mosella|italia|france|c[oô]te d[e'’ ].*|"
                          r"m[aâ]connais|chablis|champagne.*|wachau|kamptal|mosel|rheingau|pfalz|savoie|england|vall[eé]e de la marne|"
                          r"la montagna di reims|montagne de reims|c[oô]tes? du rh[oô]ne|vezelay|madrid|galizia|epernay|"
                          r"andalucia|alicante|aube|c[oô]te des blancs|catalunya|rioja|jerez|canarie|tenerife)$")
MONACI_VINT = re.compile(r"(?i)^(?:(?:19|20)\d{2}|s\.\s?a\.?|\d{2} anni)$")
MONACI_FMT = re.compile(r"(?i)^(magnum|j[eè]roboam|formato\s+[\d,]+|mathusalem|rehoboam)$")


def _monaci_fmt(t: str | None) -> int | None:
    if not t:
        return None
    t = t.lower()
    if "magnum" in t:
        return 1500
    if "roboam" in t:
        return 3000
    m = re.search(r"0,(\d{2,3})", t)
    return int(m.group(1).ljust(3, "0")) if m else None


def b24_monaci_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """The 'Fine Wine List' and sommelier pairings (duplicates), the
    meditation wines and the by-the-glass pages are left out (Paolo: no
    calici, abbinamenti, sidro). Half bottles keep their format."""
    lines = [ln.rstrip() for ln in _pdf_lines(raw) if ln.strip()]
    rows, sec, on, prod = [], "", False, None
    last, prev_kind, prev_prod = None, "start", [None]

    def add(wine, grapes, fmt_t, vint, src):
        wine_c = re.sub(r",?\s*0,\d{2,3}\s*(?:cl)?", "", wine)
        fmt = _monaci_fmt(fmt_t) or _monaci_fmt(wine)
        rows.append(_mk(venue_id, sec, wine_c, prod, src, None,
                        year=vint if YEAR_RX.fullmatch(vint or "") else "-", grapes=grapes or None, fmt=fmt))

    for ln in lines:
        s = clean_space(ln)
        lead = len(ln) - len(ln.lstrip())
        if re.fullmatch(r"\d{1,3}", s):
            prev_kind = "page"
            continue
        hm = MONACI_SEC.match(s)
        if hm and "  " not in ln.strip() and not s[0].isdigit():
            h = hm.group(1).lower()
            on = not re.search(r"meditation|calice|glass", h)
            sec, prod, last, prev_kind = s, None, None, "head"
            continue
        if not on:
            continue
        cols = [c for c in re.split(r"\s{2,}", ln.strip()) if c]
        # vintage-only / format+vintage line: another vintage of the last wine
        if last and cols and MONACI_VINT.match(cols[-1]) and all(MONACI_FMT.match(c) or MONACI_VINT.match(c) for c in cols):
            f = next((c for c in cols if MONACI_FMT.match(c)), None)
            add(last[0], last[1], f, cols[-1], s)
            prev_kind = "item"
            continue
        if len(cols) == 2 and re.fullmatch(r"(?i)(naturale|biodinamico|biologic[oa]|bio|biologio)", cols[1]):
            ln = s = cols[0]
            cols = [s]
        if len(cols) >= 2 and lead < 12:
            vint = cols[-1] if MONACI_VINT.match(cols[-1]) else None
            body = cols[:-1] if vint else cols
            f = next((c for c in body[1:] if MONACI_FMT.match(c)), None)
            body = [c for c in body if c != f]
            if not prod or not vint and len(body) < 2:
                prev_kind = "other"
                continue
            wine, grapes = body[0], ", ".join(body[1:])
            if re.match(r"(?i)formato\b", wine) and prev_kind == "prod" and prev_prod[0]:
                f, wine, prod = wine, prod, prev_prod[0]     # 'Oslavje Orange Wine' / 'Formato 0,50  grapes  2018'
            wine = wine.replace("“", '"').replace("”", '"')
            last = (wine, grapes)
            add(wine, grapes, f, vint or "-", s)
            prev_kind = "item"
            continue
        if lead >= 20 and last:                        # wrapped grapes (+ vintage) of the last row
            prev_kind = "item"
            continue
        if len(s) >= 60:
            prev_kind = "prose"
            continue
        if MONACI_PLACE.match(s):
            prev_kind = "place"
            continue
        if prev_kind in ("item", "head", "page", "place", "start"):
            p = re.sub(r"(?i)[\s.,]*\b(naturale|biodinamico|biologic[oa]|biologio|bio)\b\.?$", "", s)
            p = re.sub(r"(?i)^ancestrale\s*-\s*", "", p)
            if prev_kind != "item" or last is not None:
                prev_prod[0] = prod
            prod = p.split(",")[0].strip() or None
            if prod and prod.isupper():
                prod = prod.title()
            last = None
            prev_kind = "prod"
            continue
        prev_kind = "prose"
    return _dedup(rows)

REGION_IMPORTERS = {
    "b24_uzeta": b24_uzeta,
    "b24_leggimenu_caps": b24_leggimenu_caps,
    "b24_ilsale": b24_ilsale,
    "b24_curtigghiu": b24_curtigghiu,
    "b24_duda_menu": b24_duda_menu,
    "b24_umenu": b24_umenu,
    "b24_materia_pdf": b24_materia_pdf,
    "b24_vico_pdf": b24_vico_pdf,
    "b24_sabir_pdf": b24_sabir_pdf,
    "b24_porticciolo_pdf": b24_porticciolo_pdf,
    "b24_portaterra_pdf": b24_portaterra_pdf,
    "b24_thomas_pdf": b24_thomas_pdf,
    "b24_rossodivino_pdf": b24_rossodivino_pdf,
    "b24_capone_pdf": b24_capone_pdf,
    "b24_sangiorgio_pdf": b24_sangiorgio_pdf,
    "b24_batu_pdf": b24_batu_pdf,
    "b24_glass_shopify": b24_glass_shopify,
    "b24_ethica": b24_ethica,
    "b24_saccharum": b24_saccharum,
    "b24_cooperto": b24_cooperto,
    "b24_mien": b24_mien,
    "b24_wix_menu_dash": b24_wix_menu_dash,
    "b24_pepe_pdf": b24_pepe_pdf,
    "b24_caveox": b24_caveox,
    "b24_lacurva": b24_lacurva,
    "b24_bastione_pdf": b24_bastione_pdf,
    "b24_4archi": b24_4archi,
    "b24_monaci_pdf": b24_monaci_pdf,
}

REGION_FETCHERS = {
    "b24_ilsale_fetch": b24_ilsale_fetch,
    "b24_leggimenu_tree_fetch": b24_leggimenu_tree_fetch,
    "b24_shopify_multi_fetch": b24_shopify_multi_fetch,
}
