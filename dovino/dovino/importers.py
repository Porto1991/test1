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
        out = subprocess.run(["pdftotext", "-layout", f.name, "-"], capture_output=True, check=True)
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


IMPORTERS = {
    "nombra_pdf": nombra_pdf,
    "squarespace_menu": squarespace_menu,
    "veritas": veritas,
    "vinodromo_pdf": vinodromo_pdf,
    "bistrot66": bistrot66,
}
