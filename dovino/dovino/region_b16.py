"""Importers for Paolo's batch 16 (Veneto outside the provincial capitals:
Cortina d'Ampezzo, Dolomites, Asiago plateau, Lake Garda, Valpolicella,
Vicenza and Padua provinces). Sources are in sources_b16.json (ids
``n<census>_<slug>``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``REGION_IMPORTERS`` under a ``b16_`` name. Paolo's
per-venue exclusions (glasses, Coravin, beer, spirits, half bottles, large
formats...) are applied in the importers; pipeline.keep_row removes the rest.
"""
from __future__ import annotations

import json
import re

from .model import WineRow
from .shops import _is_not_wine, _pdf_text, _row, _soup
from .textutil import clean_space, find_format, find_vintage, parse_price

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<!\d){YEAR}(?!\d)")
GLASS_RX = re.compile(r"calic[ei]|al bicchiere|by the glass|mescita|coravin|\bglass\b", re.I)
SKIP_RX = re.compile(r"birr|beer|cocktail|distillat|spirit|liquor|liquori|\bamar[io]\b|grapp|whisk|\brum\b|\bgin\b|"
                     r"vodka|cognac|armagnac|calvados|analcol|bibite|soft drink|acqua|caff[eè]|aperitiv|drink|"
                     r"tisan|sfuso|\bsciroppi", re.I)
SECTION_COLOURS = [
    (re.compile(r"bollicin|spumant|champagne|franciacorta|trento|metodo classico|sparkling|cr[ée]mant|prosecco|"
                r"bubbl|charmat|ancestral|frizzant", re.I), "Bollicine"),
    (re.compile(r"rosat|ros[ée]\b|chiaretto|rosé wines|rose wines", re.I), "Rosati"),
    (re.compile(r"dolc|dessert|passit|sweet|contemplazion|meditazion|muffa|recioto|vendemmia tardiva", re.I), "Dolci"),
    (re.compile(r"orange|macerat|arancion", re.I), "Orange"),
    (re.compile(r"bianc|white|blanc", re.I), "Bianchi"),
    (re.compile(r"ross[io]\b|ross[ie]\b|red|rouge", re.I), "Rossi"),
]


def _colour(*texts: str) -> str | None:
    for t in texts:
        for rx, name in SECTION_COLOURS:
            if t and rx.search(t):
                return name
    return None


def _fmt(s: str) -> int:
    """find_format, but '0,50 l' / '1,5 l' read as litres (find_format gives 50000 for '0,50 l')."""
    m = re.search(r"\b(\d[.,]\d{1,3}|\d)\s*(?:l|lt|litri)\b", s or "", re.I)
    if m:
        v = int(round(float(m.group(1).replace(",", ".")) * 1000))
        if 100 <= v <= 15000:
            return v
    return find_format(s or "")


def _tidy(s: str | None) -> str:
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*]+|[\s,;:–—\-|·•*]+$", "", s or ""))


