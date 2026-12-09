"""One importer per source format. Each takes raw bytes and returns WineRows.

Importers are deterministic parsers (no LLM). Where a format is structured
(HTML menu blocks, Excel-exported PDF) this is cheaper and more precise than
an LLM; the LLM step is kept for messy free-form PDFs (see README).
"""
from __future__ import annotations

import re
import subprocess
import tempfile

from bs4 import BeautifulSoup

from .model import WineRow
from .textutil import clean_space, find_format, find_vintage, parse_price


def _soup(raw: bytes) -> BeautifulSoup:
    return BeautifulSoup(raw.decode("utf-8", errors="replace"), "lxml")


# --------------------------------------------------------------------------
# Squarespace menu block (Cuvée). Generic: works on any Squarespace "Menu".
# Title is usually  'Denomination "Label", Producer'.
# --------------------------------------------------------------------------
def squarespace_menu(venue_id: str, raw: bytes) -> list[WineRow]:
    s = _soup(raw)
    rows: list[WineRow] = []
    for panel in s.select(".menu[aria-label]"):
        section = clean_space(panel["aria-label"])
        for sec in panel.select(".menu-section"):
            title_el = sec.select_one(".menu-section-title")
            region = clean_space(title_el.get_text()) if title_el else None
            for item in sec.select(".menu-item"):
                t = item.select_one(".menu-item-title")
                if not t:
                    continue
                title = clean_space(t.get_text())
                d = item.select_one(".menu-item-description")
                desc = clean_space(d.get_text()) if d else ""
                p = item.select_one(".menu-item-price-bottom") or item.select_one(".menu-item-price-top")
                price = parse_price(p.get_text()) if p else None
                wine, producer = _split_last_comma(title)
                flags = []
                if producer is None:
                    flags.append("producer_missing")
                if price is None:
                    flags.append("price_missing")
                rows.append(WineRow(
                    venue_id=venue_id, section=section, region=region,
                    wine=wine, producer=producer,
                    vintage=find_vintage(title),
                    format_ml=find_format(title + " " + desc),
                    price_bottle=price,
                    grapes=_grapes_from_desc(desc),
                    raw=f"{title} | {desc} | {p.get_text(strip=True) if p else ''}",
                    flags=flags,
                ))
    return rows


def _split_last_comma(title: str) -> tuple[str, str | None]:
    # Producer is after the last comma that is outside quotes.
    depth, idx = 0, -1
    for i, ch in enumerate(title):
        if ch in "\"“”«»":
            depth ^= 1
        elif ch == "," and depth == 0:
            idx = i
    if idx == -1:
        return title, None
    return clean_space(title[:idx]), clean_space(title[idx + 1:]) or None


def _grapes_from_desc(desc: str) -> str | None:
    parts = [p.strip() for p in desc.split(" - ")]
    return parts[1] if len(parts) > 1 else None


# --------------------------------------------------------------------------
# Veritas: custom Next.js page. Sections are <div id=...><h2>; items have
# name (h2 bold), producer "(place)" (h2), grapes (h4), price (p).
# --------------------------------------------------------------------------
VERITAS_SKIP = {"vini al calice"}


def veritas(venue_id: str, raw: bytes) -> list[WineRow]:
    s = _soup(raw)
    rows: list[WineRow] = []
    for block in s.select("div[id]"):
        h = block.find("h2", recursive=False)
        if not h:
            continue
        section = clean_space(h.get_text())
        if section.lower() in VERITAS_SKIP:
            continue
        sub = None
        for el in block.descendants:
            if getattr(el, "name", None) == "h3":
                sub = clean_space(el.get_text())
            if getattr(el, "name", None) != "div" or "justify-between" not in (el.get("class") or []):
                continue
            if "flex-raw" not in el.get("class"):
                continue
            texts = [clean_space(x.get_text()) for x in el.find_all(["h2", "h4"])]
            price_el = el.find("p")
            if not texts or not price_el:
                continue
            name = texts[0]
            producer_full = texts[1] if len(texts) > 1 else None
            producer = re.sub(r"\s*\(.*$", "", producer_full).strip() if producer_full else None
            grapes = texts[2] if len(texts) > 2 else None
            price = parse_price(price_el.get_text())
            fmt = 375 if "mezze" in section.lower() else find_format(name)
            rows.append(WineRow(
                venue_id=venue_id, section=section, region=sub,
                wine=name, producer=producer, vintage=find_vintage(name),
                format_ml=fmt, price_bottle=price, grapes=grapes,
                raw=" | ".join(texts + [price_el.get_text(strip=True)]),
                flags=[] if price is not None else ["price_missing"],
            ))
    return rows