# ==========================================================================
# Qarta (platform, *.qarta.cloud): every item is an <article class="q-item">
# whose data-item attribute is JSON: type (wine/other), name, price, variants
# (Calice / Bottiglia ...) and attributes.producer. Wines are the items of the
# menu titled "Carta dei vini"; sections are its <h3> titles.
# ==========================================================================
def b16_qarta(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows: list[WineRow] = []
    for menu in soup.select("section.q-menu"):
        title = menu.find(class_="q-menu__title")
        if not title or not re.search(r"vin|wine|wein", title.get_text(), re.I):
            continue
        for sec in menu.select("section.q-section"):
            h = sec.find(class_="q-section__title")
            section = clean_space(h.get_text()) if h else ""
            parent = sec.find_parent("section", class_="q-section")
            if parent is not None and parent.find(class_="q-section__title"):
                section = clean_space(parent.find(class_="q-section__title").get_text()) + " - " + section
            if GLASS_RX.search(section) or SKIP_RX.search(section):
                continue
            for art in sec.select("article.q-item"):
                if art.find_parent("section", class_="q-section") is not sec:
                    continue
                try:
                    it = json.loads(art.get("data-item") or "{}")
                except ValueError:
                    continue
                if it.get("type") != "wine":
                    continue
                name = clean_space(it.get("name") or "")
                producer = clean_space((it.get("attributes") or {}).get("producer") or "") or None \
                    if isinstance(it.get("attributes"), dict) else None
                price = None
                fmt = 750
                variants = it.get("variants") or []
                if variants:
                    for v in variants:
                        vn = (v.get("name") or "").lower()
                        if GLASS_RX.search(vn) or re.search(r"mezz|0[.,]375|half|caraf", vn):
                            continue
                        if v.get("price_cents"):
                            price = v["price_cents"] / 100
                            fmt = _fmt(vn) if re.search(r"magnum|1[.,]5|\bl\b|cl", vn) else 750
                            break
                elif it.get("price_cents"):
                    price = it["price_cents"] / 100
                if price is None or not name:
                    continue
                rows.append(_row(venue_id, section, name, producer, f"{section} | {name} | {producer} | {price}",
                                 price=price, fmt=fmt, region=None))
    return rows


# ==========================================================================
# Rifugio Lagazuoi (text PDF): 'Name   € 45' then a detail line
# '2021 · Producer DOC · 12,5%'; or 'Name' / 'Producer DOC · 13%' followed by
# indented '  2022   € 40' vintage lines (one row each). Names may wrap.
# Paolo: skip glasses, half bottles, magnum and jeroboam.
# ==========================================================================
LAG_SECTIONS = re.compile(r"^(Vino al calice.*|Spumanti|Champagne|Vini bianchi|Bianchi dall.Italia|Vini rossi|"
                          r"Francia e mondo|Magnum.*|Jeroboam.*|Mezze bottiglie.*|Vini da contemplazione.*|"
                          r"Rossi dall.Italia|Vini rosati)$", re.I)
LAG_SUB = re.compile(r"^(Rossi|Bianchi|Rosati|Bollicine|Spumanti e Champagne)$", re.I)
LAG_PRICE = re.compile(r"^(?P<body>.*?)\s*€\s*(?P<p>\d{1,3}(?:\.\d{3})*(?:,\d{2})?)$")
LAG_VINT = re.compile(rf"^\s+(?P<y>{YEAR}|s\.?a\.?)\b.*?€\s*(?P<p>\d{{1,3}}(?:\.\d{{3}})*(?:,\d{{2}})?)\s*$")
APPELLATION = re.compile(r"\s+(?:DOCG|DOC|IGT|IGP|DOP|AOC|AOP|VdF|VSQ|Brut Nature|Extra Brut|Pas Dos[ée]|Dosaggio Zero|"
                         r"Dosage Z[ée]ro|Brut|Extra Dry|Dry|Riserva)(?=\s|$).*$", re.I)
LAG_CONNECT = re.compile(r"(?:\b(?:di|del|della|dei|delle|de|la|le|il|e|of|d)|[-–,’'])$", re.I)


def _lag_detail(s: str) -> tuple[str | None, int | None]:
    parts = [p.strip() for p in s.split("·")]
    vintage = None
    prod = None
    for p in parts:
        if re.fullmatch(YEAR, p):
            vintage = int(p)
        elif re.fullmatch(r"s\.?\s?a\.?", p, re.I) or "%" in p:
            continue
        elif prod is None:
            prod = p
    if prod:
        prod = re.sub(r"\s*·?\s*0[,.]\d+\s*l\b", "", prod)
        prod = _tidy(APPELLATION.sub("", " " + prod))
    return prod or None, vintage


def b16_lagazuoi_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [l.rstrip() for l in _pdf_text(raw).splitlines() if l.strip()]
    rows: list[WineRow] = []
    section, skip = "", True
    name_buf: list[str] = []          # unpriced lines since the last item
    cur = None                        # dict(name, price, producer, vintage, detail)

    def emit(c, price, vintage):
        if skip or price is None or not c.get("name"):
            return
        name = clean_space(c["name"])
        rows.append(_row(venue_id, section, name, c.get("producer"),
                         f"{name} | {c.get('producer')} | {vintage} | {price}", price=price,
                         vintage_src=str(vintage) if vintage else name, fmt=500 if re.search(r"0,5 l", section) else 750))

    for line in lines:
        s = line.strip()
        if s.startswith("Rifugio Lagazuoi") or re.match(r"^(Indice|Tocca una voce|Carta dei vini|Weinkarte)", s):
            continue
        big = re.match(r"^(Magnum|Jeroboam|Mezze)", section)
        if LAG_SECTIONS.match(s) and not (big and re.match(r"^(Spumanti|Champagne)$", s)):
            section = s
            skip = bool(re.search(r"calice|magnum|jeroboam|mezze", s, re.I))
            name_buf, cur = [], None
            continue
        if (LAG_SUB.match(s) or big) and section and (LAG_SUB.match(s) or re.match(r"^(Spumanti|Champagne)$", s)):
            section = re.sub(r" - .*", "", section) + " - " + s
            name_buf, cur = [], None
            continue
        mv = LAG_VINT.match(line)
        if mv and cur and cur.get("detail"):
            y = mv.group("y")
            emit(cur, parse_price(mv.group("p")), int(y) if y.isdigit() else None)
            continue
        is_detail = "·" in s and ("%" in s or re.match(rf"^{YEAR}\s*·", s) or re.match(r"^s\.a\.", s))
        if is_detail:
            if cur is None:
                if not name_buf:
                    continue
                # take the last heading-like line, joined to the previous one when it wrapped
                nm = name_buf[-1]
                if len(name_buf) >= 2 and LAG_CONNECT.search(name_buf[-2]):
                    nm = name_buf[-2] + " " + nm
                cur = {"name": nm, "price": None}
            if cur.get("detail"):
                continue                       # wrapped detail ('DOC · 14%')
            prod, vint = _lag_detail(s)
            cur.update(producer=prod, detail=True)
            if cur["price"] is not None:
                emit(cur, cur["price"], vint)
            name_buf = []
            continue
        mp = LAG_PRICE.match(s)
        if mp and mp.group("body"):
            cur = {"name": mp.group("body"), "price": parse_price(mp.group("p"))}
            name_buf = []
            continue
        if cur and cur["price"] is not None and not cur.get("detail"):
            cur["name"] += " " + s             # wrapped name of a priced item
            continue
        cur = None
        name_buf.append(s)
    return rows


# ==========================================================================
# Generic column PDFs (pdftotext -layout): fields split on 2+ spaces. The
# caller names the role of the text fields in order ('name', 'producer',
# 'vintage', 'zone', 'skip'); price fields ('€ 45,00', '45 €') are found
# anywhere: the first is the bottle price, a later one the glass price.
# Lines without a price that start at column 0 are headings (section or
# region); indented ones (or ones whose fields sit under the previous
# item's columns) are continuations of the previous item's fields.
# ==========================================================================
COL_SPLIT = re.compile(r"\s{2,}")
PRICE_F = re.compile(r"^(?:€\s*)?(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:\.\d{2})?)\s*(?:€|euro)?$", re.I)
EURO_F = re.compile(r"€")
VINT_F = re.compile(rf"^(?:{YEAR}(?:\s*[-/]\s*(?:\d{{2}}|{YEAR}))?|s/?\.?a\.?|n\.?v\.?|S/a)$", re.I)


def _fields(line: str) -> list[tuple[int, str]]:
    out, pos = [], 0
    for part in COL_SPLIT.split(line):
        i = line.find(part, pos)
        if part.strip():
            out.append((i, part.strip()))
        pos = i + len(part)
    return out


def _col_items(text: str, roles: list[str], need_euro: bool = True, heading_rx=None,
               cont_indent: int = 1, skip_line=None, main_rx=None):
    """Yield dicts: section, fields{role: text}, price, glass, raw."""
    items = []
    section = main = ""
    last = None
    for line in text.splitlines():
        line = line.replace("\xa0", " ").rstrip()
        s = line.strip()
        if not s or re.fullmatch(r"\d{1,3}|Pagina \d+ di \d+", s):
            continue
        if skip_line and skip_line.search(s):
            continue
        line = re.sub(r"(?<=\S) (\d{1,4}(?:[.,]\d{1,2})? ?€)", r"  \1", line)   # '52 € 10,5 €'
        line = re.sub(r"(?<=\S) (€ ?\d{1,4}(?:[.,]\d{1,2})?)(?=\s|$)", r"  \1", line)
        f = _fields(line)
        prices = [(x, t) for x, t in f if PRICE_F.match(t) and (EURO_F.search(t) or not need_euro)]
        # a lone '€' field followed by a number field
        if need_euro and not prices:
            for k in range(len(f) - 1):
                if f[k][1] == "€" and PRICE_F.match(f[k + 1][1]):
                    prices = [(f[k + 1][0], f[k + 1][1])]
                    f = f[:k] + f[k + 1:]
                    break
        if prices:
            px = prices[0][0]
            texts = [(x, t) for x, t in f if (x, t) not in prices and t != "€" and x < px]
            vals: dict[str, str] = {}
            cols: list[tuple[int, str]] = []
            ri = 0
            for x, t in texts:
                if VINT_F.match(t) and "vintage" in roles:
                    role = "vintage"
                else:
                    while ri < len(roles) and (roles[ri] == "vintage" or roles[ri] in vals):
                        ri += 1
                    role = roles[ri] if ri < len(roles) else roles[-1]
                vals[role] = (vals.get(role, "") + " " + t).strip()
                cols.append((x, role))
            last = {"section": section, "main": main, "vals": vals, "cols": cols, "lines": [texts],
                    "price": parse_price(prices[0][1].replace("€", "")),
                    "glass": parse_price(prices[1][1].replace("€", "")) if len(prices) > 1 else None,
                    "raw": s}
            items.append(last)
            continue
        indent = len(line) - len(line.lstrip())
        is_head = bool(heading_rx.search(s)) if heading_rx else indent < cont_indent
        if last is not None and not is_head and last["cols"]:
            cands = last["cols"] + ([(0, roles[0])] if roles[0] not in last["vals"] else [])
            for x, t in f:                      # continuation: field -> nearest column of the item
                role = min(cands, key=lambda c: abs(c[0] - x))[1]
                if role != "vintage":
                    last["vals"][role] = (last["vals"].get(role, "") + " " + t).strip()
            last["raw"] += " / " + s
            last["lines"].append(f)
            continue
        if is_head:
            section = s
            if main_rx is not None and main_rx.search(s):
                main = s
        last = None
    return items



def _col_rows(venue_id, items, skip_section=None, fmt_rx=None) -> list[WineRow]:
    rows = []
    for it in items:
        sec, v = it["section"], it["vals"]
        if skip_section and skip_section.search(sec):
            continue
        name = _tidy(v.get("name"))
        if not name or it["price"] is None:
            continue
        prod = _tidy(v.get("producer")) or None
        vint = v.get("vintage") or ""
        src = name + " " + (v.get("skip") or "")
        if fmt_rx and fmt_rx.search(src):
            continue
        clean = re.sub(r"\s*\b\d{3,4}\s*ml\b|\s*\b0[.,]\d{2,3}\s*l\b", "", name)
        rows.append(_row(venue_id, sec, _tidy(clean), prod, it["raw"], price=it["price"],
                         vintage_src=vint if re.search(YEAR, vint) else name,
                         fmt=_fmt(src), region=_tidy(v.get("zone")) or None))
    return rows


# Trattoria Costadoro: 'Name 750 ml   Producer   15 €   [3€]' under grape/zone headings.
def b16_costadoro_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    items = _col_items(_pdf_text(raw), ["name", "producer"], cont_indent=99,
                       skip_line=re.compile(r"^(Cantina|Winery|Weingut)\s+(Bottiglia|Bottle|Flasche)"))
    return _col_rows(venue_id, items)



# Rifugio Scoiattoli: 'Name   2019   Producer   ( Zone )   € 50,00' under
# centred upper-case headings. In the sparkling pages the third column is
# often 'Champagne Brut <House>' or an appellation: then the first column is
# the house (or a label) and the producer is left empty unless the third
# column ends with a known house name. Paolo: no half bottles, no magnum.
UPPER_HEAD = re.compile(r"^[^a-z]{3,}$")
SPARK_APP = re.compile(r"^(Champagne|Franciacorta|Trento|Alta Langa|Prosecco|Metodo Classico|Pomino|Valdobbiadene|"
                       r"Cartizze|Oltrep)", re.I)


def b16_scoiattoli_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    items = _col_items(_pdf_text(raw), ["name", "vintage", "producer", "zone"], heading_rx=UPPER_HEAD,
                       skip_line=re.compile(r"Le date potrebbero"),
                       main_rx=re.compile(r"^(I|LE|IL|GLI)\s"))
    rows = []
    for it in items:
        if re.search(r"MEZZE|MAGNUM|BICCHIERE", it["main"]):
            continue
        first = it["lines"][0]
        vi = next((k for k, (x, t) in enumerate(first) if VINT_F.match(t)), None)
        vx = first[vi][0] if vi is not None else None
        vint = first[vi][1] if vi is not None else ""
        if vi is not None:
            name_f = [t for x, t in first[:vi]]
            rest = [t for x, t in first[vi + 1:]]
        else:
            name_f, rest = [t for x, t in first[:1]], [t for x, t in first[1:]]
        zone = " ".join(t for t in rest if t.startswith("("))
        prod = " ".join(t for t in rest if not t.startswith("("))
        for f in it["lines"][1:]:
            for x, t in f:
                if t.startswith("(") or t.startswith("½"):
                    continue
                if vx is None or x < vx:
                    name_f.append(t)
        name = _tidy(re.sub(r"\(\s*[^()]*(?:mesi|barrique|botti?|legno|tonneaux)[^()]*\)?", "", " ".join(name_f)))
        txt = it["raw"]
        if txt.split(" / ")[0].count("€") > 1:
            continue                               # two wines merged on one line
        if re.search(r"½|1/2|mezza|magnum|0[,.]375|37[,.]5\s*cl", txt, re.I):
            continue
        prod = _tidy(prod)
        if prod and SPARK_APP.match(prod):
            name, prod = f"{name} {prod}", None
        if not name or it["price"] is None or "€" in (prod or ""):
            continue
        rows.append(_row(venue_id, it["section"], name, prod or None, txt, price=it["price"],
                         vintage_src=vint if re.match(YEAR, vint) else name,
                         region=_tidy(zone.strip("() ")) or None))
    return rows



# Dolomiti Lodge Alverà (HTML): sections '.carta-vini-container' with an <h2>;
# each '.dish-row' has the name (h3, '... - 2022'), '.dish-price' and the
# producer in '.dish-ingredient'. Paolo: skip large formats, half bottles and
# the Champagnes without a producer.
def b16_alvera_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for cont in soup.select(".carta-vini-container"):
        h = cont.find("h2")
        section = clean_space(h.get_text()) if h else ""
        if re.search(r"magnum|grandi formati|grandi bottiglie|mezz|375", section, re.I):
            continue
        for d in cont.select(".dish-row"):
            n, p, i = d.select_one(".dish-name"), d.select_one(".dish-price"), d.select_one(".dish-ingredient")
            if not n or not p:
                continue
            name = clean_space(n.get_text(" "))
            prod = clean_space(i.get_text(" ")) if i else ""
            price = parse_price(p.get_text())
            if not prod or price is None or re.search(r"magnum|jeroboam|mathusalem|375|1[,.]5\s*l", name + prod, re.I):
                continue
            fmt = _fmt(name)
            name = clean_space(re.sub(r"\b\d{3}\s*ml\b", "", name))
            m = re.search(rf"\s+-\s*({YEAR})\s*$", name)
            wine = name[:m.start()] if m else name
            rows.append(_row(venue_id, section, _tidy(wine), prod, f"{name} | {prod} | {price}", price=price,
                             vintage_src=m.group(1) if m else wine, fmt=fmt))
    return rows



def _title(s: str) -> str:
    """'barbera d’alba paolina' -> 'Barbera d’Alba Paolina' (lists written all lower-case)."""
    small = {"di", "del", "della", "dei", "delle", "da", "e", "in", "la", "le", "il", "de", "du", "des", "et"}
    out = []
    for i, w in enumerate(s.split()):
        lw = w.lower()
        if i and lw in small:
            out.append(lw)
        elif re.match(r"^[dl][’']", lw) and len(lw) > 2:
            out.append(lw[:2] + lw[2:].capitalize())
        elif lw in {"igt", "doc", "docg", "aoc", "igp"}:
            out.append(lw.upper())
        else:
            q = re.match(r"^([“\"‘'(«]*)(.*)$", w)
            out.append(q.group(1) + q.group(2)[:1].upper() + q.group(2)[1:].lower())
    return " ".join(out)


# Lavoi (HTML table 'wine | producer | note', all lower case, no prices and no
# sections). Paolo: skip half bottles.
def b16_lavoi_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for tr in soup.select(".blog_box table tr"):
        tds = [clean_space(td.get_text(" ")) for td in tr.find_all("td")]
        if len(tds) < 2 or not tds[0] or not tds[1]:
            continue
        txt = " ".join(tds)
        if re.search(r"mezz|0[,.]375|\b375\b|half|1/2", txt, re.I) or _is_not_wine(tds[0]):
            continue
        wine, prod = _title(tds[0]), _title(tds[1])
        rows.append(_row(venue_id, "", wine, prod, txt))
    return rows



# Enoteca della Valpolicella (Nuxt, server-rendered): '.category' blocks
# (region <h3>) with 'li.list__row' = [vintage, 'Producer - Wine']. No prices.
def b16_enoteca_valpolicella(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for cat in soup.select("section.wines .category"):
        h = cat.find("h3")
        region = clean_space(h.get_text(" ")).title() if h else None
        if region and GLASS_RX.search(region):
            continue
        for li in cat.select("li.list__row"):
            t = [clean_space(d.get_text(" ")) for d in li.select("div.text")]
            if len(t) < 2:
                continue
            year, body = (t[0], t[1]) if YEAR_RX.fullmatch(t[0]) or not t[0] else ("", " ".join(t))
            prod, _, wine = body.partition(" - ")
            if not wine:
                prod, wine = None, body
            fmt = _fmt(wine)
            wine = _tidy(re.sub(r"\bmagnum\b", "", wine, flags=re.I))
            rows.append(_row(venue_id, "", wine, prod, f"{year} | {body}", vintage_src=year or wine,
                             fmt=fmt, region=region))
    return rows



# Le Rasole (Astro HTML): section <h2> (Spumanti/Bianchi/Rosati/Rossi) >
# producer groups (h4 + town) > article.wine-item (h3 name, details, offers
# '2024 · 0.75 l · bottle €27.00'; one row per offer). Glass offers skipped.
def b16_lerasole_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for sec in soup.select("section.wine-section"):
        h = sec.select_one("header h2")
        section = clean_space(h.get_text(" ")) if h else ""
        for grp in sec.select("section.producer-group"):
            ph = grp.select_one(".producer-heading h4")
            prod = clean_space(ph.get_text(" ")) if ph else None
            for art in grp.select("article.wine-item"):
                nh = art.select_one(".item-heading h3")
                if not nh:
                    continue
                name = clean_space(nh.get_text(" "))
                det = art.select_one(".wine-details")
                grapes = clean_space(det.get_text(" ")).split(" · ")[0] if det else None
                for li in art.select("ul.offers li"):
                    o = clean_space(li.get_text(" "))
                    if GLASS_RX.search(o):
                        continue
                    m = re.search(r"€\s*([\d.,]+)", o)
                    if not m:
                        continue
                    ml = re.search(r"(\d+(?:[.,]\d+)?)\s*l\b", o)
                    fmt = int(round(float(ml.group(1).replace(",", ".")) * 1000)) if ml else 750
                    if fmt < 700 and not re.search(r"dolc|sweet|passit", section, re.I):
                        continue
                    y = YEAR_RX.search(o)
                    rows.append(_row(venue_id, section, name, prod, f"{prod} | {name} | {o}",
                                     price=parse_price(m.group(1)), vintage_src=y.group(0) if y else name,
                                     fmt=fmt, grapes=grapes))
    return rows



def _html_lines(node) -> list[str]:
    for br in node.find_all("br"):
        br.replace_with("\n")
    out = []
    for el in node.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li"]):
        if el.find(["p", "li"]):
            continue
        out += [clean_space(x) for x in el.get_text("").split("\n") if clean_space(x)]
    return out


def _is_upper(s: str) -> bool:
    letters = [c for c in s if c.isalpha()]
    return bool(letters) and sum(c.isupper() for c in letters) / len(letters) > 0.85


# Il Convivio (WordPress text): 'PRODUCER (TOWN PROV)' upper-case lines, then
# 'Wine (grapes) [cal. € 5,00] € 30,00' lines; other upper-case lines are
# sections (LE BOLLICINE, I BIANCHI...) or regions. Glass prices dropped,
# beer skipped (Paolo).
def b16_convivio_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    body = soup.select_one(".entry-content") or soup.select_one("article") or soup.body
    rows, section, region, prod = [], "", None, None
    for line in _html_lines(body):
        line = line.replace("…", "").strip(" .")
        m = re.search(r"€\s*(\d{1,4}(?:[.,]\d{2})?)\s*$", line)
        if m and not _is_upper(line[:m.start()]):
            if SKIP_RX.search(section) or prod is None:
                continue
            body_t = re.sub(r"\s*(?:cal\.?|calice)\s*€\s*[\d.,]+", "", line[:m.start()]).strip()
            body_t = re.sub(r"\s*€\s*[\d.,]+\s*$", "", body_t)
            fmt = _fmt(body_t)
            body_t = re.sub(r"\s*\b0[,.]\d{2,3}\s*l\b", "", body_t)
            rows.append(_row(venue_id, section, _tidy(body_t), prod, line, price=parse_price(m.group(1)),
                             region=region, fmt=fmt))
            continue
        if _is_upper(line):
            pm = re.match(r"^(.+?)\s*\((.+)\)$", line)
            if pm:
                prod = _title(pm.group(1))
            elif re.match(r"^(LE|I|GLI|IL)\s", line):
                section, prod, region = line.title(), None, None
            else:
                region, prod = line.title(), None
    return rows



# Palmerino (YOOtheme): sections div.uk-section with an id (bollicine,
# bianchi, rosati, rossi, magnum, passiti...); items li.el-item with title
# 'Wine Cantina Producer', meta 'grapes - 2023 - 13% Vol' and price.
# Paolo: skip glasses (mescita), aperitifs and beer.
def b16_palmerino_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for sec in soup.select("div.uk-section[id]"):
        sid = sec.get("id", "")
        if re.search(r"aperitiv|mescita|birr|consigliati|orari", sid, re.I):
            continue
        h = sec.find("h2")
        section = clean_space(h.get_text(" ")) if h else sid
        for li in sec.select("li.el-item"):
            t, m, c = li.select_one(".el-title"), li.select_one(".el-meta"), li.select_one(".el-content")
            if not t or not c:
                continue
            title = clean_space(t.get_text(" "))
            meta = clean_space(m.get_text(" ")) if m else ""
            pm = re.search(r"€\s*([\d.,]+)", c.get_text(" "))
            price = parse_price(pm.group(1)) if pm else None
            if price is None:
                continue
            ym = re.search(rf"\b({YEAR})\b", title)
            t2 = clean_space(re.sub(rf"\s*\b{YEAR}\b", "", title))
            prod = None
            m1 = re.search(r"(?:\s+-)?\s+[\"“]?(?:Cantina|cantina|az\.|Az\.)\s+([^\"“”]+)[\"”]?\s*$", t2)
            m2 = re.search(r"\s+[\"“]([^\"“”]+)[\"”]\s*$", t2)
            m3 = re.search(r"\s+-\s+([A-Z][\w'’. ]+)$", t2)
            if m1:
                wine, prod = t2[:m1.start()], m1.group(1)
            elif m2:
                wine, prod = t2[:m2.start()], m2.group(1)
            elif m3 and not re.search(r"brut|dosaggio|zero|dos[eè]|riserva", m3.group(1), re.I):
                wine, prod = t2[:m3.start()], m3.group(1)
            else:
                wine = t2
            if not prod:
                hm = re.match(r"(Giulio Ferrari|Ferrari|Bollinger|Veuve Clicquot|Ruinart|Krug|Dom P[ée]rignon)\b", wine)
                if hm:
                    prod = {"Giulio Ferrari": "Ferrari"}.get(hm.group(1), hm.group(1))
            y = ym.group(1) if ym else None
            if not y:
                my = re.search(rf"(?<!occatura )\b({YEAR})\b", meta + " " + c.get_text(" "), re.I)
                y = my.group(1) if my else None
            fmt = 1500 if sid == "magnum" else _fmt(meta.replace("mL", "ml"))
            if fmt == 375:
                continue
            grapes = re.sub(r"^\s*uv[ea]\s+", "", re.split(r"\s+-\s+|\s+(?=\d)", meta)[0], flags=re.I) \
                if re.match(r"^\s*uv", meta, re.I) else None
            rows.append(_row(venue_id, section, _tidy(wine), _tidy(prod) or None, f"{title} | {meta} | {price}",
                             price=price, vintage_src=y or "", fmt=fmt, grapes=grapes))
    return rows



# All'Antenna (Squarespace): each wine is a <p> 'NAME (grapes)<br>appellation
# ’23 “Label”, Producer PROV<br>45 €' under <h2>/<strong> headings. The
# producer is the part after the last comma of line 2 (else what follows the
# vintage / label), minus the province code. Glasses skipped; duplicates
# (same wine in several sections) dropped (Paolo).
PROV_TAIL = re.compile(r"\s+(?:[A-Z]{2}|FRA|Francia|Germania|Austria|Spagna|Slovenia)\s*(?:Bio)?\s*$")


def b16_antenna_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    body = soup.select_one("article") or soup.body
    rows, seen, section, main = [], set(), "", ""
    for el in body.find_all(["h1", "h2", "h3", "p"]):
        if el.name == "h2":
            main = section = clean_space(el.get_text(" "))
            continue
        for br in el.find_all("br"):
            br.replace_with("\n")
        lines = [clean_space(x) for x in el.get_text("").split("\n") if clean_space(x)]
        if not lines:
            continue
        pm = re.fullmatch(r"(\d{1,4}(?:[.,]\d{1,2})?)\s*€", lines[-1]) if len(lines) >= 2 else None
        if not pm:
            if len(lines) == 1 and _is_upper(lines[0]) and not re.search(r"€", lines[0]):
                section = f"{main} - {lines[0]}" if main else lines[0]
                if re.search(r"PICCOLINI", lines[0]):
                    main = section = "PICCOLINI"          # half bottles to the end of the page
            continue
        if main == "PICCOLINI":
            continue
        if GLASS_RX.search(main) or GLASS_RX.search(section) or SKIP_RX.search(section):
            continue
        if re.search(r"0[,.]375|\b375\b|\b37[,.]5\b", " ".join(lines)):
            continue                                   # half bottles
        name = re.sub(r"\s*\bBio\b\s*", " ", lines[0]).strip()
        det = re.sub(r"\s*\bBio\b\s*", " ", " ".join(lines[1:-1])).strip()
        y = re.search(r"[’‘'](\d{2})\b", det) or re.search(r"[’‘'](\d{2})\b", name)
        vintage = ("20" + y.group(1)) if y and int(y.group(1)) <= 30 else ("19" + y.group(1)) if y else ""
        d2 = PROV_TAIL.sub("", det)
        if "," in d2:
            prod = d2.rsplit(",", 1)[1]
        else:
            m = list(re.finditer(r"[’‘']\d{2}\b|”|\b(?:Docg|Doc|Igt|Igp|DOCG|DOC|IGT|IGP)\b", d2))
            prod = d2[m[-1].end():] if m else ""
        prod = _tidy(PROV_TAIL.sub("", prod))
        prod = _tidy(re.sub(r"^(?:[“\"][^”\"]*[”\"]\s*|Biologic[oa]\s+|Riserva\s+\S+\s+)+", "", prod)) or None
        if prod and (len(prod.split()) > 6 or re.search(r"Metodo|Classico|Brut|Doc|Igt|\d", prod)):
            prod = None
        bare = re.sub(r"\s*\([^)]*\)", "", name)
        wine = _title(bare) if _is_upper(re.sub(r"[“\"][^”\"]*[”\"]", "", bare)) else bare
        if main.strip() == "RIESLING" and not prod:     # 'PRODUCER' / 'Label Mosel’24 Germania'
            prod = wine
            wine = "Riesling " + _tidy(re.sub(r"\s*(?:Mosel|Alto Adige|Doc|Rheingau|Germania|Austria|[’‘']\d{0,2}|BZ)\b.*$", "", det))

        label = re.search(r"[“\"]([^”\"]+)[”\"]", det)
        if label and label.group(1).lower() not in wine.lower():
            wine = f"{wine} {label.group(1)}"
        key = (wine.lower(), (prod or "").lower(), vintage)
        if key in seen:
            continue
        seen.add(key)
        gm = re.search(r"\(([^)]*)\)", name)
        rows.append(_row(venue_id, section, _tidy(wine), prod, " / ".join(lines), price=parse_price(pm.group(1)),
                         vintage_src=vintage, grapes=gm.group(1) if gm else None))
    return rows



# Alla Pesa (WordPress 'pt-food-menu' items): title (name | appellation),
# price, details 'Region. Grapes. Producer' or, for Champagne,
# 'Maison X in Village. Grapes. Soil'. Sections from the previous heading.
# Paolo: skip beer and spirits; de-alcoholised wines skipped too.
def b16_allapesa_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for it in soup.select(".pt-food-menu-item"):
        h = it.find_previous(["h2", "h3", "h4", "h5"])
        section = clean_space(h.get_text(" ")) if h else ""
        if SKIP_RX.search(section) or re.search(r"dealcohol|liqueur|grappa|beer", section, re.I):
            continue
        tw, pr = it.select_one(".title-wrap"), it.select_one(".pt-food-menu-price")
        if not tw or not pr:
            continue
        name = clean_space(tw.get_text(" "))
        price = parse_price(re.sub(r"[^\d.,]", "", pr.get_text()))
        dt = it.select_one(".pt-food-menu-details")
        det = clean_space(dt.get_text(" ")) if dt else ""
        parts = [p.strip() for p in re.split(r"\.\s+|\.$", det) if p.strip()]
        prod = None
        if parts and " in " in parts[0]:
            prod = parts[0].split(" in ")[0]
        elif len(parts) >= 3:
            prod = parts[-1]
        if prod:
            prod = _tidy(re.sub(r"\s+Winery$|^Winery\s+", "", prod))
        if price is None or re.search(r"magnum|0[,.]375|\b375\b|half", name, re.I):
            continue
        grapes = parts[1] if len(parts) >= 3 and " in " not in parts[0] else (parts[1] if len(parts) >= 2 else None)
        rows.append(_row(venue_id, section, name, prod or None, f"{name} | {det} | {price}", price=price,
                         grapes=grapes, region=parts[0] if parts and " in " not in parts[0] else None))
    return rows



def _nice(s: str) -> str:
    """Title-case a name written all (or mostly) in upper / lower case."""
    letters = [c for c in s if c.isalpha()]
    if letters and (sum(c.isupper() for c in letters) / len(letters) > 0.6 or s == s.lower()):
        return _title(s)
    return s


# Tenuta Galilei (text PDF): " 'Producer' wine 2021     38€    7€|-" under
# centred upper-case sections (BOLLE..., BIANCHI, ROSSI...) and flush-left
# regions. Bottle price kept, glass column ignored; a wine listed in two
# sections is kept once (Paolo).
GAL_LINE = re.compile(r"^\s*['‘’](?P<prod>[^'‘’]+(?:[’'][^'‘’\s][^'‘’]*)?)['’‘]\s*(?P<wine>.*?)\s{2,}"
                      r"(?P<p>\d{1,3}(?:\.\d{3})*(?:,\d{2})?)\s*€\s*(?:(?P<g>\d+(?:,\d+)?)\s*€|-)?\s*$")


def b16_galilei_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, seen, section, region = [], set(), "", None
    for line in _pdf_text(raw).splitlines():
        s = line.strip()
        if not s or re.search(r"CARTA VINI|PREZZI SONO|RICHIESTE DI|MINIMO D", s):
            continue
        if _is_upper(s) and SKIP_RX.search(s) and "€" not in s:
            break                                   # rum, whisky, grappa... to the end
        line = re.sub(r"(?i)\b(Ca|Dell|Sant|D|L)[’'](?=\s?\w)", "\\1\u02bc", line)
        m = GAL_LINE.match(line)
        if m:
            if SKIP_RX.search(section):
                continue
            wine_raw = m.group("wine")
            fmt = _fmt(wine_raw)
            if fmt in (375, 1500, 3000) and re.search(r"mezz|0[,.]375|1[.,]5\s*l|magnum|3\s*l", wine_raw, re.I):
                pass
            wine = _nice(_tidy(re.sub(r",?\s*\b\d[.,]\d\s*lt?\b|,?\s*\b0[.,]375\b", "", wine_raw)))
            wine = wine.replace("\u02bc", "’")
            prod = _nice(_tidy(m.group("prod"))).replace("\u02bc", "’")
            vint = find_vintage(wine_raw)
            key = (wine.lower(), prod.lower(), vint, fmt)
            if key in seen:
                continue
            seen.add(key)
            rows.append(_row(venue_id, section, wine, prod, s, price=parse_price(m.group("p")),
                             vintage_src=wine_raw, fmt=fmt, region=region))
            continue
        if _is_upper(s) and "€" not in s:
            if len(line) - len(line.lstrip()) >= 8:
                section, region = s.title(), None
            else:
                region = s.rstrip(":").title()
    return rows



def _unsplit(s: str) -> str:
    """pdftotext splits some words ('S PUMANTI', 'G arganega', '202 5')."""
    s = re.sub(r"\b([A-ZÀ-Ý]) (?=[A-ZÀ-Ýa-zà-ÿ]{2,})", r"\1", s)
    return re.sub(r"\b(19|20)(\d) (\d)\b", r"\1\2\3", s)


# Regio Patio (text PDF, ~800 wines): centred upper-case sections, producer
# lines 'Name (Village, PROV)' and wine lines 'Wine (grapes)   2022   35'
# (no € sign). Paolo: skip glasses; half-bottle pages ('Mezze bottiglie'),
# large formats, water and beer skipped too.
PAT_ITEM = re.compile(r"^(?P<body>.+?)\s{2,}(?P<v>s\.\s?a\.?|(?:19|20)\d{2})\s+(?P<p>\d{1,2}\.\d{3}|\d{1,3} \d{1,2}|\d{1,4})\s*$")


def b16_regiopatio_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [_unsplit(l.rstrip()) for l in _pdf_text(raw).splitlines()]
    rows, section, region, prod, skip = [], "", None, None, True
    for i, line in enumerate(lines):
        s = line.strip()
        if not s or re.fullmatch(r"\d{1,3}", s) or "....." in s:
            continue
        indent = len(line) - len(line.lstrip())
        m = PAT_ITEM.match(s)
        if m and not skip:
            body = m.group("body")
            gm = re.search(r"\(([^)]*)\)", body)
            fmt = 375 if re.search(r"0[,.]\s?375", body) else 500 if re.search(r"0[,.]\s?50?\s*ℓ", body) else 750
            wine = _tidy(re.sub(r"\s*\([^)]*\)\s*", " ", body))
            wine = _tidy(re.sub(r"\s*\b\d[,.]\s?\d+\s*ℓ", "", wine))
            if not wine:
                continue
            rows.append(_row(venue_id, section, wine, prod, s, price=parse_price(m.group("p").replace(" ", "")), fmt=fmt,
                             vintage_src=m.group("v"), region=region,
                             grapes=clean_space(gm.group(1)) if gm else None))
            continue
        if m:
            continue
        if indent >= 15 and _is_upper(s) and len(s) < 60:
            section, region, prod = s.title(), None, None
            nxt = next((l.strip() for l in lines[i + 1:i + 4] if l.strip()), "")
            skip = bool(re.search(r"calice|glass|grandi formati|acque|birr", s, re.I)) or \
                bool(re.search(r"mezze bottiglie|half bottles", nxt, re.I))
            if re.search(r"acque|birr", s, re.I):
                break
            continue
        if re.search(r"mezze bottiglie|half bottles", s, re.I):
            skip = True
            continue
        if indent < 4 and _is_upper(re.sub(r"[“”\"]", "", s)) and "(" not in s:
            region, prod = s.title(), None
            continue
        pm = re.match(r"^(?P<n>[^()]+?)\s*\((?P<t>[^)]*)\)\s*¤?\s*(?:-\s*[^()\d]*)?$", s)
        if pm and indent < 4:
            prod = clean_space(pm.group("n"))
            if re.fullmatch(r"[A-Z]{2}", pm.group("t").strip()):
                prod = prod.split(",")[0].strip()       # 'Albino Piona, Custoza (VR)'
            prod = re.sub(r"\s+-\s*$", "", prod)
    return rows



# Le Andrianelle (text PDF, untidy layout): 'Wine   Producer (PROV) style,
# notes   42' with '(grapes)' and notes on the following lines; sometimes the
# price sits on the line just below or above. Producer = text of the second
# column before '(PROV)' / ',' / a digit. Glass pages skipped (Paolo).
AND_TAIL = re.compile(r"\s{2,}(\d{1,4}(?:,\d)?)\s*$")


def b16_andrianelle_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [l.rstrip() for l in _pdf_text(raw).splitlines() if l.strip()]
    rows, section, region, glass = [], "", None, False
    used: set[int] = set()

    def is_item(l: str) -> bool:
        f = _fields(l)
        return bool(f) and f[0][0] < 3 and not f[0][1].startswith("(") and len(f) >= 2 \
            and not _is_upper(f[0][1]) and not AND_TAIL.fullmatch("  " + f[1][1])
    for i, line in enumerate(lines):
        s = line.strip()
        if re.search(r"VINI AL CALICE|BY THE GLASS", s):
            glass = True
            continue
        if re.match(r"^GRANDI FORMATI", s):
            section, region, glass = s, None, False
            continue
        hm = re.match(r"^([A-ZÀ-Ý’', ]{4,})(?:\s+([a-z ]+))?$", s)
        if hm and len(line) - len(line.lstrip()) < 3:
            if hm.group(2):
                section, region = s, None
                if not re.search(r"wines?$", s):
                    glass = False
            elif re.search(r"ALCOOL|ANALCOL|DOLCI|PASSITI|DESSERT|MEDITAZIONE", s):
                section, region = s, None
                glass = "ALCOOL" in s or "ANALCOL" in s
            else:
                region = s.title()
            continue
        if glass or not is_item(line):
            continue
        f = _fields(line)
        m = AND_TAIL.search(line)
        price = None
        if m:
            price, used_i = m.group(1), i
        else:
            for j in (i + 1, i - 1):
                if 0 <= j < len(lines) and j not in used and not is_item(lines[j]):
                    mj = AND_TAIL.search(lines[j]) or re.fullmatch(r"\s*(\d{1,4})\s*", lines[j])
                    if mj:
                        price, used_i = mj.group(1), j
                        break
        if price is None or YEAR_RX.fullmatch(price):
            continue
        used.add(used_i)
        name = f[0][1]
        if ")" in name and "(" not in name:
            continue
        col2 = f[1][1] if not AND_TAIL.fullmatch("  " + f[1][1]) else ""
        pm = re.match(r"^(.+?)\s*\((?:[A-Z]{2}|[^)]*)\)", col2)
        prod = pm.group(1) if pm else re.split(r",|\s+\d|\s+(?:Affinat|Cuvée di|Breve|Pas Dos|Extra|Brut)", col2)[0]
        # wrapped name ('Sancerre Blanc -' / 'Le mont damnes')
        if name.endswith("-") and i + 1 < len(lines):
            nf = _fields(lines[i + 1])
            if nf and nf[0][0] < 3 and not nf[0][1].startswith("("):
                name = name + " " + nf[0][1]
        rows.append(_row(venue_id, section, _tidy(name), _tidy(prod) or None, s, price=parse_price(price),
                         region=region, fmt=1500 if section.startswith("GRANDI FORMATI") else None))
    return rows



# Borgo Antico – Villa Quaranta (text PDF, ~1,500 bottles): 'PRODUCER  “Label”
# Appellation  [vintage | 1,5 lt-2020 | 750 ml - 2016]  € 45', the producer
# column empty for the next wines of the same house; grapes and % lines below
# are ignored, a wrapped name is joined when it ends with 'della', 'di'...
VQ_PRICE = re.compile(r"€\s*(\d{1,2}\.\d{3}|\d{1,5})\s*$")
VQ_CONNECT = re.compile(r"\b(?:della|delle|dei|del|di|de|d’|e|la|le|il|du|des)$|[-–,]$", re.I)


def b16_villaquaranta_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Each wine is a block closed by its '12,50%' line: name line(s), then the
    grapes line; the price(s) '[vintage | 1,5 lt-2020]  € 45' sit on any line
    of the block (one row per price). The producer is the upper-case first
    column, carried to the next blocks until a new one appears."""
    out: list[WineRow] = []
    section, region, prod = "", None, None
    block: list[tuple[str, list]] = []          # (text without price part, [(extra, price)])
    for line in _pdf_text(raw).splitlines():
        line = line.rstrip()
        s = line.strip()
        if not s or re.fullmatch(r"\d{1,3}", s):
            continue
        indent = len(line) - len(line.lstrip())
        m = VQ_PRICE.search(line)
        body = line[:m.start()] if m else line
        f = _fields(body)
        if f and f[0][0] < 15 and _is_upper(f[0][1]) and (len(f) >= 2 or m):
            prod = _nice(f[0][1])
            f = f[1:]
        elif f and f[0][0] < 3 and not m:
            block = []
            if len(f) == 1 and _is_upper(s) and len(s) < 60 and not re.search(r"[“”\"%]", s):
                if not re.search(r"SPARKLING|WHITE|RED WINES|ROSE WINES|SWEET|DESSERT WINES", s):
                    section = s.title()
                continue
            if indent < 3 and len(s) < 45 and not s.endswith(".") and not _is_upper(s):
                region = s
            continue
        if not m and indent > 15 and _is_upper(s) and len(s) < 60 and not re.search(r"[“”\"%]", s) \
                and not re.fullmatch(r"(?:DOCG?|IGT|IGP|AOC|AOP)", s):
            if not re.search(r"SPARKLING|WHITE|RED WINES|ROSE WINES|SWEET|DESSERT WINES", s):
                section = s.title()
            block = []
            continue
        extra = ""
        if m and len(f) == 1 and re.fullmatch(rf"(?:{YEAR}|\d[,.]?\d*\s*(?:lt|l|ml))(?:\s*-\s*{YEAR})?", f[0][1]):
            extra, f = f[0][1], []
        elif len(f) >= 2 and re.search(rf"{YEAR}|\b\d[,.]?\d*\s*(?:lt|l|ml)\b", f[-1][1]) and len(f[-1][1]) < 20:
            extra = f[-1][1]
            f = f[:-1]
        text = " ".join(t for _, t in f)
        pc = re.search(r"\s*\b\d{1,2}(?:[.,]\d{1,2})?\s*%\s*$", text)
        if pc and pc.start() > 0:                     # 'grapes   15,00%' on one line
            block.append((text[:pc.start()], [(extra, parse_price(m.group(1)))] if m else []))
            text, m, extra = text[pc.start():].strip(), None, ""
        if re.fullmatch(r"\d{1,2}(?:[.,]\d{1,2})?\s*%", text.strip()):
            prices = [p for _, ps in block for p in ps] + ([(extra, parse_price(m.group(1)))] if m else [])
            texts = [t for t, _ in block if t]
            name_lines = texts[:-1] if len(texts) >= 2 else texts
            name = _tidy(re.sub(rf"\s*\b{YEAR}\b\s*$", "", " ".join(name_lines)))
            grapes = texts[-1] if len(texts) >= 2 else None
            for ex, price in prices:
                if price is None or not name or SKIP_RX.search(section):
                    continue
                fmt = _fmt(ex.replace("lt", "l")) if re.search(r"lt|ml|\bl\b", ex) else 750
                if fmt == 375:
                    continue
                ym = YEAR_RX.search(ex) or YEAR_RX.search(" ".join(name_lines))
                out.append(_row(venue_id, section, name, prod, f"{prod} | {name} | {ex} | {price}", price=price,
                                vintage_src=ym.group(0) if ym else "", fmt=fmt, region=region, grapes=grapes))
            block = []
            continue
        block.append((text, [(extra, parse_price(m.group(1)))] if m else []))
    return out



# La Chiusina (text PDF): two lines per wine, 'PRODUCER   WINE NAME  [NEW] ◎'
# then 'Village - Province   grapes   [style]   price'. 'VINI ...' lines are
# sections, lines ending with '€' are regions. No glass list in the PDF.
def b16_chiusina_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, region = [], "", None
    lines: list[str] = []
    page_sec: list[str] = []
    sec_rx = re.compile(r"^(VINI|CHAMPAGNE|BOLLICINE|SPUMANTI|PASSITI|DOLCI|ROSATI|I VINI)\b[^\d€]*?(?:\s+\.\d+)?\s*$")
    for page in _pdf_text(raw).split("\f"):
        pl = [_unsplit(l.rstrip()) for l in page.splitlines() if l.strip()]
        lab = next((sec_rx.match(l.strip()) for l in pl if sec_rx.match(l.strip())), None)
        label = re.sub(r"\s+\.\d+$", "", lab.group(0)).strip().title() if lab else None
        lines += pl
        page_sec += [label] * len(pl)
    for i, line in enumerate(lines):
        s = line.strip()
        if page_sec[i]:
            section = page_sec[i]
        if sec_rx.match(s):
            continue
        if re.search(r"€\s*$", s) and len(_fields(line)) <= 2:
            region = _tidy(s.rstrip("€ ")).title()
            continue
        f = _fields(line)
        if len(f) < 2 or f[0][0] > 2 or not _is_upper(f[0][1]) or re.search(r"\d+\s*$", s):
            continue
        if i + 1 >= len(lines):
            break
        g = _fields(lines[i + 1])
        pm = re.fullmatch(r"(\d{1,4})", g[-1][1]) if g else None
        if not pm or len(g) < 2:
            continue
        prod = _nice(f[0][1].replace("★", "").strip())
        wine = " ".join(t for _, t in f[1:] if not re.fullmatch(r"\[ ?NEW ?\]|◎|★", t))
        wine = _nice(_tidy(re.sub(r"\[ ?NEW ?\]|◎|★", "", wine)))
        style = g[2][1] if len(g) >= 4 else ""
        if style and re.search(r"brut|nature|zero|dos", style, re.I):
            wine = f"{wine} {style}"
        if int(pm.group(1)) < 10:
            continue
        rows.append(_row(venue_id, section, wine, prod, s + " / " + lines[i + 1].strip(),
                         price=parse_price(pm.group(1)), region=region, grapes=g[1][1]))
    return rows



def _caps_words(s: str) -> str:
    """'SAN LEONARDO Dolomiti IGT' -> 'San Leonardo Dolomiti IGT'."""
    keep = {"DOC", "DOCG", "IGT", "IGP", "AOC", "AOP", "DO", "VSQ", "MAGNUM", "II", "III", "IV", "XV"}
    return " ".join(w if w in keep or not (len(w) > 1 and w.isupper()) else _title(w) for w in s.split())


# Rifugio Averau (text PDF): 'LABEL Appellation   Producer   2017   197,00'
# (+ extra '  2020   450,00' lines for other vintages), then grapes / scents /
# ageing lines. Paolo: skip glasses, spirits, half bottles and magnums
# ('ALTRI FORMATI', 'MEZZE BOTTIGLIE...', 'MAGNUM ...' headings and
# 0,375 / MAGNUM in the name).
AV_PRICE = re.compile(r"^\d{1,3}(?:\.\d{3})*,\d{2}$")


def b16_averau_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, seen, section, skip, last, main = [], set(), "", False, None, ""
    for line in _pdf_text(raw).splitlines():
        s = line.strip()
        if not s:
            continue
        f = _fields(line)
        if len(f) == 1 and _is_upper(s) and len(line) - len(line.lstrip()) > 20:
            if re.match(r"^(VINI |CHAMPAGNE|TRENTO|FRANCIACORTA|ALTRI METODI|PROSECCO|BIANCHI|ROSSI|ROS[ÈÉ]|DOLCE)", s):
                main = section = s.title()
            else:
                section = f"{main} - {s.title()}" if main else s.title()
            skip = bool(re.search(r"MEZZE|MAGNUM|ALTRI FORMATI|CALIC|DISTILL|GRAPP", s))
            last = None
            continue
        if not f or not AV_PRICE.match(f[-1][1]):
            if not (f and f[0][0] < 3 and re.match(r"(Uvaggi|Profumi)", f[0][1])):
                pass
            continue
        price = parse_price(f[-1][1])
        body = f[:-1]
        if body and body[0][0] < 3 and not re.match(r"(Uvaggi|Profumi)", body[0][1]):
            vi = next((k for k, (x, t) in enumerate(body) if VINT_F.match(t)), None)
            vint = body[vi][1] if vi is not None else ""
            texts = [t for k, (x, t) in enumerate(body) if k != vi]
            name, prod = texts[0], (texts[1] if len(texts) > 1 else None)
            last = (name, prod)
        elif last and any(VINT_F.match(t) for _, t in body):
            name, prod = last
            vint = next(t for _, t in body if VINT_F.match(t))
        else:
            continue
        if skip or SKIP_RX.search(section) or re.search(r"0[,.]375|\b375\b|MAGNUM|1[,.]5", name, re.I):
            continue
        wine = _caps_words(_tidy(name))
        key = (wine.lower(), (prod or "").lower(), vint)
        if key in seen:
            continue
        seen.add(key)
        rows.append(_row(venue_id, section, wine, _tidy(prod) or None, s, price=price,
                         vintage_src=vint if YEAR_RX.search(vint) else ""))
    return rows



# I Tigli (text PDF, natural wines): section / region lines, producer lines
# 'Producer - Village (Prov)', wines 'Label, 2022 (grapes)   40 euro'.
# Paolo: skip beer.
TIG_ITEM = re.compile(r"^(?P<body>.+?)\s{2,}(?P<p>\d{1,4}(?:[.,]\d{1,2})?)\s*(?:euro|€)\s*$", re.I)


def b16_tigli_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, region, prod, stop = [], "", None, None, False
    for line in _pdf_text(raw).splitlines():
        s = line.strip()
        if not s:
            continue
        m = TIG_ITEM.match(s)
        if m:
            if stop or prod is None or GLASS_RX.search(section) or SKIP_RX.search(section):
                continue
            body = m.group("body")
            gm = re.search(r"\(([^)]*)\)\s*$", body)
            name = body[:gm.start()] if gm else body
            body2 = re.sub(r"\s*\b0[,.](\d{3})\s*cl\b", r" \1 ml", body)       # '0,500cl'
            gm = re.search(r"\(([^)]*)\)", body2)
            name = re.sub(r"\s*\([^)]*\)", "", body2)
            fmt = 1500 if re.search(r"magnum", name, re.I) else _fmt(name)
            if fmt == 375:
                continue
            wine = _tidy(re.sub(rf",?\s*\b{YEAR}(?:\s*-\s*{YEAR})?\b|\bmagnum\b|\b\d{{3}} ml\b", "", name, flags=re.I))
            rows.append(_row(venue_id, section, wine or name, prod, s, price=parse_price(m.group("p")),
                             vintage_src=name, fmt=fmt, region=region,
                             grapes=gm.group(1) if gm else None))
            continue
        if re.search(r"\s-\s.*\([A-Za-z]{2}\)\s*$", s) or re.search(r"\s[-–]\s", s) and len(s) < 70 and "euro" not in s:
            prod = _tidy(re.split(r"\s[-–]\s", s)[0])
            continue
        if re.search(r"birr|beer", s, re.I) and len(s) < 40:
            section, stop = s, True
            continue
        if len(s) < 40:
            if re.match(r"^(Vini|Bollicine|Champagne|Rifermentati|Spumanti|Rosati|Orange|Macerati|Dolci|Passiti|Bianchi|Rossi|Grandi)", s, re.I):
                section, region, prod, stop = s, None, None, False
            else:
                region, prod = s, None
    return rows



# Corte Villa Rossi (text PDF): centred headings (Bollicine / Bianchi / Rossi /
# Vini dolci, then the country), upper-case region lines ('VENETO Metodo
# Classico'), producer lines, wine lines 'Label DOC – 2019   45' and a grapes
# 'alc. 13%' line under each. Where no producer line is given (French
# sparkling pages) the producer stays empty. Paolo: skip the glass page and the
# Coravin selection.
CVR_PRICE = re.compile(r"^(?P<body>.+?)\s+(?P<p>\d{2,4})$")


def b16_villarossi_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [l.rstrip() for l in _pdf_text(raw).splitlines() if l.strip()]
    clean = [re.sub(r"\s+i(?=\s)", " ", l + " ").rstrip() for l in lines]
    rows, main, country, region, prod, glass = [], "", "", None, None, False
    for i, line in enumerate(clean):
        s = line.strip()
        indent = len(line) - len(line.lstrip())
        if re.search(r"calice|coravin", s, re.I):
            glass = True
            continue
        if indent >= 15:
            if re.fullmatch(r"[A-ZÀ-Ý ]+", s):
                country = s.title()
            elif s != "-":
                main, country = s, ""
            glass, region, prod = False, None, None
            continue
        if glass or re.search(r"\balc\.|^Methode|^Metodo", s):
            continue
        m = CVR_PRICE.match(s)
        if m and not re.fullmatch(YEAR, m.group("p")):
            body = clean_space(m.group("body"))
            ym = re.search(rf"\b({YEAR})\b", body)
            fmt = 1500 if re.search(r"magnum", body, re.I) else _fmt(body)
            if fmt == 375:
                continue
            wine = _tidy(re.sub(rf"\s*–\s*{YEAR}\s*$|\s*\b{YEAR}\b|\bmagnum\b", "", body, flags=re.I))
            wine = _tidy(re.sub(r"\s*–\s*$", "", wine))
            if not wine and i:                          # 'Long name – Extra Brut' / '2016   150'
                wine = _tidy(re.sub(r"\s*–\s*", " ", clean[i - 1].strip()))
            if not wine:
                continue
            sec = f"{main} - {country}".strip(" -")
            rows.append(_row(venue_id, sec, wine, prod, s, price=parse_price(m.group("p")),
                             vintage_src=ym.group(1) if ym else "", fmt=fmt, region=region))
            continue
        w0 = s.split()[0]
        if len(w0) > 2 and w0.isupper() and not re.search(r"\d", s):
            region, prod = s, None
            continue
        nxt = clean[i + 1].strip() if i + 1 < len(clean) else ""
        prv = clean[i - 1].strip() if i else ""
        if CVR_PRICE.match(prv) and not re.fullmatch(YEAR, CVR_PRICE.match(prv).group("p")):
            continue                                   # grapes line of the previous wine
        if re.match(r"^(Champagne|Cr[ée]mant|Borgogna|Bourgogne|Loira|Loire|Jura|Alsa|Bordeaux|Rh[oô]ne)\b", s):
            region, prod = s, None
            continue
        if len(s) < 50 and CVR_PRICE.match(nxt) and not re.search(r"\d", s):
            prod = s
            continue
        if len(s) < 40 and not re.search(r"\d", s) and not CVR_PRICE.match(nxt):
            region, prod = s, None
    return rows




# Milleluci (text PDF): 'Wine [grapes]   2018   Zone - Region   45.00', the
# producer on the next line. Section headings use an unreadable font (no
# colour sections). Beer and alcohol-free drinks skipped.
MIL_PRICE = re.compile(r"\s(\d{1,4}\.\d{2})\s*$")


def b16_milleluci_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [l.rstrip() for l in _pdf_text(raw).splitlines() if l.strip()]
    rows = []
    for i, line in enumerate(lines):
        m = MIL_PRICE.search(line)
        if not m:
            continue
        f = _fields(line[:m.start()])
        if not f or f[0][0] > 3:
            continue
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        ctx = line + " " + nxt
        if re.search(r"birr|beer|analcol|alc\.\s?0|IPA\b|lager|\bale\b", ctx, re.I) or SKIP_RX.search(f[0][1]):
            continue
        vi = next((k for k, (x, t) in enumerate(f) if re.fullmatch(rf"(?:.*\s)?{YEAR}", t) and k > 0), None)
        vint = ""
        if vi is not None:
            ym = YEAR_RX.search(f[vi][1])
            vint = ym.group(0)
            rest = YEAR_RX.sub("", f[vi][1]).strip()
            name_f = [t for _, t in f[:vi]] + ([rest] if rest and not re.search(r"degor|sbocc", rest, re.I) else [])
            zone = " ".join(t for _, t in f[vi + 1:])
        else:
            name_f = [t for _, t in f[:-1]] if len(f) > 1 else [f[0][1]]
            zone = f[-1][1] if len(f) > 1 else ""
        name = _tidy(re.sub(r"(?i)\bdeg[oa]r\w*\b|\bsboccatura\b", "", " ".join(name_f)))
        if not vint:
            ym = YEAR_RX.search(name)
            vint = ym.group(0) if ym else ""
        nf = _fields(nxt)
        prod = None
        if nf and nf[0][0] < 3 and not MIL_PRICE.search(nxt):
            prod = _tidy(nf[0][1])
            if re.match(r"^\d+\s?%|^(?:Pinot|Chardonnay|Merlot|Cabernet)\b", prod):
                prod = None
            elif prod:
                prod = re.sub(r"^Società Agricola\s+", "", prod)
                prod = _nice(prod) if prod.isupper() else prod
        price = parse_price(m.group(1).replace(".", ","))
        if price is None or price < 8:
            continue
        fmt = 1500 if re.search(r"magnum", ctx, re.I) else 750
        fm = re.search(r"\b0[.,](\d{3})\b", nxt)
        if fm:
            fmt = int(fm.group(1))
            if prod:
                prod = _tidy(prod.replace(fm.group(0), "")) or None
        rows.append(_row(venue_id, "", name, prod, line.strip() + " / " + nxt.strip(), price=price,
                         vintage_src=vint, fmt=fmt, region=_tidy(zone) or None))
    return rows



# Pennar (text PDF, table 'code | wine | Producer - % vol - grapes | REGION |
# price €'): cells wrap and pdftotext puts the row's code/price line in the
# middle, so every other line goes to the nearest code line of the page. The
# producer is the text before ' - ' in the cell holding '% vol'. Sections from
# the code prefix (BOL, CHA, BIA, ROSA, ROS).
PEN_CODE = re.compile(r"^\s*(BOL|CHA|BIA|ROSA|ROS|DOL|PAS)(\d+)\b")
PEN_SECTION = {"BOL": "Bollicine", "CHA": "Champagne", "BIA": "Bianchi", "ROSA": "Rosati", "ROS": "Rossi",
               "DOL": "Dolci", "PAS": "Passiti"}


def b16_pennar_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for page in _pdf_text(raw).split("\f"):
        lines = [l.rstrip() for l in page.splitlines()]
        anchors = [i for i, l in enumerate(lines) if PEN_CODE.match(l) and re.search(r"€\s*$", l)]
        if not anchors:
            continue
        groups: dict[int, list[int]] = {a: [] for a in anchors}
        for i, l in enumerate(lines):
            if not l.strip() or re.search(r"Pagina \d+ di|Carta Vini Ristorante", l):
                continue
            if i in groups:
                continue
            a = min(anchors, key=lambda a: (abs(a - i), -a))
            if abs(a - i) <= 2 and _is_upper(l.strip()) and len(_fields(l)) == 1 and _fields(l)[0][0] < 3:
                continue                                       # a heading
            if abs(a - i) <= 2:
                groups[a].append(i)
        for a in anchors:
            idx = sorted(groups[a] + [a])
            code = PEN_CODE.match(lines[a])
            pm = re.search(r"(\d{1,3}(?:\.\d{3})*,\d{2})\s*€\s*$", lines[a])
            if not pm:
                continue
            # producer cell
            px, prod = None, None
            for i in idx:
                for x, t in _fields(lines[i][:pm.start()] if i == a else lines[i]):
                    if re.search(r"\s-\s.*(?:%|vol)", t) or re.search(r"\s-\s*\d+[,.]?\d*\s*%", t):
                        px, prod = x, t.split(" - ")[0].strip()
                        break
                if px is not None:
                    break
            if px is None:
                continue
            name_parts = []
            for i in idx:
                l = lines[i][:pm.start()] if i == a else lines[i]
                for x, t in _fields(l):
                    if i == a and x <= code.end():
                        t = t[len(code.group(0).strip()):].strip() if t.startswith(code.group(0).strip()) else t
                        if not t:
                            continue
                    if x < px - 2 and not PEN_CODE.match(t):
                        name_parts.append(t)
            name = _tidy(" ".join(name_parts))
            if not name:
                continue
            fmt = 1500 if re.search(r"magnum", name, re.I) else 375 if re.search(r"0[,.]375|mezza", name, re.I) \
                else (_fmt(name) or 750)
            if fmt == 375:
                continue
            name = _tidy(re.sub(r"\(\s*magnum\s*\)|\bmagnum\b|\(\s*\d+\s*cl\s*\)", "", name, flags=re.I))
            rows.append(_row(venue_id, PEN_SECTION.get(code.group(1), ""), name, _tidy(prod) or None,
                             " / ".join(lines[i].strip() for i in idx), price=parse_price(pm.group(1)), fmt=fmt))
    return rows



# La Locanda, Asiago (text PDF, A3 spreads of two A4 pages): each half is
# read on its own (crop), then 'Wine   Producer   [year]   € 22' rows with
# the grapes line below; lower-case headings (bollicine, bianchi...) are
# sections, upper-case ones regions. Paolo: skip glasses, beer and spirits.
LOC_ROW = re.compile(r"^(?P<name>\S.*?)\s{2,}(?P<prod>\S.*?)(?:\s{2,}(?P<y>" + YEAR + r"|s\.?a\.?))?\s{2,}€\s*(?P<p>\d{1,4}(?:,\d{2})?)\s*$")


def b16_locanda_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for pg in range(1, 40):
        full = _pdf_text(raw, first=pg, last=pg)
        if not full.strip():
            if pg > 2:
                break
            continue
        for x in (0, 595):
            text = _pdf_text(raw, first=pg, last=pg, crop=(x, 0, 596, 842))
            section, region, skip = "", None, False
            for line in text.splitlines():
                s = line.strip()
                if not s:
                    continue
                if re.search(r"AL CALICE|BIRR|DISTILLAT|GRAPP|AMARI|LIQUOR|ANALCOL", s, re.I) and "€" not in s:
                    skip = True
                    section = s
                    continue
                m = LOC_ROW.match(s)
                if m:
                    if skip or re.search(r"\bvol\b|%", s):
                        continue
                    fmt = 1500 if re.search(r"magnum|1,5\s*l", section + " " + s, re.I) else 750
                    prod, yr = m.group("prod"), m.group("y") or ""
                    ym = re.search(rf"\s({YEAR})$", prod)
                    if ym and not yr:
                        prod, yr = prod[:ym.start()], ym.group(1)
                    rows.append(_row(venue_id, section, _tidy(m.group("name")), _tidy(prod), s,
                                     price=parse_price(m.group("p")), vintage_src=yr,
                                     region=region, fmt=fmt))
                    continue
                if s in ("VINO", "CANTINA", "ANNO", "BOTT.") or re.match(r"^VINO\s+CANTINA", s) or "www." in s:
                    continue
                if re.fullmatch(r"[a-zà-ù' ]{4,40}", s):
                    section, skip = s, False
                elif re.fullmatch(r"[A-ZÀ-Ý’' –-]{4,40}", s) and not re.search(r"VINI IN BOTTIGLIA", s):
                    if re.match(r"^(MAGNUM|VINI )", s):
                        section, skip = s, False
                    else:
                        region = s.title()
    return rows



def _bbox_columns(raw: bytes, split: float) -> list[tuple[int, list[str]]]:
    """Words of each page from 'pdftotext -bbox', put in a left and a right
    column by their centre and joined back into lines -> [(page, lines)]."""
    import html
    import subprocess
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        out = subprocess.run(["pdftotext", "-bbox", f.name, "-"], capture_output=True, timeout=120).stdout
    out = out.decode("utf-8", "replace")
    res = []
    for pno, page in enumerate(out.split("<page ")[1:], 1):
        cols: dict[int, dict[int, list[tuple[float, str]]]] = {0: {}, 1: {}}
        for m in re.finditer(r'xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">([^<]*)<', page):
            x0, y0, x1, y1 = map(float, m.groups()[:4])
            c = 0 if (x0 + x1) / 2 < split else 1
            y = round(y1 / 3)
            cols[c].setdefault(y, []).append((x0, html.unescape(m.group(5))))
        for c in (0, 1):
            lines = [" ".join(t for _, t in sorted(ws)) for _, ws in sorted(cols[c].items())]
            res.append((pno, lines))
    return res


# Rifugio Campomuletto (text PDF, two cards per row): card = upper-case name
# line(s), producer, 'Uve: ...', style line, '€ 37' (or '€ 50 / € 100
# magnum'). Region lines in title case ('Trentino - Alto Adige'), section
# heading at the foot of the page (BOLLICINE, BIANCHI...). Paolo: skip the
# glass page and magnums.
def b16_campomuletto_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    sec_rx = re.compile(r"^(BOLLICINE|BIANCHI|ROSSI|ROSATI|ROS[ÈÉ]|DOLCI|PASSITI|VINI .+|CHAMPAGNE|BENVENUTI|AL CALICE)$")
    pages: dict[int, list[list[str]]] = {}
    for pno, lines in _bbox_columns(raw, 218):
        pages.setdefault(pno, []).append(lines)
    for pno, halves in sorted(pages.items()):
        allines = [l for h in halves for l in h]
        if any(re.fullmatch(r"(?i)al calice", l.strip()) for l in allines):
            continue
        heads = [l.strip() for l in allines if sec_rx.match(l.strip()) and l.strip() != "BENVENUTI"]
        section = heads[-1].title() if heads else ""
        for lines in halves:
            region, name, prod, grapes, raw_l = None, [], None, None, []
            for l in lines:
                s = l.strip()
                if not s or sec_rx.match(s):
                    continue
                pm = re.match(r"^€\s*(\d{1,4}(?:[.,]\d{1,2})?)", s)
                if pm:
                    if name and prod:
                        wine = _caps_words(_tidy(" ".join(name)))
                        if not re.search(r"magnum|0[,.]375|\b375\b", wine, re.I):
                            rows.append(_row(venue_id, section, wine, prod, " / ".join(raw_l + [s]),
                                             price=parse_price(pm.group(1).replace(".", ",")),
                                             vintage_src=wine, region=region, grapes=grapes))
                    name, prod, grapes, raw_l = [], None, None, []
                    continue
                raw_l.append(s)
                if _is_upper(s) and prod is None:
                    name.append(s)
                elif s.startswith("Uve:"):
                    grapes = s[4:].strip()
                elif name and prod is None:
                    prod = _tidy(s)
                elif not name:
                    region, raw_l = s, []
    return rows



# Miky's Grill (text PDF, undated): 'Wine name   Producer   € 22,00' with the
# name wrapping onto the next line, or the producer/price line printed first
# and the name after it. Grape headings ('Pinot Grigio') are told apart by the
# next row's name starting with them. Paolo: skip glasses.
MIK_ROW = re.compile(r"^(?:(?P<name>\S.*?)\s{2,})?(?P<prod>\S.*?)\s{2,}€\s*(?P<p>\d{1,4},\d{2})\s*$")


MIK_GRAPES = set("""schiava sangiovese aglianico primitivo nebbiolo merlot cabernet franc sauvignon syrah frappato
cannonau lagrein teroldego lambrusco supertuscans petit rouge pinot nero bianco grigio riesling chardonnay garganega
kerner müller thurgau gewürztraminer nero d'avola corvina corvinone rondinella refosco barbera dolcetto montepulciano
grillo fiano falanghina vermentino ribolla gialla friulano glera durella moscato manzoni blauburgunder zweigelt
traminer sylvaner veltliner malvasia marzemino raboso carmenère carmenere tempranillo grenache malbec negroamaro""".split())


def b16_mikys_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [l for l in _pdf_text(raw).splitlines() if l.strip()]
    items, main, sub, skip = [], "", "", False
    for i, line in enumerate(lines):
        s = line.strip()
        if re.fullmatch(r"\d{1,2}", s) or re.search(r"Lista Vini|Et Vinum", s):
            continue
        m = MIK_ROW.match(s)
        if m:
            name = m.group("name") or ""
            lead = len(line) - len(line.lstrip())
            if not name and lead < 10:          # one wide field: name and producer not split
                name = ""
            items.append({"name": name, "prod": m.group("prod"), "p": m.group("p"), "sec": main, "sub": sub,
                          "skip": skip, "wraps": 0, "raw": s, "empty": not name})
            continue
        nxt = next((MIK_ROW.match(l.strip()) for l in lines[i + 1:i + 2]), None)
        if re.search(r"by glass|al calice", s, re.I):
            skip = True
            continue
        if re.match(r"^(Bollicine|Vini |Calic|Al calice|Distillat|Grapp|Birr|Dolci|Passiti|Ros[ée]|Mezze)", s, re.I) and len(s) < 40:
            main, sub, skip = s, "", bool(re.search(r"calic|distill|grapp|birr|mezz", s, re.I))
            continue
        words = [w for w in re.split(r"[\s/-]+", s.lower()) if w]
        if (nxt and nxt.group("name") and nxt.group("name").lower().startswith(s.lower())) or \
                (len(words) <= 5 and all(w in MIK_GRAPES for w in words)):
            sub = s
            continue
        last = items[-1] if items else None
        if last and (last["empty"] or last["wraps"] < 1) and last["wraps"] < 2:
            last["name"] = (last["name"] + " " + s).strip()
            last["wraps"] += 1
            continue
        if len(s) < 40:
            sub = s
    rows = []
    for it in items:
        if it["skip"] or not it["name"] or GLASS_RX.search(it["sec"]):
            continue
        wine = _tidy(it["name"])
        fmt = 1500 if re.search(r"magnum", wine + it["sec"], re.I) else 375 if re.search(r"0[,.]375|mezz", wine + it["sec"], re.I) else 750
        rows.append(_row(venue_id, f"{it['sec']} - {it['sub']}".strip(" -"), wine, _tidy(it["prod"]), it["raw"],
                         price=parse_price(it["p"]), vintage_src=wine, fmt=fmt))
    return rows


REGION_IMPORTERS = {
    "b16_qarta": b16_qarta,
    "b16_lagazuoi_pdf": b16_lagazuoi_pdf,
    "b16_costadoro_pdf": b16_costadoro_pdf,
    "b16_scoiattoli_pdf": b16_scoiattoli_pdf,
    "b16_alvera_html": b16_alvera_html,
    "b16_lavoi_html": b16_lavoi_html,
    "b16_enoteca_valpolicella": b16_enoteca_valpolicella,
    "b16_lerasole_html": b16_lerasole_html,
    "b16_convivio_html": b16_convivio_html,
    "b16_palmerino_html": b16_palmerino_html,
    "b16_antenna_html": b16_antenna_html,
    "b16_allapesa_html": b16_allapesa_html,
    "b16_galilei_pdf": b16_galilei_pdf,
    "b16_regiopatio_pdf": b16_regiopatio_pdf,
    "b16_andrianelle_pdf": b16_andrianelle_pdf,
    "b16_villaquaranta_pdf": b16_villaquaranta_pdf,
    "b16_chiusina_pdf": b16_chiusina_pdf,
    "b16_averau_pdf": b16_averau_pdf,
    "b16_tigli_pdf": b16_tigli_pdf,
    "b16_villarossi_pdf": b16_villarossi_pdf,
    "b16_milleluci_pdf": b16_milleluci_pdf,
    "b16_pennar_pdf": b16_pennar_pdf,
    "b16_locanda_pdf": b16_locanda_pdf,
    "b16_campomuletto_pdf": b16_campomuletto_pdf,
    "b16_mikys_pdf": b16_mikys_pdf,
}
REGION_FETCHERS: dict = {}