# --------------------------------------------------------------------------
# Vinodromo: text PDF exported from Excel. pdftotext -layout keeps columns:
# region | grape | label | producer | [vintage] | € price
# Section titles are lines without a price.
# --------------------------------------------------------------------------
VINODROMO_LINE = re.compile(
    r"^\s*(?P<cols>.+?)\s{2,}(?:(?P<year>(?:19|20)\d{2}|\d{2}(?:[/-]\d{2})+|\d+yo)\s+)?€\s*(?P<price>[\d.,]+)\s*$"
)


def pdf_to_text(raw: bytes) -> str:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        # a damaged or non-PDF download must not stop the whole run: it yields no text,
        # so the importer finds no rows and the guard keeps the last valid list
        out = subprocess.run(["pdftotext", "-layout", f.name, "-"], capture_output=True, check=False)
    return out.stdout.decode("utf-8", errors="replace")


def vinodromo_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    rows: list[WineRow] = []
    section = "?"
    for line in text.splitlines():
        if not line.strip():
            continue
        m = VINODROMO_LINE.match(line)
        if not m:
            stripped = line.strip()
            if "€" not in stripped and len(stripped) < 45 and not stripped.lower().startswith("in rosso"):
                section = stripped
            continue
        cols = [c.strip() for c in re.split(r"\s{2,}", m.group("cols").strip())]
        flags = []
        if len(cols) == 4:
            region, grapes, label, producer = cols
        elif len(cols) == 3:          # house wines without grape column, or merged columns
            region, grapes, label, producer = cols[0], cols[1], cols[2], None
            flags.append("columns_merged")
        else:
            region = cols[0] if cols else None
            grapes = None
            label = " ".join(cols[1:-1]) if len(cols) > 2 else (cols[-1] if cols else "")
            producer = cols[-1] if len(cols) > 1 else None
            flags.append(f"columns_{len(cols)}")
        year_txt = m.group("year")
        year = None
        if year_txt and year_txt.isdigit():
            year = int(year_txt)
        elif year_txt:                       # "21/22", "16-18-22", "12yo": several vintages or age
            flags.append(f"vintage_text:{year_txt}")
        if len(cols) == 5 and re.fullmatch(r"\d{2}(?:[/-]\d{2})+", cols[3]):
            # vintage repeated inside the label column (e.g. "cuvee sparviero  20/21")
            cols = cols[:3] + cols[4:]
            region, grapes, label, producer = cols
            flags = [f for f in flags if not f.startswith("columns_")]
        rows.append(WineRow(
            venue_id=venue_id, section=section, region=region,
            wine=label, producer=producer, vintage=year,
            format_ml=find_format(label),
            price_bottle=parse_price(m.group("price")),
            grapes=grapes, raw=clean_space(line), flags=flags,
        ))
    return rows


# --------------------------------------------------------------------------
# Bistrot66: only the by-the-glass list is online (section #cantina).
# --------------------------------------------------------------------------
def bistrot66(venue_id: str, raw: bytes) -> list[WineRow]:
    s = _soup(raw)
    c = s.find(id="cantina")
    if not c:
        return []
    parts = [clean_space(x) for x in c.get_text("\n").split("\n") if clean_space(x)]
    rows: list[WineRow] = []
    try:
        start = parts.index("Vini al calice") + 1
    except ValueError:
        return []
    section = None
    i = start
    while i < len(parts):
        p = parts[i]
        if p.startswith("Per una bottiglia") or p == "Cocktail":
            break
        if i + 2 < len(parts) and parts[i + 1].startswith("€"):
            rows.append(WineRow(
                venue_id=venue_id, section=section or "?", wine=p, producer=parts[i + 2],
                vintage=find_vintage(p), format_ml=750, price_glass=parse_price(parts[i + 1]),
                raw=f"{p} | {parts[i+1]} | {parts[i+2]}", flags=["glass_only"],
            ))
            i += 3
            continue
        section = p
        i += 1
    return rows


# --------------------------------------------------------------------------
# N'Ombra de Vin: text PDF on Google Drive ("Print to PDF"), one wine per line:
#   <wine + producer in one column>   <year|s.a.|18/19>   <price> €
# Producer is not a separate column: taken after the quoted label when present.
# --------------------------------------------------------------------------
NOMBRA_LINE = re.compile(
    r"^\s*(?P<name>\S.*?\S)?\s+(?P<year>(?:19|20)\d{2}|s\.a\.|\d{2}/\d{2})\s+(?P<price>\d{1,3}(?:\.\d{3})*(?:,\d{2})?)\s*€\s*$"
)


def nombra_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    rows: list[WineRow] = []
    section, sub = "?", None
    pending = None                     # wine name wrapped onto the line above
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        m = NOMBRA_LINE.match(line)
        if m and not m.group("name") and pending:
            line = pending + "  " + s
            m = NOMBRA_LINE.match(line)
        if not m:
            pending = s
            head = re.sub(r"\s+Anno$", "", s)
            if head.isupper() and len(head) < 50 and not head.startswith(("N'OMBRA", "WINE MERCHANT")):
                if s.endswith("Anno"):
                    sub = head
                else:
                    section, sub = head, None
            continue
        pending = None
        if not m.group("name"):
            continue
        name = clean_space(m.group("name"))
        flags = []
        producer = None
        q = re.match(r"^.*['‘’](?P<after>[^'‘’]+)$", name)
        if q and q.group("after").strip(" ,"):
            producer = q.group("after").strip(" ,")
        else:
            flags.append("producer_in_name")
        y = m.group("year")
        vintage = int(y) if y.isdigit() else None
        if "/" in y:
            flags.append(f"vintage_text:{y}")
        rows.append(WineRow(
            venue_id=venue_id, section=section if section != "?" else (sub or "?"), region=sub,
            wine=name, producer=producer,
            vintage=vintage, format_ml=find_format(name + " " + (sub or "")),
            price_bottle=float(m.group("price").replace(".", "").replace(",", ".")),
            raw=clean_space(line), flags=flags,
        ))
    return rows


# --------------------------------------------------------------------------
# Minerale: the page embeds the whole catalogue as JSON (structured fields:
# producer, vintage, zone, grapes, bottle/glass price). No HTML parsing needed.
# --------------------------------------------------------------------------
def minerale_json(venue_id: str, raw: bytes) -> list[WineRow]:
    import json

    s = _soup(raw)
    items = None
    for sc in s.find_all("script", type="application/json"):
        try:
            data = json.loads(sc.string or "")
        except ValueError:
            continue
        if isinstance(data, list) and data and isinstance(data[0], dict) and "prices" in data[0]:
            items = data
            break
    rows: list[WineRow] = []
    for it in items or []:
        a = {k: v.get("value") for k, v in (it.get("attributes") or {}).items()}
        prices = {p["key"]: p["amountMinor"] / 100 for p in it.get("prices", []) if p.get("currency") == "EUR"}
        anno = str(a.get("anno") or "")
        flags = []
        if not prices:
            flags.append("price_missing")
        if "bottle" not in prices and "glass" in prices:
            flags.append("glass_only")
        rows.append(WineRow(
            venue_id=venue_id, section=(a.get("tipo") or "?").capitalize(),
            region=a.get("zona") or a.get("paese"),
            wine=clean_space(it["name"]), producer=clean_space(a.get("produttore") or "") or None,
            vintage=find_vintage(anno), format_ml=find_format(it["name"]),
            price_bottle=prices.get("bottle"), price_glass=prices.get("glass"),
            grapes=a.get("uve") or None,
            raw=f'{it["name"]} | {a.get("produttore")} | {anno} | {prices}', flags=flags,
        ))
    return rows


# --------------------------------------------------------------------------
# Taverna Guyot: one HTML table, 8 columns:
# type | region | wine | grape | producer | vintage | abv | price
# (the food menu is another table with fewer columns: skipped)
# --------------------------------------------------------------------------
def guyot_table(venue_id: str, raw: bytes) -> list[WineRow]:
    s = _soup(raw)
    rows: list[WineRow] = []
    for tr in s.select("table.wine-table tbody tr"):
        td = [clean_space(x.get_text()) for x in tr.find_all("td")]
        if len(td) != 8:
            continue
        typ, region, name, grape, producer, year, _abv, price = td
        flags = []
        vintage = int(year) if re.fullmatch(r"(19|20)\d{2}", year) else None
        if vintage is None and year and year not in ("-", "S.A.", "s.a."):
            flags.append(f"vintage_text:{year}")      # e.g. "2023 / 2024"
        rows.append(WineRow(
            venue_id=venue_id, section=typ.capitalize(), region=region.title(),
            wine=name, producer=producer or None, vintage=vintage,
            format_ml=find_format(name), price_bottle=parse_price(price),
            grapes=grape or None, raw=" | ".join(td), flags=flags,
        ))
    return rows


# --------------------------------------------------------------------------
# Luca & Andrea: WordPress/Elementor text blocks.
# <h3>section</h3>, <p><strong>REGION</strong></p>, <p>WINE – Producer € 24.00</p>
# --------------------------------------------------------------------------
LUCA_LINE = re.compile(r"^(?P<body>.+?)\s*€\s*(?P<price>\d+(?:[.,]\d{2})?)\s*$")


def luca_andrea(venue_id: str, raw: bytes) -> list[WineRow]:
    s = _soup(raw)
    rows: list[WineRow] = []
    section, region = "?", None
    for el in s.find_all(["h3", "p"]):
        text = clean_space(el.get_text(" "))
        if not text:
            continue
        if el.name == "h3":
            if "elementor-cta__title" in (el.get("class") or []):
                section, region = text, None
            continue
        m = LUCA_LINE.match(text)
        if not m:
            if el.find("strong") and text.isupper() and len(text) < 40:
                region = text.title()
            continue
        parts = [x.strip() for x in re.split(r"\s+[–-]\s+", m.group("body"))]
        parts = [x for x in parts if x]
        if not parts:
            continue
        note = None
        if len(parts) >= 3 and "/" in parts[-1]:          # "– frizzante/sparkling"
            note = parts.pop()
        wine = " - ".join(parts[:-1]) if len(parts) > 1 else parts[0]
        producer = parts[-1] if len(parts) > 1 else None
        rows.append(WineRow(
            venue_id=venue_id, section=section, region=region,
            wine=wine + (f" ({note})" if note else ""), producer=producer,
            vintage=find_vintage(wine), format_ml=find_format(wine),
            price_bottle=parse_price(m.group("price")), raw=text,
            flags=[] if producer else ["producer_missing"],
        ))
    return rows


# --------------------------------------------------------------------------
# EnoWeb (platform): the page carries the whole list as a JS array passed to
# `_articoli.insert([...])`, with structured fields. One importer serves every
# venue on app.enoweb.com.
# --------------------------------------------------------------------------
ENOWEB_COLOUR = {"b": "Bianchi", "r": "Rossi", "s": "Rosati", "o": "Orange"}


def _enoweb_array(html: str, name: str) -> list:
    import json

    i = html.find(name + ".insert(")
    if i < 0:
        return []
    t = html[html.find("[", i):]
    t = re.sub(r"^\s*//.*$", "", t, flags=re.M)                 # JS comments
    t = re.sub(r",\s*([\]\}])", r"\1", t)                       # trailing commas
    t = re.sub(r'([\}\]"\d]),([A-Za-z_]\w*):(?=[\d"\[\{])', r'\1,"\2":', t)   # unquoted keys
    return json.JSONDecoder(strict=False).raw_decode(t)[0]


def enoweb(venue_id: str, raw: bytes) -> list[WineRow]:
    html = raw.decode("utf-8", errors="replace")
    rows: list[WineRow] = []

    def val(a: dict, k: str) -> str:
        v = a.get(k)
        return clean_space(v[0].get("v", "")) if isinstance(v, list) and v else ""

    for a in _enoweb_array(html, "_articoli"):
        if not str(a.get("_id", "")).startswith("v."):          # v = wines, d = spirits
            continue
        name = clean_space(" ".join(x for x in (
            val(a, "Descr3"), val(a, "Descrizione"), val(a, "CRUBreve"),
            val(a, "ClasSupRiservaBreve"), val(a, "TipoSpumante")) if x))
        price = parse_price(val(a, "Prezzo"))
        glass = val(a, "formato").lower() == "calice"
        ml = val(a, "quantita")
        category = val(a, "DesCategoria")
        section = ENOWEB_COLOUR.get(val(a, "idColore"), "?")
        if category and category.lower() != "tranquillo":
            section = category                                   # Spumante, Frizzante, Dolce...
        flags = []
        if glass:
            flags.append("glass_only")
        if price is None:
            flags.append("price_missing")
        if not name:
            name = val(a, "StringaVitigni") or "?"
            flags.append("name_from_grapes")
        rows.append(WineRow(
            venue_id=venue_id, section=section,
            region=val(a, "Regione") or val(a, "Provenienza") or None,
            wine=name, producer=val(a, "Produttore") or None,
            vintage=find_vintage(val(a, "Annata")),
            format_ml=750 if glass or not ml.isdigit() else int(ml),
            price_bottle=None if glass else price, price_glass=price if glass else None,
            grapes=val(a, "StringaVitigni") or None,
            raw=f'{a["_id"]} | {name} | {val(a, "Produttore")} | {val(a, "Annata")} | {val(a, "formato")} | {val(a, "Prezzo")}',
            flags=flags,
        ))
    return rows


# --------------------------------------------------------------------------
# TAAC (platform): the app POSTs {"params": {"db": "<venue>"}} to
# https://<venue>.taac-app.com/web_services/web_menu and gets JSON with
# producer, name, year, seated / take-away price and quantity in stock.
# NOTE: <venue>.taac-app.com/robots.txt is "Disallow: /". The importer is
# ready, but no TAAC source is enabled until TAAC or the venue agrees.
# --------------------------------------------------------------------------
def taac_json(venue_id: str, raw: bytes) -> list[WineRow]:
    import json

    data = json.loads(raw)
    wine_list = (data.get("result") or {}).get("wine_list") or {}
    rows: list[WineRow] = []

    def label(k: str) -> str:
        return clean_space(re.sub(r"^\(\d+\)", "", k)) if k != "false" else ""

    def walk(node, path):
        if isinstance(node, list):
            for w in node:
                if not isinstance(w, dict) or "wine_name" not in w:
                    continue
                names = [label(x) for x in path if label(x)]
                section = names[0].title() if names else "?"
                if re.search(r"distillati|cocktail|birra", section, re.I):
                    continue
                year = str(w.get("wine_year") or "")
                name = clean_space(w["wine_name"])
                flags = []
                qty = w.get("qty_available")
                if qty is not None:
                    flags.append(f"stock:{int(qty)}")
                rows.append(WineRow(
                    venue_id=venue_id, section=section, region=" / ".join(names[1:]) or None,
                    wine=name, producer=clean_space(w.get("wine_producer") or "") or None,
                    vintage=find_vintage(year),
                    format_ml=1500 if "magnum" in section.lower() else find_format(name),
                    price_bottle=w.get("wine_price_seated") or w.get("price"),
                    raw=f'{w.get("wine_producer")} | {name} | {year} | seated {w.get("wine_price_seated")} '
                        f'| takeaway {w.get("wine_price_takeaway")} | qty {qty}',
                    flags=flags,
                ))
        elif isinstance(node, dict):
            for k, v in node.items():
                walk(v, path + [k])

    walk(wine_list, [])
    return rows


# --------------------------------------------------------------------------
# Menumal (platform): no downloadable page (data is streamed from Firestore),
# so tools/render_menumal.js opens each category in a headless browser and
# hands over {"categories": {name: [lines]}}. Each wine is 2-3 lines:
#   name / price ("160" or "13/60" = glass/bottle) / "2014 | Producer | Region | grapes"
# --------------------------------------------------------------------------
MENUMAL_WINE_CAT = re.compile(r"bollicin|ross[io]|bianch|ros[eé]|\bvin[oi]\b|orange|macerat|champagne|passit|dolci|frisch", re.I)
MENUMAL_PRICE = re.compile(r"^(\d+(?:[.,]\d+)?)(?:\s*/\s*(\d+(?:[.,]\d+)?))?\s*€?$")


def menumal_json(venue_id: str, raw: bytes) -> list[WineRow]:
    import json

    cats = json.loads(raw).get("categories", {})
    rows: list[WineRow] = []
    for cat, lines in cats.items():
        if "categoria menu:" in cat or not MENUMAL_WINE_CAT.search(cat) or re.search(r"non alcoholic|analcolic", cat, re.I):
            continue
        region = None
        i = 0
        while i < len(lines):
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            m = MENUMAL_PRICE.match(nxt)
            if not m:
                if "|" not in lines[i] and "%" not in lines[i] and not re.search(r"\d", lines[i]):
                    region = lines[i]        # header such as "Italia", "Francia & Mondo", "Bianchi"
                i += 1
                continue
            name = lines[i]
            detail = ""
            if i + 2 < len(lines) and not (i + 3 < len(lines) and MENUMAL_PRICE.match(lines[i + 3])) \
                    and not MENUMAL_PRICE.match(lines[i + 2]):
                detail = lines[i + 2]
                i += 3
            else:
                i += 2
            a, b = m.group(1), m.group(2)
            glass = parse_price(a) if b else None
            bottle = parse_price(b) if b else parse_price(a)
            producer = None
            if " | " in name:                             # "Ceneris | Tenuta Ferrata"
                name, producer = [x.strip() for x in name.split(" | ", 1)]
            parts = [x.strip() for x in detail.split("|") if x.strip()]
            vintage = None
            if parts and (find_vintage(parts[0]) or parts[0].upper() in ("S.A.", "SA", "NV")):
                vintage = find_vintage(parts[0])
                parts = parts[1:]
            grapes = next((x for x in parts if "%" in x), None)
            if producer is None and parts and parts[0] is not grapes:
                # "ALOIS LAGEDER Trentino Alto Adige": producer is the upper-case prefix
                caps = re.match(r"^((?:[A-ZÀ-Ú0-9'’.&-]{2,}\s?)+)(?=\s[A-Z][a-zà-ú]|$)", parts[0])
                producer = clean_space(caps.group(1)) if caps else parts[0]
            flags = [] if producer else ["producer_missing"]
            rows.append(WineRow(
                venue_id=venue_id, section=cat, region=region, wine=name, producer=producer,
                vintage=vintage, format_ml=find_format(name + " " + detail),
                price_bottle=bottle, price_glass=glass, grapes=grapes,
                raw=f"{lines[i - 1] if not detail else name} | {nxt} | {detail}", flags=flags,
            ))
    return rows


IMPORTERS = {
    "menumal_json": menumal_json,
    "taac_json": taac_json,
    "enoweb": enoweb,
    "minerale_json": minerale_json,
    "guyot_table": guyot_table,
    "luca_andrea": luca_andrea,
    "nombra_pdf": nombra_pdf,
    "squarespace_menu": squarespace_menu,
    "veritas": veritas,
    "vinodromo_pdf": vinodromo_pdf,
    "bistrot66": bistrot66,
}
