"""Importers for Paolo's list of 28/12/2026, batch 14: Venice (city, Lido,
Mestre, Burano), Treviso and Vicenza. Sources are in sources_b14.json (ids
``n<census>_<slug>``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``REGION_IMPORTERS`` under a ``b14_`` name. Sources that
need more than one HTTP request (several PDFs, several pages) have a fetcher in
``REGION_FETCHERS`` (``fn(list_url) -> bytes``): every request goes through
region_extra._pget (robots.txt checked for each URL, 401/403/429 -> Blocked,
>= 1.5 s between requests or the site's Crawl-delay).

Paolo's notes for each venue (no glasses, Coravin, aperitifs, spirits, beer,
half bottles, entries 'In Affinamento' without price, sold-out entries...) are
applied in the importers; pipeline.keep_row removes the rest.
"""
from __future__ import annotations

import html as _html
import json
import re

import requests

from .model import WineRow
from .region_extra import _is_glass, _mk, _pget, _price, _skip, _tidy
from .shops import _pdf_text, _soup, _split_urls
from .textutil import clean_space, find_vintage

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
ZW = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff\u00ad]")
LEADER = re.compile(r"(?:\s?[.…·_]\s?){3,}")
EUR = r"(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d{1,5}(?:,\d{1,2})?|\d{1,5}\.\d{2})"
PRICE_END = re.compile(rf"(?:€\s*)?{EUR}\s*(?:€|euro)?\s*$", re.I)
GRAPES_LINE = re.compile(r"^\(.*\)?$|^\(?[^()]*\)$")
HALF_RX = re.compile(r"\b(?:0[,.]375|37[,.]5\s*cl|375\s*ml|mezz[ae] bottigli|half bottle|1/2\s*bott|0[,.]5\s*l|50\s*cl|500\s*ml)\b",
                     re.I)
SPLIT_SEP = PDF_SEP = "\n\f=====B14-NEXT-PDF=====\f\n"


def _text_of(raw: bytes) -> str:
    """A PDF (pdftotext -layout) or the text the multi-PDF fetcher already joined."""
    if raw[:5] == b"%PDF-":
        return _pdf_text(raw)
    return raw.decode("utf-8", errors="replace")


def _clean(line: str) -> str:
    line = ZW.sub("", line).replace("\t", "  ")
    return LEADER.sub("   ", line).rstrip()


def _lines(text: str) -> list[str]:
    return [_clean(ln) for ln in text.splitlines()]


def _cols(line: str) -> list[str]:
    return [c.strip() for c in re.split(r"\s{2,}", line.strip()) if c.strip()]


def _fmt_of(s: str) -> int | None:
    t = s.lower()
    if re.search(r"\bdmg\b|double magnum|doppio magnum|jeroboam|\b3\s*l(?:t|itri)?\b", t):
        return 3000
    if re.search(r"\bmg\b|magnum|\b1[,.]5\s*l", t):
        return 1500
    if re.search(r"mathusalem|methuselah|\b6\s*l(?:t|itri)?\b", t):
        return 6000
    return None


def _strip_fmt(s: str) -> str:
    s = re.sub(r"(?i)\b(?:DMG|MG)\b|\bmagnum\b|\bjeroboam(?:\s*3\s*lt?\.?)?|\bmathusalem(?:\s*6\s*lt?\.?)?|\(\s*1[,.]5\s*l\w*\s*\)",
               " ", s)
    return _tidy(s)


def _halves_text(raw: bytes, col_w: float | None = None) -> str:
    """pdftotext of a PDF made of two-page spreads: each wide page is read as its left then right half
    (or, with col_w, as round(width / col_w) vertical strips)."""
    import subprocess
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        info = subprocess.run(["pdfinfo", "-f", "1", "-l", "999", f.name], capture_output=True).stdout.decode("utf-8", "replace")
    sizes = [(int(m.group(1)), float(m.group(2)), float(m.group(3)))
             for m in re.finditer(r"Page\s+(\d+) size:\s+([\d.]+) x ([\d.]+)", info)]
    parts = []
    for n, w, h in sizes:
        if col_w:
            k = max(1, round(w / col_w))
            for j in range(k):
                parts.append(_pdf_text(raw, first=n, last=n, crop=(j * w / k, 0, w / k + 1, h)))
        elif w > 1.3 * h:
            parts.append(_pdf_text(raw, first=n, last=n, crop=(0, 0, w / 2, h)))
            parts.append(_pdf_text(raw, first=n, last=n, crop=(w / 2, 0, w / 2 + 1, h)))
        else:
            parts.append(_pdf_text(raw, first=n, last=n))
    return "\f".join(parts)


def _multi_pdf_fetch(list_url: str) -> bytes:
    """Several PDFs joined with ' | ': fetch each, return their texts joined."""
    s = requests.Session()
    parts = []
    for u in _split_urls(list_url):
        r = _pget(u, s)
        parts.append(_pdf_text(r.content) if r.content[:5] == b"%PDF-" else r.text)
    return PDF_SEP.join(parts).encode("utf-8")



# ==========================================================================
# Shared line engine for the PDF lists: one wine per line with the bottle price
# at the end; the producer is a column, a heading line above, or nothing.
# ==========================================================================
YEARISH = re.compile(rf"^(?:{YEAR}|[’'‘]\d{{2}}|s\.?\s?a\.?|n\.?\s?[vm]\.?|nm|nv|mv|\({YEAR}\))\.?\*?$", re.I)


def _no_vintage(s: str) -> str:
    s = re.sub(rf"(?<!\d){YEAR}(?!\d)|[’'‘]\d{{2}}(?!\d)|\bs\.a\.?(?=\s|$)|\bn\.?m\.?(?=\s|$)", " ", s, flags=re.I)
    return _tidy(re.sub(r"\(\s*\)", " ", s))


def _year_text(y: str) -> str:
    v = find_vintage(y.strip("()"))
    return str(v) if v else ""


def _engine(venue_id: str, text: str, *, prod_idx: int | None = None, sec=None, skip_sec=None, header=None,
            wrap: bool = False, price_rx=PRICE_END, drop_col=None, skip_line=None, header_after: bool = False,
            min_price: float = 5, glass_last: bool = False, title_case_prod: bool = False,
            hdr_map=None, drop_idx: int | None = None, yy_end: bool = False, stop=None, top_rx=None) -> list[WineRow]:
    """sec(s)/header(s) are predicates on the stripped line; skip_sec a regex on the section name.
    prod_idx picks the producer among the columns left of the price (None -> heading line)."""
    rows: list[WineRow] = []
    section, hdr, buf, top = "?", None, [], ""
    for ln in _lines(text):
        s = ln.strip()
        if not s:
            continue
        if skip_line and skip_line.search(s):
            continue
        if stop and stop.search(s):
            break
        m = price_rx.search(s)
        if m and re.fullmatch(YEAR, m.group(1)) and "€" not in s:
            m = None                           # 'Wine DOC 2017' wrapped before its price line
        body = s[:m.start()].rstrip() if m else ""
        if m and re.search(r"[A-Za-zÀ-ÿ]{2}", body) and (m.start() == 0 or s[m.start() - 1] in " \t€"):
            if sec and sec(s) and not re.search(r"\d", body):
                pass
            else:
                cols = _cols(body)
                if glass_last and len(cols) > 1 and PRICE_END.fullmatch(cols[-1].replace("€", "").strip()):
                    cols = cols[:-1]          # '7,00  36,00': glass then bottle price
                if drop_col:
                    cols = [c for c in cols if not drop_col.search(c)] or cols
                year = ""
                for c in list(cols):
                    if YEARISH.match(c):
                        year = _year_text(c)
                        cols.remove(c)
                        break
                if drop_idx is not None and len(cols) > 1:
                    cols.pop(drop_idx)
                prod = None
                if prod_idx is not None and len(cols) > 1:
                    prod = cols.pop(prod_idx)
                elif prod_idx is None:
                    prod = hdr
                wine = " ".join(buf + cols) if wrap else " ".join(cols)
                buf = []
                price = _price(m.group(1))
                if price is None or price < min_price or (skip_sec and skip_sec.search(section)):
                    continue
                if HALF_RX.search(s):
                    continue
                fmt = _fmt_of(wine)
                if title_case_prod and prod and prod.isupper():
                    prod = prod.title()
                if yy_end and not year:
                    yy = re.search(r"\s(\d{2})$", wine)
                    if yy:
                        n = int(yy.group(1))
                        year, wine = str(2000 + n if n <= 27 else 1900 + n), wine[:yy.start()]
                year = year or str(find_vintage(wine) or "")
                rows.append(_mk(venue_id, section, _strip_fmt(_no_vintage(wine)), prod, s, price, year=year, fmt=fmt))
                if header_after:
                    hdr = None
                continue
        if sec and sec(s):
            section, buf = s, []
            if top_rx is not None:
                if top_rx.search(s):
                    top = s
                elif top:
                    section = f"{top} / {s}"
            if header_after:
                hdr = None
            continue
        if header and header(s):
            hdr, buf = (hdr_map(s) if hdr_map else s), []
            if header_after and rows and rows[-1].producer is None:
                rows[-1].producer = _tidy(s)
                rows[-1].flags = [f for f in rows[-1].flags if f != "producer_missing"]
            continue
        if s.startswith("("):
            continue
        if wrap and s != s.upper():
            buf = (buf + [s])[-3:]
    return rows


# ==========================================================================
# LaudatoVino (Inertia page: <script data-page="app"> JSON with sections)
# ==========================================================================
LV_SKIP_TOP = re.compile(r"calice|bicchiere|by the glass|coravin|birr|beer|alcohol.?free|analcol|spirit|distillat|"
                         r"grapp|caffetteria|liquor|bitter|sake|vermouth|cocktail|tea\b|soft", re.I)


def b14_laudatovino(venue_id: str, raw: bytes) -> list[WineRow]:
    """Sections (and children) hold items directly or in producer groups; each wine
    has full_name, producer, prices [{type main|glass|other, value, label, size}]."""
    t = raw.decode("utf-8", errors="replace")
    m = re.search(r'<script data-page="app" type="application/json">(.*?)</script>', t, re.S)
    if not m:
        return []
    data = json.loads(m.group(1))
    rows: list[WineRow] = []

    def walk(secs, path):
        for s in secs:
            p = path + [clean_space(s.get("name") or "")]
            if LV_SKIP_TOP.search(" / ".join(p)):
                continue
            items = list(s.get("items") or [])
            for g in s.get("groups") or []:
                items += g.get("items") or []
            for it in items:
                if it.get("_type") != "wine":
                    continue
                title = clean_space(re.sub(r"<[^>]+>", " ", _html.unescape(
                    (re.search(r'card__title">(.*?)</div>', it.get("card") or "", re.S) or [None, ""])[1])))
                name = clean_space(it.get("full_name") or title)
                for pr in it.get("prices") or []:
                    label = (pr.get("label") or pr.get("size") or "")
                    if pr.get("type") == "glass" or _is_glass(label):
                        continue
                    if pr.get("type") == "other":
                        if not re.search(r"75\s*cl|0[,.]75|magnum|1[,.]5", label, re.I):
                            continue               # glasses (4cl, 12,5cl), halves, 33cl beers
                    if HALF_RX.search(label):
                        continue
                    fmt = 1500 if re.search(r"magnum|1[,.]5", label, re.I) else 750
                    sec = p[0] if len(p) == 1 or not re.search(r"vin|wine|bollic|spumant|champ|sparkl|orange|ross|bianch|"
                                                                 r"rosat|dolc|red|white|ros[eé]", p[0], re.I) else p[0]
                    rows.append(_mk(venue_id, sec, name, it.get("producer"), json.dumps(it, ensure_ascii=False)[:300],
                                    _price(pr.get("value")), year=str(find_vintage(title) or ""),
                                    region=it.get("region"), grapes=", ".join(it.get("blend") or []) or None, fmt=fmt))
            walk(s.get("children") or [], p)

    walk(data.get("props", {}).get("sections") or [], [])
    return rows


# ==========================================================================
# menus.belmond.com (data-* attributes on every .dish-line)
# ==========================================================================
BM_SKIP = re.compile(r"calice|by the glass|goblet|mezze bottiglie|half bottle|acqua|water|soft drink|birr|beer|aperitiv|"
                     r"bellini|cocktail|spirit|distillat|grapp|dealcol|alcohol free|caff", re.I)


def b14_belmond_menu(venue_id: str, raw: bytes) -> list[WineRow]:
    t = raw.decode("utf-8", errors="replace")
    rows: list[WineRow] = []
    last_cat = ""
    for b in re.findall(r'<div\s+data-id="\d+"(.*?)class="dish-line', t, re.S):
        a = {k: _html.unescape(v).strip() for k, v in re.findall(r'data-([\w-]+)="([^"]*)"', b)}
        l2, l3 = a.get("separator-level2-base", ""), a.get("separator-level3-base", "")
        sec = " / ".join(x for x in (l2, l3) if x)
        if BM_SKIP.search(sec):
            continue
        if re.search(r"vini|champagne|spumant|sparkl|wine", l2, re.I) and not re.search(r"magnum|altre case", l2, re.I):
            last_cat = l2
        elif re.search(r"altre case", l2, re.I):
            sec = f"{last_cat} / {l2}"     # Il Porticciolo: 'other houses' is a level-2 under Champagne
        fmt = 3000 if re.search(r"jeroboam|doppio", l2, re.I) else 1500 if re.search(r"magnum", l2, re.I) else None
        price = _price(a.get("price", "").replace(".0", "") if a.get("price", "").endswith(".0") else a.get("price"))
        name = a.get("name", "")
        if not name or price is None:
            continue
        rows.append(_mk(venue_id, sec, name, a.get("winery"), f"{a.get('winery')} - {name} {a.get('vintage')} {price}",
                        price, year=a.get("vintage") or "", grapes=a.get("description") or None, fmt=fmt))
    return rows


# ==========================================================================
# 583 Do Forni: 'BIO Name 2021 MG – Producer . . . € 305,00' (four PDFs)
# ==========================================================================
def b14_doforni(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    for part in _text_of(raw).split(PDF_SEP):
        title = next((ln.strip() for ln in part.splitlines() if ln.strip()), "")
        if re.search(r"aperitiv|calice", title, re.I):
            continue
        for ln in _lines(part):
            s = ln.strip()
            m = re.match(rf"^(.*?)\s{{2,}}€\s*{EUR}$", s)
            if not m:
                continue                      # also 'In Affinamento' entries (no price)
            body = re.sub(r"^BIO\s+", "", m.group(1).strip())
            prod = None
            if re.search(r"\s[–-]\s?\S|–\S", body):
                body, prod = re.split(r"\s?–\s?|\s-\s", body, maxsplit=1) if "–" in body else body.rsplit(" - ", 1)
            fmt = _fmt_of(body)
            rows.append(_mk(venue_id, title.title(), _strip_fmt(re.sub(rf"\b{YEAR}\b", " ", body)), prod, s,
                            _price(m.group(2)), year=str(find_vintage(body) or ""), fmt=fmt))
    return rows


# ==========================================================================
# 584 Vini da Gigio: 'Name  [grape] 2019 Az. Producer  € 120,00' (or n.m. / n.d.)
# ==========================================================================
GIGIO = re.compile(rf"^(?P<name>.*?)\s+(?P<y>{YEAR}(?:\s*/\s*{YEAR})?\*?|\d\d/\d\d\*?|n\.m\.\*?|S\.A[.,]?\*?)\s+"
                   rf"(?:Az\.?\s+)?(?P<prod>[^€]*?)\s*(?:€\s*(?P<p>{EUR})|n\.d\.)\s*$")
GIGIO_SEC = re.compile(r"^(spumanti|vini rosati|vini rossi|vini bianchi|frizzanti|magnum|vini italiani dolci|vini stranieri|"
                       r"vini artigianali|champagne|metodo|bottiglie da|rosè|cuvèe)", re.I)


def b14_gigio(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, fmt, mag_rows = "?", None, 0
    for ln in _lines(_text_of(raw).replace("\f", "\n@@PAGE@@\n")):
        s = clean_space(ln)
        if not s:
            if fmt and mag_rows:
                fmt = None                      # a 'Magnum' block ends at the first blank line
            continue
        if s == "@@PAGE@@" or s.startswith("* Vini in esaurimento"):
            fmt = None                          # a 'Magnum' block ends with the page
            continue
        m = GIGIO.match(s)
        if not m:
            if GIGIO_SEC.match(s) and "€" not in s and "Az." not in s:
                if re.match(r"magnum", s, re.I):
                    fmt, mag_rows = 1500, 0
                else:
                    section, fmt = s, None
            continue
        if re.search(r"0,375|mezz|calic", section, re.I) or m.group("p") is None or "1/2" in s:
            continue
        name = re.sub(r"\(\s*", "(", re.sub(r"\s*\)", ")", m.group("name")))
        y = m.group("y").rstrip("*")
        prod = re.sub(rf"^(?:{YEAR}\s+)?(?:Az\.?\s+)?|\(\s*magnum\s*\)", "", m.group("prod"), flags=re.I)
        rows.append(_mk(venue_id, section, _strip_fmt(name), prod, s, _price(m.group("p")),
                        year=y if re.fullmatch(YEAR, y) else "", fmt=fmt or _fmt_of(name)))
        mag_rows += 1
        if m.group("y").endswith("*"):
            rows[-1].flags.append("maybe_sold_out")
    return rows


def _secp(rx: str, maxlen: int = 70):
    r = re.compile(rx, re.I)
    return lambda s: len(s) <= maxlen and bool(r.search(s)) and not PRICE_END.search(s)


def b14_mercanti(venue_id: str, raw: bytes) -> list[WineRow]:
    """585 Ai Mercanti: 'Name (grapes) 2023  Producer  € 45,00'; glasses carry '10CL'."""
    return _engine(venue_id, _text_of(raw), prod_idx=-1, wrap=True, skip_line=re.compile(r"10\s*CL", re.I),
                   sec=_secp(r"^(?:vini|bollicine)\b|:$|^(?:rosso|rossi|bianchi|rosati|champagne|francia|spagna|germania|"
                             r"austria|grecia|slovenia|loira|rodano|savoie|borgogna|galizia|tenerife|al di là.*)$"))


TOP_SECS = (r"^(?:champagne(?: & spumanti)?|spumanti|bollicine|vini (?:bianchi|rossi|rosati|rosé|dolci|macerati|orange|"
            r"passiti|da dessert|frizzanti|spumanti)|mezze bottiglie|magnum|grandi formati|rosati|bianchi|rossi|dolci)$")


def b14_rioba(venue_id: str, raw: bytes) -> list[WineRow]:
    """586 Ostaria Da Rioba: 'Producer - Place - PR' heading, then 'Wine DOC  2022  € 35,00', grapes below.
    Mezze bottiglie (and '375 ml' entries) skipped."""
    return _engine(venue_id, _text_of(raw), prod_idx=None, sec=_secp(TOP_SECS),
                   header=lambda s: " - " in s and not re.search(r"[%,(€]|\d", s),
                   hdr_map=lambda s: s.split(" - ")[0], skip_sec=re.compile(r"mezze", re.I))


def _upper_hdr(s: str) -> bool:
    letters = re.sub(r"[^A-Za-zÀ-ÿ]", "", s)
    return len(letters) >= 2 and s.upper() == s and not re.search(r"\d|€", s)


def b14_wildner(venue_id: str, raw: bytes) -> list[WineRow]:
    """587 Wildner: PRODUCER heading in capitals, 'Wine  2022  Veneto  39' (anno, provenienza, prezzo)."""
    sec = _secp(r"^(?:BOLLICINE|BIANCHI|ROSSI|ROSATI|ORANGE|MACERATI|DOLCI|VINI|CHAMPAGNE|SPUMANTI|PASSITI)\b")
    rows = _engine(venue_id, _text_of(raw), prod_idx=None, sec=lambda s: _upper_hdr(s) and sec(s),
                   header=_upper_hdr, drop_idx=-1, title_case_prod=True)
    return [r for r in rows if not re.search(r"kombucha", r.wine, re.I)]


GRAPE_RX = re.compile(r"pinot|chardonnay|sauvignon|merlot|cabernet|nebbiolo|sangiovese|garganega|glera|riesling|syrah|"
                      r"grenache|gamay|corvina|rondinella|trebbiano|ribolla|friulano|malvasia|vermentino|fiano|greco|"
                      r"aglianico|nerello|barbera|teroldego|lagrein|schiava|refosco|meunier|chenin|savagnin|mencía|mencia|"
                      r"fokiano|assyrtiko|grüner|gruner|blaufr|zweigelt|timorasso|verdicchio|pecorino|montepulciano|"
                      r"carricante|catarratto|grillo|frappato|nero d|cannonau|carignan|mourvèdre|mourvedre|cinsault|"
                      r"tempranillo|albariño|godello|vitovska|kerner|sylvaner|traminer|gewürz|moscato|muscat|semillon|"
                      r"marsanne|roussanne|viognier|petit|tocai|mondeuse|altesse|jacquère|poulsard|trousseau|xinomavro|"
                      r"grechett|\btai\b|\bblend\b|uvaggio|\be\s+[a-z]", re.I)


def b14_cortesconta(venue_id: str, raw: bytes) -> list[WineRow]:
    """588 Corte Sconta: 'Producer' line, 'Wine  2020  95' (anno, prezzo), grapes line below.
    The opening 'vini al calice' block (until 'Champagne') is skipped."""
    lines = [ln for ln in _lines(_text_of(raw)) if ln.strip()]
    rx = re.compile(rf"^(?P<w>.*?)\s{{2,}}(?P<y>{YEAR}|s\.?\s?a\.?|n\.?v\.?)\s{{2,}}(?P<p>\d{{1,5}})$", re.I)
    is_row = [bool(rx.match(ln.strip())) for ln in lines]
    rows: list[WineRow] = []
    top, prod, glass = "?", None, False
    for i, ln in enumerate(lines):
        s = ln.strip()
        if is_row[i]:
            m = rx.match(s)
            if glass:
                continue
            rows.append(_mk(venue_id, top, m.group("w"), prod, s, _price(m.group("p")), year=_year_text(m.group("y"))))
            continue
        indented = len(ln) - len(ln.lstrip()) >= 3
        if indented and len(s) < 60:
            if re.search(r"al calice|by the glass", s, re.I):
                glass = True
            elif re.search(r"champagne|bollicine|sparkling|spumant|bianchi|white|ros[eè]|ross[oi]\b|red wine|dolci|"
                           r"dessert|sweet|orange|macerat|magnum", s, re.I):
                if not (glass and re.search(r"spumante / sparkling|bianchi / white|rossi / red", s, re.I)):
                    glass = False
                    top = s
            continue
        nxt_row = i + 1 < len(lines) and is_row[i + 1]
        after_row = i > 0 and is_row[i - 1]
        if nxt_row and not (after_row and GRAPE_RX.search(s)):
            prod = s
    return rows


def _soft_title(s: str | None) -> str | None:
    """'SOAVE CLASSICO “FOSCARINO” D.O.C.' -> 'Soave Classico “Foscarino” D.O.C.' (only all-caps text)."""
    if not s or s != s.upper():
        return s
    def w(m):
        t = m.group(0)
        if "." in t or len(t) <= 2 and t not in {"DI", "DE", "LA", "LE", "IL", "DA", "DU", "EL", "AL", "IN", "ET"}:
            return t
        return t[0] + t[1:].lower() if len(t) > 1 else t
    out = re.sub(r"[A-ZÀ-ÝÉÈ][A-ZÀ-ÝÉÈ'’.]*", w, s)
    return out[:1] + re.sub(r"\b(Di|De|Del|Della|Dei|Delle|Al|E|Et|In)\b", lambda m: m.group(0).lower(), out[1:])


def b14_sanmarco(venue_id: str, raw: bytes) -> list[WineRow]:
    """590 Osteria Enoteca San Marco (no prices): PRODUCER line, then 'WINE D.O.C.  2022', grapes in (...).
    A wine is a line with a vintage column or followed by a grapes line. Grappe/liquori and 375/500 ml skipped."""
    lines = [ln for ln in _lines(_text_of(raw)) if ln.strip()]
    yr = re.compile(rf"^(?P<w>.*?)\s{{3,}}(?P<y>{YEAR}|s\.?a\.?)$", re.I)
    rows: list[WineRow] = []
    section, prod, fmt = "?", None, None
    for i, ln in enumerate(lines):
        s = ln.strip()
        if len(ln) - len(s) >= 15 and not yr.match(s):
            if not re.search(r"(?:^|[,/-]\s*)(?:GIULIA|ADIGE|LAZIO|EMILIA|ROMAGNA|LIGURIA|PUGLIA|ABRUZZO|MOLISE|UMBRIA|"
                             r"MARCHE|PIEMONTE)\b", s) or re.search(r"VINI|WINES|CHAMPAGNE|MAGNUM", s):
                section, fmt = s, (1500 if re.search(r"MAGNUM", s) else None)
            continue
        if s.startswith("("):
            continue
        m = yr.match(s)
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if not m and not nxt.startswith("("):
            prod = s
            continue
        wine = m.group("w") if m else s
        if re.search(r"GRAPP|LIQUOR|DISTILL|WHISK|COGNAC|RUM\b|GIN\b", section + " " + wine, re.I) or HALF_RX.search(wine) \
                or re.search(r"\b(?:375|500)\s*ML\b|0,5\s*L\b", wine, re.I):
            continue
        wine = re.sub(r"\b750\s*ML\b", "", wine, flags=re.I)
        rows.append(_mk(venue_id, section, _soft_title(_strip_fmt(wine)), _soft_title(prod), s, None,
                        year=_year_text(m.group("y")) if m else "", fmt=fmt or _fmt_of(wine)))
    return rows


def b14_venicemart(venue_id: str, raw: bytes) -> list[WineRow]:
    """591 Venice M'Art: 'PRODUCER   2016   €  480', next line(s) the wine, then '  GRAPES   75cl'.
    Page header 'WINE  CHAMPAGNE  LIST' gives the section. 37,5cl and 50cl bottles skipped."""
    lines = [ln for ln in _lines(_text_of(raw)) if ln.strip()]
    head = re.compile(r"^WINE\s{2,}(.+?)\s{2,}LIST$")
    row = re.compile(rf"^(?P<prod>[^\d€]*?[A-ZÀ-Ý][^\d€]*?)\s{{2,}}(?:(?P<y>\(?{YEAR}\)?|s\.a\.?|NV)\s{{2,}})?€\s*(?P<p>{EUR})$")
    rows: list[WineRow] = []
    section = "?"
    for i, ln in enumerate(lines):
        s = ln.strip()
        h = head.match(s)
        if h:
            section = h.group(1)
            continue
        m = row.match(s)
        if not m:
            continue
        name, size = [], None
        for nxt in lines[i + 1:i + 5]:
            t = nxt.strip()
            c = re.search(r"(\d+(?:,\d)?)\s*cl$", t)
            if c:
                size = c.group(1)
                break
            if row.match(t) or head.match(t) or len(nxt) - len(t) >= 8:
                break
            name.append(t)
        if not name or size in ("37,5", "50", "37", "20"):
            continue
        fmt = {"150": 1500, "300": 3000, "600": 6000}.get(size or "", None)
        rows.append(_mk(venue_id, section, " ".join(name), _soft_title(m.group("prod")), s, _price(m.group("p")),
                        year=_year_text(m.group("y") or ""), fmt=fmt))
    return rows


def b14_adriatica(venue_id: str, raw: bytes) -> list[WineRow]:
    """593 Adriatica: 'PRODUCER   Wine, grapes   2019   72€' (blank producer = same as above).
    Category titles are printed rotated (scattered letters): Bollicine first, then Bianchi, Rossi, Rosé,
    and the dessert block at the end."""
    rows: list[WineRow] = []
    rx = re.compile(rf"^(?P<w>.+?)\s{{2,}}(?:(?P<y>{YEAR}|S/a)\s+)?(?P<p>\d{{2,5}})\s*€$", re.I)
    section, prod, cluster = "Bollicine", None, []
    for ln in _lines(_text_of(raw)):
        s = ln.strip()
        if not s:
            continue
        toks = s.split()
        if not re.search(r"\d|€", s) and len(s) <= 60 and sum(len(t) <= 2 for t in toks) >= max(1, len(toks) - 1) \
                and not re.fullmatch(r"[A-ZÀ-Ý]{3,}(?: [A-ZÀ-Ý]{3,})*", s):
            cluster.append(s)
            continue
        if cluster:
            letters = " ".join(cluster)
            if "LIS" in letters or "AR" in letters.split():
                pass                                   # cover title 'CARTA VINI / WINE LIST'
            elif "É" in letters:
                section = "Vini dolci" if section == "Rosé" else "Rosé"
            elif "HI" in letters.split():
                section = "Vini bianchi"
            elif "SS" in letters:
                section = "Vini rossi"
            cluster = []
        m = rx.match(s)
        if not m:
            continue
        body = ln.rstrip()
        body = body[:len(body) - len(s)] + m.group("w")
        if not body.startswith(" "):
            parts = re.split(r"\s{2,}", m.group("w"), maxsplit=1)
            if len(parts) == 2:
                prod, wine = parts
            else:
                wine = parts[0]
        else:
            wine = m.group("w").strip()
        if HALF_RX.search(wine) or _is_glass(wine):
            continue
        wine = re.sub(r",?\s*magnum\s*1[,.]5\s*(?:l\w*)?", " ", wine, flags=re.I) if _fmt_of(wine) else wine
        rows.append(_mk(venue_id, section, _no_vintage(wine), _soft_title(prod), s, _price(m.group("p")),
                        year=_year_text(m.group("y") or ""), fmt=_fmt_of(m.group("w"))))
    return rows


def b14_assassini(venue_id: str, raw: bytes) -> list[WineRow]:
    """595 Ai Assassini: producer line ('Gravner' or 'Ca’ del Bosco - Lombardia'), then 'Ribolla Mg 15   330,00'
    (two-digit vintage at the end). Calici, Coravin and drinks skipped; 'Mg'/'3L' in Grandi formati."""
    top = r"^(?:SPUMANTI|CHAMPAGNE|VINI BIANCHI|VINI ROSSI|VINI ROSATI|GRANDI FORMATI|VINI SPECIALI|BEVANDE|" \
          r"VINI AL CALICE.*|CALICE CORAVIN.*|VINI IN BOTTIGLIA.*)$"
    secp = _secp(top)
    return _engine(venue_id, _text_of(raw), prod_idx=None, sec=secp,
                   header=lambda s: not re.search(r"\d|€", s) and s != s.upper() and len(s) < 50,
                   hdr_map=lambda s: s.split(" - ")[0], skip_sec=re.compile(r"calice|coravin|bevande", re.I),
                   yy_end=True)


TYPE_WORDS = (r"bollicine|champagne|spumant|bianc|ross[oi]|rosat|ros[ée]\b|dolci|dessert|franciacorta|prosecco|trento|"
              r"orange|macerat|passit|sparkling|white|red|sweet|magnum|grandi formati")


def _caps_type_sec(s: str) -> bool:
    return s == s.upper() and len(s) < 60 and bool(re.search(TYPE_WORDS, s, re.I)) and not PRICE_END.search(s)


def b14_antinoo(venue_id: str, raw: bytes) -> list[WineRow]:
    """598 Antinoo's: 'Wine DOC (grapes)   PRODUCER   2022   60'; the by-the-glass block at the end is dropped."""
    return _engine(venue_id, _text_of(raw), prod_idx=-1, sec=_caps_type_sec,
                   stop=re.compile(r"AL BICCHIERE", re.I), title_case_prod=True,
                   skip_line=re.compile(r"PRODUTTORE\s+ANNATA"))


TESTIERE_REG = re.compile(
    r"\s+(?:(?:Collio|Carso|Colli Euganei|Colli Orientali(?: del Friuli)?|Cof|Colli Trevigiani|Oltrepò Pavese|"
    r"Isola (?:delle Vignole|di Sant’Erasmo))\s+)?"
    r"(?:Veneto|Venezia|Friuli Venezia Giulia|Friuli|FVG|Trentino|Alto Adige|Toscana|Piemonte|Sicilia|Lazio|Lombardia|"
    r"Emilia Romagna|Campania|Puglia|Sardegna|Marche|Abruzzo|Umbria|Liguria|Valle d’Aosta|Calabria|Basilicata|Molise|"
    r"Francia|France|Georgia|Slovenia|Austria|Germania|Spagna)\b.*$")


def b14_testiere(venue_id: str, raw: bytes) -> list[WineRow]:
    """601 Alle Testiere: 'Wine “Label” 2024 Producer Region ** [macerato]   48,00' (no column breaks).
    The producer is what stands between the vintage and the region; without a vintage it stays unknown
    (Champagne lines end with the house name). Bibite/birre and distillati/liquori sections skipped."""
    rows: list[WineRow] = []
    section, on = "?", False
    for ln in _lines(_text_of(raw)):
        s = clean_space(ln)
        if re.match(r"^(?:le bollicine|vini (?:bianchi|rossi|rosati|da dessert)|le annate storiche)", s, re.I):
            section, on = s, True
            continue
        if re.match(r"^(?:le bibite|i distillati|amaro nostrano cocktail|al bicchiere)", s, re.I):
            on = False
            continue
        m = re.match(rf"^(?P<b>.*?[A-Za-zÀ-ÿ”\*.)])\s+(?P<p>{EUR})$", s)
        if not on or not m:
            continue
        body = m.group("b").replace("*", " ").strip()
        if re.search(r"\b375\s*ml", body, re.I):
            continue
        fmt = 1500 if re.search(r"1500\s*ml", body, re.I) else None
        body = clean_space(re.sub(r"\b1500\s*ml\b|\b(?:macerato|dessert|amber wine|non ltrato)\b", " ", body, flags=re.I))
        prod = None
        y = re.search(rf"\s({YEAR})(?:/\d{{2}})*\s", body)
        if y:
            wine, rest = body[:y.start()], body[y.end():]
            rest = re.sub(r"^\((?:[^)]*)\)\s*", "", rest)
            prod = TESTIERE_REG.sub("", rest).strip() or None
            if prod and re.search(r"Etichetta d’artista", prod):
                prod, wine = prod.replace("Etichetta d’artista", "").strip(), wine + " Etichetta d’artista"
        else:
            wine = TESTIERE_REG.sub("", body)
        rows.append(_mk(venue_id, section, wine, prod, s, _price(m.group("p")), year=y.group(1) if y else "", fmt=fmt))
    return rows


PROV_HDR = re.compile(r"^[A-ZÀ-Ý][^\d€]*\((?:[A-Z][a-z]|[A-Z]{2})\)$")


def b14_corone(venue_id: str, raw: bytes) -> list[WineRow]:
    """602 Alle Corone: 'Producer (Vr)' heading, 'wine D.O.C  2023  78,00', grapes in (...).
    The 'Vino al bicchiere' block, birre and acqua skipped."""
    sec = _secp(rf"^(?:vin[oi]|bollicine|metodo|prosecco|champagne|birre|acqua|distillat|grapp)\b.* - ", 80)
    pages = _text_of(raw).split("\f")
    text = "\f".join(p for p in pages if not re.search(r"al bicchiere", p, re.I))   # page 1: glasses
    rows = _engine(venue_id, text, prod_idx=None,
                   sec=lambda s: sec(s) and bool(re.search(TYPE_WORDS + r"|bicchiere|birre|acqua|distillat|grapp", s, re.I)),
                   header=lambda s: bool(PROV_HDR.match(s)), hdr_map=lambda s: re.sub(r"\s*\([^)]*\)$", "", s),
                   skip_sec=re.compile(r"bicchiere|birre|acqua|distillat|grapp", re.I))
    for r in rows:
        r.wine = r.wine[:1].upper() + r.wine[1:]
    return [r for r in rows if not PROV_HDR.match(r.wine)]


def _strip_az(p: str | None) -> str | None:
    if not p:
        return p
    return _tidy(re.sub(r"^(?:Az(?:ienda)?\.?\s*Agr(?:ic(?:ola)?)?\.?|Azienda Vinicola|Azienda Agricola|Az\.|Soc\.\s*Agr\.?)\s+",
                        "", p.strip(), flags=re.I)) or None


def b14_monaco(venue_id: str, raw: bytes) -> list[WineRow]:
    """603 Grand Canal (Hotel Monaco): 'Wine   [ml 750 |] 160 €', then grapes and 'Producer - Place' lines
    (the producer is the first non-grape part of the last line before the next wine). 'ml 375' skipped."""
    lines = [ln.strip() for ln in _lines(_text_of(raw)) if ln.strip()]
    rx = re.compile(r"^(?P<w>.+?)\s{2,}(?:ml\s*(?P<ml>\d+)\s*\|\s*)?(?P<p>\d{2,5})\s*€$")
    sec_rx = re.compile(rf"^(?=[^a-z]*$).*(?:CHAMPAGNE|PROSECCO|SPUMANTI|BIANCHI|ROSSI|ROSATI|ROS[EÉ]|DOLCI|DESSERT|"
                        rf"VINI|MAGNUM|BOLLICINE)")
    rows: list[WineRow] = []
    section = "?"
    pending = None
    def flush(extra):
        if not pending:
            return
        prod = None
        for ln in reversed(extra):
            segs = [x.strip() for x in re.split(r"\s+-\s*|\s*-\s+", ln) if x.strip()]
            segs = [x for x in segs if not GRAPE_RX.search(x) and not re.search(r"^(?:Glera|Durella|Corvina|Molinara|"
                    r"Oseleta|Croatina|Dindarella|Carmenere|Ribolla|Picolit|Incrocio)", x)]
            if segs:
                prod = segs[0]
                break
        w, price, ml, raw_s = pending
        rows.append(_mk(venue_id, section, w, _strip_az(prod), raw_s, price, fmt=_fmt_of(w)))
    extra: list[str] = []
    for s in lines:
        m = rx.match(s)
        if m and "|" not in m.group("w"):
            flush(extra)
            extra = []
            pending = None
            if m.group("ml") in ("375", "500") or _is_glass(section):
                continue
            pending = (m.group("w"), _price(m.group("p")), m.group("ml"), s)
            continue
        if sec_rx.match(s) and len(s) < 50:
            flush(extra)
            extra, pending = [], None
            section = s
            continue
        if re.match(r"^ml\s*\d+\s*\|", s):
            continue
        extra.append(s)
    flush(extra)
    return [r for r in rows if not re.search(r"acqua|water", r.wine, re.I)]


def _caps_prefix(s: str) -> str:
    toks = s.split()
    out = []
    for i, t in enumerate(toks):
        if t.upper() == t and re.search(r"[A-ZÀ-Ý]", t) and not (i == len(toks) - 1 and re.fullmatch(r"\(?[A-Z]{2}\)?", t)) \
                or t in ("&", "-", "499"):
            out.append(t)
        else:
            break
    return " ".join(out) or s


def b14_gondolieri(venue_id: str, raw: bytes) -> list[WineRow]:
    """604 Ai Gondolieri: 'CA’ RUGATE Montecchi di Crosara VR' heading, 'SOAVE DOC 2025   48', grapes below.
    Category titles are letter-spaced ('V I N I  B I A N C H I'); regions in capitals are ignored."""
    def sec(s):
        return len(s.split()) >= 4 and all(len(t) == 1 for t in s.split()) or bool(re.match(r"^FRANCE CHAMPAGNE$", s))
    rows = _engine(venue_id, _text_of(raw).replace("CARTA DEI VINI", ""), prod_idx=None,
                   sec=lambda s: sec(s) or bool(re.search(r"al calice|by glass", s, re.I)),
                   header=lambda s: bool(re.match(r"^[A-ZÀ-Ý0-9][A-ZÀ-Ý0-9’'&.\- ]+\s+[A-ZÀ-Ý][a-zà-ÿ’']", s))
                   and not PRICE_END.search(s),
                   hdr_map=lambda s: _soft_title(_caps_prefix(s)), skip_sec=re.compile(r"calice|glass", re.I))
    for r in rows:
        r.section = re.sub(r"^(VINI|BOLLICINE|FRANCE)(?=\S)", r"\1 ", r.section.replace(" ", "")).replace("DADESSERT", "DA DESSERT")
        r.wine = _soft_title(r.wine)
    return [r for r in rows if not re.search(r"acqua|water|glass", r.wine, re.I)]


def b14_magazen(venue_id: str, raw: bytes) -> list[WineRow]:
    """607 El Magazen: 'wine D.O.C 2018 (grapes)  producer  region  [glass]  bottle'. Birre/acqua skipped."""
    text = re.sub(r"\s{2,}Produttore\s+Regione", "", _text_of(raw))
    rows = _engine(venue_id, text, prod_idx=-1, drop_idx=-1, glass_last=True,
                   sec=_secp(r"^[A-Z][\w ]+ - [A-Z]", 80), skip_sec=re.compile(r"birr|beer|acqua|water|calic", re.I))
    for r in rows:
        r.wine = r.wine[:1].upper() + r.wine[1:]
        r.producer = r.producer.title() if r.producer and r.producer == r.producer.lower() else r.producer
    return rows


def b14_raffaele(venue_id: str, raw: bytes) -> list[WineRow]:
    """608 Da Raffaele: 'Wine d.o.c.  [zone]  Producer  e 38,00' ('e' is the euro sign); 0,375 skipped,
    as are house wine, aperitifs, beer, spirits, soft drinks and coffee."""
    rows = _engine(venue_id, _text_of(raw), prod_idx=-1, price_rx=re.compile(rf"(?:€|(?<=\s)e)\s*{EUR}\s*$"), wrap=True,
                   sec=_secp(r"^(?:VINI|BOLLICINE|CHAMPAGNE|SPUMANTI|APERITIV|BIRR|LIQUOR|BIBITE|CAFFETTERIA|DISTILLAT|"
                             r"GRAPP|AMARI|DIGESTIV|VINO DELLA CASA|DESSERT)"),
                   skip_sec=re.compile(r"della casa|aperitiv|birr|liquor|bibite|caff|distillat|grapp|amari|digestiv", re.I))
    return rows


def b14_dacarla(venue_id: str, raw: bytes) -> list[WineRow]:
    """609 Osteria da Carla: 'Azienda Agricola X' heading, 'Wine D.O.C. ’25 ……… € 30', 'grapes vol.13°' below."""
    rows = _engine(venue_id, _text_of(raw), prod_idx=None, sec=_caps_type_sec,
                   header=lambda s: s != s.upper() and not re.search(r"vol\.?\s*\d|€|\d{2}°", s) and len(s) < 70,
                   hdr_map=_strip_az)
    return rows


REGION_NAMES = re.compile(r"^(?:veneto|friuli(?: venezia giulia)?|emilia(?: romagna)?|lombardia|piemonte|toscana|trentino|"
                          r"alto adige|sicilia|sardegna|campania|puglia|lazio|marche|abruzzo|umbria|liguria|calabria|"
                          r"basilicata|molise|valle d.aosta|loira|loire|borgogna|champagne|alsazia|jura|bordeaux|rodano)$",
                          re.I)


def b14_diningroom(venue_id: str, raw: bytes) -> list[WineRow]:
    """619 Dining Room: '“Label” Wine, Producer, Place (UD)   2018   45' (comma-separated, place last)."""
    rows = _engine(venue_id, _text_of(raw), prod_idx=None, sec=_caps_type_sec, wrap=True)
    out = []
    for r in rows:
        segs = [x.strip() for x in r.wine.split(",") if x.strip()]
        prod = None
        if len(segs) >= 3:
            prod, segs = segs[-2], segs[:-2]
        elif len(segs) == 2 and not REGION_NAMES.match(re.sub(r"\s*\(.*", "", segs[1])):
            prod, segs = re.sub(r"\s*\([A-Z]{2}\).*$", "", segs[1]), segs[:1]
        elif len(segs) == 2:
            segs = segs[:1]
        r.wine = _no_vintage(", ".join(segs))
        if prod:
            r.producer = prod
            r.flags = [f for f in r.flags if f != "producer_missing"]
        if re.search(r"bianchi e rossi", r.section, re.I):
            r.section = "Vini"                 # mixed section: the wine name decides red/white
        if re.search(r"magnum", r.section, re.I):
            r.format_ml = 1500
        if not re.search(r"verticale", r.raw, re.I):
            out.append(r)
    return out


def b14_pepenero(venue_id: str, raw: bytes) -> list[WineRow]:
    """620 PepeNero: 'Wine [2022]  Producer  Region  35' (Champagne: 'Wine  grapes  House  110').
    Calici, birre, soft drinks skipped."""
    rows: list[WineRow] = []
    section = "?"
    for ln in _lines(_text_of(raw)):
        s = ln.strip()
        m = re.match(r"^(?P<b>.+?)\s{2,}(?P<p>\d{1,4})$", s)
        if not m:
            if len(ln) - len(s) >= 3 and len(s) < 60:
                section = s
            continue
        if re.search(r"calice|birr|soft|acqua", section, re.I) or ln.startswith("   "):
            continue
        cols = _cols(m.group("b"))
        prod = None
        if re.match(r"champagne", section, re.I) and len(cols) == 3:
            wine, prod = cols[0], cols[2]
        elif len(cols) >= 3:
            wine, prod = " ".join(cols[:-2]), cols[-2]
        elif len(cols) == 2:
            wine = cols[0]
        else:
            continue
        rows.append(_mk(venue_id, section, _no_vintage(wine), prod, s, _price(m.group("p")),
                        year=str(find_vintage(wine) or "")))
    return rows


def b14_cantinetta(venue_id: str, raw: bytes) -> list[WineRow]:
    """683 Cantinetta Venegazzù: 'Producer °°' line, 'Wine  2019  105' (NM = non millesimato).
    The opening pages (index, tasting flights, Coravin glasses) are skipped; MAGNUM pages give 1500 ml."""
    text = _text_of(raw)
    i = text.find("\nCHAMPAGNE")
    text = text[i:] if i > 0 else text
    rows = _engine(venue_id, text, prod_idx=None, min_price=15,
                   sec=lambda s: s == s.upper() and len(s) < 40 and not re.search(r"\d", s) and bool(re.search("[A-Z]{3}", s)),
                   header=lambda s: s != s.upper() and not PRICE_END.search(s) and len(s) < 60,
                   hdr_map=lambda s: _tidy(s.replace("°", "")), skip_sec=re.compile(r"calice|percors|indice", re.I),
                   top_rx=re.compile(r"^(?:CHAMPAGNE|METODO CLASSICO|ANCESTRAL\w*|BIANCHI|ROSSI|ROSATI|ORANGE|MACERATI|"
                                     r"DOLCI|PASSITI|MAGNUM|INDICE|VINI AL CALICE)$"))
    for r in rows:
        r.wine = _tidy(r.wine.replace("°", ""))
        if re.search(r"magnum", r.section, re.I):
            r.format_ml = 1500
    return rows


def b14_busatto(venue_id: str, raw: bytes) -> list[WineRow]:
    """685 Busatto: read with pdftotext -raw (the layout mode letter-spaces the producer names):
    'Producer' line, 'Wine DOCG ....... 40', '100% Glera' below; sections in capitals."""
    text = _pdf_text(raw, layout="raw") if raw[:5] == b"%PDF-" else raw.decode("utf-8", "replace")
    return _engine(venue_id, text, prod_idx=None, sec=lambda s: s == s.upper() and len(s) < 40 and not re.search(r"\d", s),
                   header=lambda s: not re.search(r"%|\d", s) and s != s.upper() and len(s) < 50,
                   skip_sec=re.compile(r"calic|distillat|grapp|birr", re.I),
                   top_rx=re.compile(r"^(?:METODO|VINI|CHAMPAGNE|BOLLICINE|SPUMANTI|DOLCI|PASSITI|MAGNUM)"))


def b14_alfredo(venue_id: str, raw: bytes) -> list[WineRow]:
    """687 Alfredo: 'Wine Doc - PRODUCER - Region   [24 mesi]   28,00 €' (price sometimes on the next line).
    Cocktails and the 'al calice' selection at the top are skipped: bottles start at 'Le Nostre Bolle'."""
    lines = [ln.strip() for ln in _lines(_text_of(raw)) if ln.strip()]
    rows: list[WineRow] = []
    on, section = False, "?"
    rx = re.compile(r"^(?P<w>.+?)\s+[-–]\s+(?P<p>[A-ZÀ-Ý0-9’'&.\s]{3,}?)\s+[-–]\s+(?P<r>[^€]+?)(?:\s{2,}.*)?$")
    for i, s in enumerate(lines):
        if re.match(r"^Le Nostre Bolle", s, re.I):
            on = True
        if not on:
            continue
        if re.match(r"^(?:Charmat|Metodo Classico|Champagne|I Nostri \w+|I Rossi|I Bianchi|Le nostre selezioni|"
                    r"Distillati|Grappe|Amari|Rum|Whisky|Cognac)\b", s, re.I) and "€" not in s:
            section = s
            continue
        m = rx.match(s)
        if not m or re.search(r"distillat|grapp|amari|whisk|rum\b|cognac", section, re.I):
            continue
        pm = re.search(rf"{EUR}\s*€", s) or next((re.search(rf"{EUR}\s*€", t) for t in lines[i + 1:i + 3]
                                                   if re.search(rf"{EUR}\s*€", t) and not rx.match(t)), None)
        if not pm:
            continue
        rows.append(_mk(venue_id, section, _no_vintage(m.group("w")), _soft_title(m.group("p").strip()), s,
                        _price(pm.group(1)), year=str(find_vintage(m.group("w")) or "")))
    return rows


def b14_magazzini(venue_id: str, raw: bytes) -> list[WineRow]:
    """689 Magazzini del Grano: 'PRODUCER' (capitals; the region line above it is overwritten),
    'Wine 2015 Trento DOC Brut   42', '(grapes - mesi)'. Glasses ('5cl' dessert wines) skipped."""
    rows = _engine(venue_id, _text_of(raw), prod_idx=None,
                   sec=_secp(r"^(?:bollicine|vini|champagne|spumanti)\b"), wrap=True,
                   header=lambda s: _upper_hdr(s) and not re.match(r"^(?:BOLLICINE|VINI)\b", s),
                   hdr_map=lambda s: _soft_title(s), skip_sec=re.compile(r"\d\s*cl|calic|mescita", re.I))
    return rows


def _prod_above(venue_id: str, text: str, row_rx, is_sec, skip_sec, fmt_sec=None) -> list[WineRow]:
    """'Producer' line, then 'Wine ... price' rows, each followed by a grapes line. A line just before a
    row is its producer unless it directly follows a row and reads like grapes."""
    lines = [ln.strip() for ln in _lines(text) if ln.strip()]
    is_row = [bool(row_rx.match(s)) for s in lines]
    rows: list[WineRow] = []
    section, prod = "?", None
    for i, s in enumerate(lines):
        if is_row[i]:
            m = row_rx.match(s)
            if skip_sec.search(section):
                continue
            w = m.group("w")
            y = m.groupdict().get("y") or ""
            fmt = (fmt_sec(section) if fmt_sec else None) or _fmt_of(w)
            rows.append(_mk(venue_id, section, _strip_fmt(_no_vintage(w.replace("*", " "))), prod, s,
                            _price(m.group("p")), year=_year_text(y) if y else str(find_vintage(w) or ""), fmt=fmt))
            continue
        if is_sec(s):
            section, prod = s, None
            continue
        nxt_row = i + 1 < len(lines) and is_row[i + 1]
        after_row = i > 0 and is_row[i - 1]
        if nxt_row and not (after_row and GRAPE_RX.search(s)):
            prod = s
    return rows


def b14_vero(venue_id: str, raw: bytes) -> list[WineRow]:
    """691 VeRo: 'Producer', 'Wine [2015]   550', grapes below. Glasses (and '*' Coravin), mezze bottiglie,
    the hotel-group selection and water skipped; magnums skipped as Paolo asked."""
    rx = re.compile(rf"^(?P<w>.*?[A-Za-zÀ-ÿ”)’.].*?)\s{{2,}}(?:(?P<y>{YEAR})\s{{2,}})?(?P<p>\d{{2,5}})$")
    secs = re.compile(r"^(?:Selezione al calice|Mezze Bottiglie|Selezione VRetreats|Champagne|Metodo Classico|Prosecco|"
                      r"Vini Bianchi|Vini Ros[eéè]’?|Vini Rossi|Vini Dessert|Acque|Magnum|Grandi Formati)$", re.I)
    text = _text_of(raw)
    i = text.find("\nSelezione VRetreats")                # glasses and half bottles come before it
    rows = _prod_above(venue_id, text[i:] if i > 0 else text, rx, lambda s: bool(secs.match(s)),
                       re.compile(r"calice|mezze|vretreats|acque|magnum|grandi", re.I))
    return [r for r in rows if r.format_ml == 750 and "*" not in r.raw and not re.match(rf"^{YEAR}\b", r.producer or "")]


def b14_plenus(venue_id: str, raw: bytes) -> list[WineRow]:
    """1619 Plenus: '“BOLLINGER” AY' producer line, then 'Wine - grapes   2018   €   225,00'. The category is
    the (letter-spaced) first line of the page where it starts. '*' = referenza terminata, skipped."""
    pages = _text_of(raw).split("\f")
    out = []
    for pg in pages:
        first = next((ln.strip() for ln in pg.splitlines() if ln.strip()), "")
        flat = re.sub(r"\s+", "", first).upper()
        if re.match(r"^(?:NUOVIARRIVI|SPUMANTI|VINI|BIANCHI|ROSSI|ROSATI)", flat) and len(flat) < 40:
            pg = "@@SEC " + flat + "\n" + pg
        out.append(pg)
    rows = _engine(venue_id, "\n".join(out), prod_idx=None, sec=lambda s: s.startswith("@@SEC"),
                   header=lambda s: s.startswith("“"), hdr_map=lambda s: _strip_az(_soft_title(re.sub(r"^“([^”]+)”.*$", r"\1", s))),
                   price_rx=re.compile(rf"€\s*{EUR}\s*$"), skip_line=re.compile(r"^\*|REFERENZA TERMINATA"))
    names = {"NUOVIARRIVI": "Nuovi arrivi", "SPUMANTIITALIANI": "Spumanti italiani", "SPUMANTIFRANCESI": "Champagne",
             "VINIBIANCHIITALIANI": "Vini bianchi italiani", "VINIROSATI": "Vini rosati",
             "VINIROSSIITALIANI": "Vini rossi italiani", "BIANCHIFRANCESI": "Bianchi francesi",
             "BIANCHIDIALTRENAZIONI": "Bianchi di altre nazioni", "ROSSIFRANCESI": "Rossi francesi",
             "ROSSIDIALTRENAZIONI": "Rossi di altre nazioni", "VINIDADESSERTITALIANI": "Vini da dessert",
             "VINIDADESSERTDIALTRE": "Vini da dessert"}
    for r in rows:
        r.section = names.get(r.section.replace("@@SEC ", ""), r.section.replace("@@SEC ", ""))
        if " - " in r.wine:
            r.wine, r.grapes = [x.strip() for x in r.wine.split(" - ", 1)]
        r.wine = _tidy(r.wine.replace("♦", "").replace("◘", ""))
        if r.section == "Nuovi arrivi":
            r.section = "?"
    return rows


def b14_fuorimodena(venue_id: str, raw: bytes) -> list[WineRow]:
    """1620 FuoriModena (two-page spreads, read half by half): 'Producer  Wine  [zone]  [grapes]  2021  60'.
    Top sections end with a dot ('BOLLICINE.', 'ROSSI.'); Mezzine (halves) and Birre skipped,
    Grandi formati read as magnums."""
    text = _halves_text(raw) if raw[:5] == b"%PDF-" else raw.decode("utf-8", "replace")
    rows: list[WineRow] = []
    top = "?"
    rx = re.compile(rf"^(?P<b>.+?)\s{{2,}}(?:(?P<y>{YEAR}|S\.a\.|Metodo Solera|NV)\s{{2,}})?(?P<p>\d{{2,4}})$", re.I)
    for ln in _lines(text):
        s = ln.strip()
        if re.fullmatch(r"[A-Z ]{4,}\.", s):
            top = s.rstrip(".").title()
            continue
        m = rx.match(s)
        if not m or re.search(r"mezzin|birr", top, re.I):
            continue
        cols = _cols(m.group("b"))
        if len(cols) < 2:
            continue
        prod, wine = cols[0], cols[1]
        grapes = cols[-1] if len(cols) >= 3 else None
        fmt = 1500 if re.search(r"formati", top, re.I) else None
        if re.search(r"jeroboam|3\s*l", " ".join(cols), re.I) and fmt:
            fmt = 3000
        rows.append(_mk(venue_id, top, wine.rstrip(","), prod, s, _price(m.group("p")),
                        year=_year_text(m.group("y") or ""), grapes=grapes, fmt=fmt))
    return rows


def b14_ab(venue_id: str, raw: bytes) -> list[WineRow]:
    """596 AB (two-column spreads, read with pdftotext -raw): 'Wine [2021] 80', 'Producer', 'Uve: ...'.
    The English heading under each Italian one ('WHITE WINES', 'CHAMPENOISE SPARKLING WINE') is the section.
    The page of wines by the glass is skipped."""
    text = _pdf_text(raw, layout="raw") if raw[:5] == b"%PDF-" else raw.decode("utf-8", "replace")
    pages = text.split("\f")
    pages = [pg for pg in pages if not re.search(r"VINI AL CALICE|WINES BY THE GLASS", pg)]
    lines = [ln.strip() for pg in pages for ln in pg.splitlines() if ln.strip()]
    rx = re.compile(rf"^(?P<w>.*[A-Za-zÀ-ÿ”].*?)(?:\s+(?P<y>{YEAR}))?\s+(?P<p>\d{{2,4}})$")
    rows: list[WineRow] = []
    section = "?"
    for i, s in enumerate(lines):
        if s == s.upper() and re.search(r"\bWINES?\b", s):
            section = s.title()
            continue
        m = rx.match(s)
        if not m or s == s.upper():
            continue
        prod = lines[i + 1] if i + 1 < len(lines) and not rx.match(lines[i + 1]) else None
        if prod and (prod.startswith("Uve") or prod == prod.upper()):
            prod = None
        grapes = next((t[4:].strip(" :") for t in lines[i + 1:i + 3] if t.startswith("Uve")), None)
        w = m.group("w")
        rows.append(_mk(venue_id, section, _strip_fmt(_no_vintage(w)), prod, s, _price(m.group("p")),
                        year=m.group("y") or "", grapes=grapes, fmt=_fmt_of(w)))
    return rows


B14_TAV_SECS = [(r"^Vn\s*$|^Vn\s+¦?\s*a$", "Vini rari - rossi"), (r"^Vn ianch|^whit in", "Vini bianchi"),
                (r"^Suman|^spaklin", "Spumanti"), (r"^Chaa", "Champagne e Prosecco"), (r"^Metod", "Metodo classico"),
                (r"^Vn Pumat", "Vini bianchi profumati"), (r"^Vn ineal", "Vini bianchi minerali"), (r"^Oang", "Orange wine"),
                (r"^re in|^Vn\s+givan", "Vini rossi"), (r"^I iveneto", "Vini rossi del Veneto"),
                (r"^L Tcan", "Vini rossi toscani"), (r"^I i e", "Vini rossi italiani"), (r"^Vn at", "Vini rosati")]


def b14_tavernetta(venue_id: str, raw: bytes) -> list[WineRow]:
    """618 La Tavernetta: 'PRODUCER  Wine - Denomination  2019  € 200,00', grapes and village below.
    The headings use a font pdftotext reads only in part ('Vn ianch' = Vini bianchi); they are mapped."""
    rows: list[WineRow] = []
    section = "?"
    rx = re.compile(rf"^(?P<pr>[A-ZÀ-Ý0-9’'&.\- ]{{2,}}?)\s{{2,}}(?P<w>.+?)\s{{2,}}(?:(?P<y>{YEAR}(?:/\d\d)?|s\.a\.)\.?\s{{2,}})?"
                    rf"€\s*(?P<p>\d[\d.]*)\*?(?:,\d\d)?$")
    for ln in _lines(_text_of(raw)):
        s = ln.strip()
        if "€" not in s:
            flat = re.sub(r"[\ue000-\uf8ff]", "", s)          # glyphs of the heading font with no text
            flat = re.sub(r"\s+", " ", re.sub(r"[.…~¦]{2,}", " ", flat)).strip()
            for pat, name in B14_TAV_SECS:
                if re.search(pat, flat) and len(flat) < 45:
                    section = name
                    break
            continue
        m = rx.match(s)
        if not m:
            continue
        w = m.group("w")
        if re.fullmatch(YEAR, w.split()[-1]) and not m.group("y"):
            y, w = w.split()[-1], " ".join(w.split()[:-1])
        else:
            y = (m.group("y") or "")[:4]
        rows.append(_mk(venue_id, section, _tidy(w.rstrip(" -")), _soft_title(m.group("pr").strip()), s,
                        float(m.group("p").replace(".", "")), year=y if re.fullmatch(YEAR, y) else ""))
    return rows


def b14_vecioportal(venue_id: str, raw: bytes) -> list[WineRow]:
    """1637 Al Vecio Portal: 'Producer Wine 2018 - ( grapes )   37.00' — producer and wine share one
    column with no separator, so the producer is left empty. The opening 'al calice' block is skipped."""
    text = _text_of(raw)
    i = text.find("Vini Frizzanti")
    text = text[i:] if i > 0 else text
    rows: list[WineRow] = []
    section = "?"
    for ln in _lines(text):
        s = ln.strip()
        if re.match(r"^(?:Vini|Bollicine|Champagne|Frizzanti|Spumanti|Orange|Macerati|Passiti|Dolci)\b", s) \
                and not re.search(r"\d+[.,]\d\d$", s):
            section = _tidy(re.sub(r"\s{2,}.*", "", s))
            continue
        m = re.match(r"^(?P<b>.+?)\s{2,}(?P<p>\d{2,4})[.,]00$", s)
        if not m or re.search(r"calice", section, re.I):
            continue
        body = " ".join(_cols(m.group("b")))
        grapes = None
        g = re.search(r"-?\s*\(([^)]*)\)?\s*\)?\s*$", body)
        if g:
            grapes, body = _tidy(g.group(1).replace("&", ",")).strip(" ,"), body[:g.start()]
        body = _tidy(body.rstrip(" -"))
        rows.append(_mk(venue_id, section, _no_vintage(body), None, s, float(m.group("p")),
                        year=str(find_vintage(body) or ""), grapes=grapes or None))
    return rows


def b14_artisti(venue_id: str, raw: bytes) -> list[WineRow]:
    """1692 Ai Artisti: 'Producer - Wine - grapes (Region)   2020   40€'; sometimes a 'Producer - Village'
    line heads rows without producer. Glasses, aperitifs, soft drinks and beers before 'Bolle Italiane'
    are skipped; 'Grandi Formati' read as magnums."""
    text = _text_of(raw)
    i = text.find("Bolle Italiane")
    text = text[i:] if i > 0 else text
    rows: list[WineRow] = []
    top, sub, hdr = "Bolle Italiane", "", None
    rx = re.compile(rf"^(?P<b>.+?)\s{{2,}}(?:(?P<y>{YEAR})\s{{2,}})?(?P<p>\d{{2,4}}(?:,\d\d?)?)\s*€$")
    for ln in _lines(text):
        s = ln.strip()
        if not s:
            continue
        m = rx.match(s)
        if not m:
            if "€" in s:
                continue
            if ln.startswith("   ") or s.startswith("Bolle Italiane"):
                top, sub, hdr = s.split(" / ")[0], "", None
            elif " - " in s:
                hdr = s.split(" - ")[0].strip()
            else:
                sub, hdr = s, None
            continue
        body = re.sub(r"\s*\([^)]*\)\s*$", "", m.group("b")).strip()
        parts = [x.strip() for x in re.split(r"\s+-\s*|\s*-\s+", body) if x.strip()]
        if hdr:
            prod, wine = hdr, parts[0]
            rest = parts[1:]
        elif len(parts) >= 2:
            prod, wine, rest = parts[0], parts[1], parts[2:]
        else:
            prod, wine, rest = None, parts[0], []
        fmt = 1500 if re.search(r"grandi formati", top, re.I) else None
        section = f"{top} / {sub}" if sub else top
        if re.search(r"bianchi e rosati", section, re.I):    # one list: the rosés say so in the name
            section = re.sub(r"(?i)bianchi e rosati", "Rosati" if re.search(r"ros[ae]t|ros[ée]\b", body, re.I)
                             else "Bianchi", section)
        rows.append(_mk(venue_id, section, wine, prod, s, _price(m.group("p")), year=m.group("y") or "",
                        grapes=", ".join(rest) or None, fmt=fmt))
    return rows


def b14_dabiasio(venue_id: str, raw: bytes) -> list[WineRow]:
    """1621 Da Biasio (wines at the end of the menu PDF): 'Producer  Wine ’22  [place]  [€ 40,00]',
    then 'Vitigni: ...  € 30,00'. Food and the glasses come before 'I Vini da Dessert' and are skipped;
    half bottles (0,375) skipped."""
    text = _text_of(raw)
    i = text.find("I Vini da Dessert")
    lines = [ln for ln in _lines(text[i:] if i > 0 else text) if ln.strip()]
    rows: list[WineRow] = []
    top, cur = "Vini da dessert", None
    pr = re.compile(rf"€\s*{EUR}\s*$")

    def flush(price):
        nonlocal cur
        if cur:
            prod, wine, grapes, raw_s = cur
            if not HALF_RX.search(wine) and not re.search(r"0,375|375\s*ml", wine):
                fmt = 1500 if re.search(r"magnum", prod + wine, re.I) else None
                prod = _tidy(re.sub(r"\(magnum\)", "", prod, flags=re.I))
                wine = re.sub(r"\s*\((?:NATURALE|BIO\w*)\)", "", wine, flags=re.I)
                y = re.search(r"[’‘'](\d\d)\b", wine)
                year = ("20" if int(y.group(1)) <= 30 else "19") + y.group(1) if y else ""
                wine = _tidy(re.sub(r"\s*[’‘']\d\d\b", "", wine))
                rows.append(_mk(venue_id, top, wine, prod, raw_s, price, year=year, grapes=grapes, fmt=fmt))
        cur = None

    for ln in lines:
        s = ln.strip()
        cols = _cols(s)
        pm = pr.search(s)
        if re.match(r"^(?:I Vini|Vini|Spumanti)\b", s) and not pm:
            top, cur = s, None
            continue
        if re.match(r"^(?:Vitigni|Uvaggio)", s):
            if cur:
                cur = (cur[0], cur[1], _tidy(re.sub(r"^(?:Vitigni|Uvaggio)\s*:+\s*", "", pr.sub("", cols[0]))), cur[3])
                if pm:
                    flush(_price(pm.group(1)))
            continue
        if len(cols) >= 2 and not ln.startswith("   "):
            cur = (cols[0], cols[1], None, s)
            if pm:
                flush(_price(pm.group(1)))
            continue
        if pm and cur:
            flush(_price(pm.group(1)))
    return rows


B14_SAFETABLE_SKIP = re.compile(r"calice|analcolic|biologic|biodinamic|naturali|sommelier|^winelist$|^menu-")


def b14_safetable(venue_id: str, raw: bytes) -> list[WineRow]:
    """592 Gio's (SafeTable WordPress): list_url is the site's wp-json pages endpoint, one request for the
    ~40 pages. Items: menu_title 'Wine 2022', menu_price '€ 90', menu_excerpt 'Producer – grapes'.
    Glasses, soft drinks and the cross-cutting pages (organic, biodynamic, sommelier's pick) are skipped;
    a wine listed on two pages is kept once."""
    import html as _html
    import json
    pages = json.loads(raw.decode("utf-8", "replace"))
    pages.sort(key=lambda p: (p.get("slug") == "vini-orange", p.get("slug", "")))
    rows: list[WineRow] = []
    seen = set()
    for pg in pages:
        slug = pg.get("slug", "")
        if B14_SAFETABLE_SKIP.search(slug):
            continue
        title = _tidy(_html.unescape(pg.get("title", {}).get("rendered", "")))
        soup = _soup(pg.get("content", {}).get("rendered", "").encode("utf-8"))
        sub = ""
        for el in soup.find_all(["h2", "h3", "h4", "div"]):
            if el.name != "div":
                if not el.find(class_="menu_title"):
                    sub = _tidy(el.get_text(" ", strip=True))
                continue
            if "menu_content_classic" not in (el.get("class") or []):
                continue
            t, pr, ex = (el.find(class_=c) for c in ("menu_title", "menu_price", "menu_excerpt"))
            if not t or not pr:
                continue
            name = _tidy(t.get_text(" ", strip=True))
            excerpt = _tidy(ex.get_text(" ", strip=True)) if ex else ""
            price = _price(pr.get_text(" ", strip=True).replace("€", ""))
            if re.search(r"\b(?:37[.,]?5|50)\s*cl\b|\b(?:375|500)\s*ml", name + " " + excerpt, re.I):
                continue
            key = (name.lower(), price)
            if key in seen:
                continue
            seen.add(key)
            parts = [x.strip() for x in re.split(r"\s*[–-]\s+|\s+[–-]\s*", excerpt) if x.strip()]
            prod = parts[0] if parts else None
            fmt = None
            m = re.search(r"(\d{4})\s*ml", excerpt)
            if m:
                fmt = int(m.group(1))
                parts = [x for x in parts if not re.fullmatch(r"\d{4}\s*ml", x)]
            grapes = ", ".join(parts[1:]) or None
            fmt = fmt or _fmt_of(name)
            wine = _strip_fmt(_no_vintage(name))
            if wine == wine.upper():
                wine = _soft_title(wine)
            sub_it = {"classic method": "Metodo classico", "white wine": "Vini bianchi", "red wine": "Vini rossi",
                      "rosé wine": "Vini rosati"}.get(sub.lower(), sub)
            section = f"Grandi formati / {sub_it}" if sub and re.search(r"grandi formati", title, re.I) else title
            rows.append(_mk(venue_id, section, wine, prod, f"{name} | {excerpt}", price,
                            year=str(find_vintage(name) or ""), grapes=grapes, fmt=fmt))
    return rows


def b14_amarone(venue_id: str, raw: bytes) -> list[WineRow]:
    """594 All'Amarone (menu.allamarone.com/wine-list): section[data-section-title] > div.amr-wine with
    __name, __producer, __vintage, grapes in __details, __price. The glasses are on another page."""
    soup = _soup(raw)
    rows: list[WineRow] = []
    for sec in soup.select("section[data-section-title]"):
        title = sec["data-section-title"]
        for w in sec.select("div.amr-wine"):
            g = lambda c: _tidy(w.select_one(c).get_text(" ", strip=True)) if w.select_one(c) else ""
            name, price = g(".amr-wine__name"), g(".amr-wine__price")
            if not name or not price or re.search(r"dealcol|analcol|0[.,]0\s*%", name, re.I):
                continue
            vint = g(".amr-wine__vintage")
            fmt = _fmt_of(name)
            if re.search(r"\b(?:37[.,]5\s*cl|375\s*ml|0[.,]375)", name, re.I):
                continue
            rows.append(_mk(venue_id, title, _strip_fmt(_no_vintage(name)), g(".amr-wine__producer") or None,
                            f"{name} | {price}", _price(price.replace("€", "")),
                            year=_year_text(vint) if vint else str(find_vintage(name) or ""),
                            grapes=g(".amr-wine__details") or None, fmt=fmt))
    return rows


B14_BANCOGIRO_MODALS = {"modal-vini-bianchi": "Vini bianchi", "modal-vini-rossi": "Vini rossi", "modal-bollicine": ""}


def b14_bancogiro(venue_id: str, raw: bytes) -> list[WineRow]:
    """597 Bancogiro (home page modals with wpDataTables): rows 'Wine ’25 | Producer | € 25,00', then
    '(grapes)' or a 'Magnum 1,5l' line. Each table is read once (one is shown under two regions);
    the kitchen menu and the beer table (no accordion heading) are skipped."""
    soup = _soup(raw)
    rows: list[WineRow] = []
    seen = set()
    for t in soup.find_all("table", id=re.compile(r"^wpdtSimpleTable")):
        modal = t.find_parent(class_="gst-modal")
        acc = t.find_parent(class_="gst-accordion-panel")
        mid = modal.get("id") if modal else None
        if mid not in B14_BANCOGIRO_MODALS or not acc or t["id"] in seen:
            continue
        seen.add(t["id"])
        region = _tidy(acc.find(class_="gst-accordion-title").get_text(" ", strip=True))
        top = B14_BANCOGIRO_MODALS[mid]
        section = f"{top} / {region}" if top else region
        cur = None
        for tr in t.find_all("tr"):
            cells = [_tidy(td.get_text(" ", strip=True)) for td in tr.find_all("td")]
            cells += [""] * (3 - len(cells))
            if "€" in cells[2] and cells[0]:
                wine = cells[0]
                y = re.search(r"[’‘'](\d\d)\b", wine)
                year = ("20" if int(y.group(1)) <= 30 else "19") + y.group(1) if y else str(find_vintage(wine) or "")
                wine = _tidy(re.sub(r"\s*[’‘']\d\d\b", "", _no_vintage(wine)))
                cur = _mk(venue_id, section, wine, cells[1] or None, " | ".join(cells), _price(cells[2].replace("€", "")),
                          year=year, fmt=_fmt_of(cells[0]))
                rows.append(cur)
            elif cur and cells[0] and not cells[2]:
                if re.search(r"magnum|magum|1[.,]5\s*l", cells[0], re.I):
                    cur.format_ml = 1500
                elif cells[0].startswith("(") and not cur.grapes:
                    cur.grapes = cells[0].strip("() ")
    return rows


def b14_aipini(venue_id: str, raw: bytes) -> list[WineRow]:
    """621 Ai Pini: schema.org Menu in JSON-LD; item description 'Producer · 2018 | senza annata · grapes · zone'.
    Beers and dessert wines by the glass skipped."""
    import json
    soup = _soup(raw)
    rows: list[WineRow] = []

    def walk(node, sec):
        if isinstance(node, list):
            for x in node:
                walk(x, sec)
            return
        if not isinstance(node, dict):
            return
        t = node.get("@type")
        if t in ("Menu", "MenuSection"):
            name = node.get("name") or sec
            for k in ("hasMenuSection", "hasMenuItem"):
                walk(node.get(k), name if t == "MenuSection" else sec)
            return
        if t == "MenuItem":
            if re.search(r"birr|beer|calice|glass|acqu|caff", sec or "", re.I):
                return
            name = _tidy(node.get("name") or "")
            desc = [x.strip() for x in (node.get("description") or "").split("·")]
            offers = node.get("offers") or {}
            if isinstance(offers, list):
                offers = offers[0] if offers else {}
            price = float(offers["price"]) if offers.get("price") not in (None, "") else None
            if re.search(r"calice|\bcl\b|0[.,]375|375\s*ml", name + " " + " ".join(desc), re.I):
                return
            prod = desc[0] if desc and desc[0] else None
            year = next((d for d in desc[1:2] if re.fullmatch(YEAR, d)), "")
            grapes = desc[2] if len(desc) > 2 else None
            rows.append(_mk(venue_id, sec or "?", _strip_fmt(_no_vintage(name)), prod,
                            f"{name} | {node.get('description')} | {price}", price, year=year or str(find_vintage(name) or ""),
                            grapes=grapes, fmt=_fmt_of(name)))
            return
        for v in node.values():
            if isinstance(v, (dict, list)):
                walk(v, sec)

    for sc in soup.select('script[type="application/ld+json"]'):
        try:
            walk(json.loads(sc.string or sc.get_text()), None)
        except ValueError:
            continue
    return rows


def b14_lataverna(venue_id: str, raw: bytes) -> list[WineRow]:
    """682 La Taverna (Shopify, vendor = producer): the generic Shopify reader, then as Paolo asked no
    gastronomy, vermouth/aromatised wines, gift packs (ASTUCCIATO, CASSA LEGNO, confezioni) and no magnum
    that repeats a 75 cl wine. The producer and vintage are taken out of the title."""
    from .shops import shopify_vendor
    rows = []
    for r in shopify_vendor(venue_id, raw):
        t = r.wine
        if r.section == "Vini" or re.search(r"vermouth|aromatizzat|astucciat|cassa legno|confezion|cofanett|\bkit\b|"
                                            r"\bbox\b|\d+\s*(?:g|kg)\b", t, re.I):
            continue
        if r.producer and t.lower().startswith(r.producer.lower() + " "):
            t = t[len(r.producer) + 1:]
        t = re.sub(r"\s*-\s*\d+\s*ml\b|\bMagnum\b", " ", t, flags=re.I)
        r.wine = _tidy(_no_vintage(t))
        rows.append(r)
    std = {(r.wine.lower(), (r.producer or "").lower()) for r in rows if r.format_ml == 750}
    return [r for r in rows if r.format_ml != 1500 or (r.wine.lower(), (r.producer or "").lower()) not in std]


def _woo_pages_fetch(list_url: str) -> bytes:
    """A WooCommerce category followed page by page (a.next.page-numbers); only the li.product items are kept."""
    url, out, seen = list_url, [], set()
    sess = requests.Session()
    for _ in range(30):
        soup = _soup(_pget(url, sess).content)
        for li in soup.select("li.product"):
            pid = next((c for c in li.get("class", []) if c.startswith("post-")), None)
            if pid not in seen:
                seen.add(pid)
                out.append(str(li))
        nxt = soup.select_one("a.next.page-numbers")
        if not nxt or not nxt.get("href"):
            break
        url = nxt["href"]                  # _pget waits >= 1.5 s between requests
    return ("<html><body><ul>" + "".join(out) + "</ul></body></html>").encode()


B14_BON_CATS = {"vini-rossi": "Vini rossi", "vini-bianchi": "Vini bianchi", "vini-rosati": "Vini rosati",
                "vini-spumanti": "Spumanti", "vini-frizzanti-col-fondo": "Frizzanti col fondo",
                "vini-macerati-orange": "Orange / macerati"}


def b14_bon(venue_id: str, raw: bytes) -> list[WineRow]:
    """686 BON Enobottega: WooCommerce loop 'Wine [2019] – Producer', '€ 25,00'. Sold-out products
    ('outofstock') skipped, as Paolo asked; beer, cider and food are in other categories."""
    soup = _soup(raw)
    rows: list[WineRow] = []
    for li in soup.select("li.product"):
        cls = li.get("class", [])
        if "outofstock" in cls or any(re.search(r"birr|sidr|gastronom", c) for c in cls):
            continue
        h = li.select_one(".woocommerce-loop-product__title")
        pe = li.select_one(".price")
        if not h:
            continue
        title = _tidy(h.get_text(" ", strip=True))
        wine, _, prod = title.rpartition(" – ") if " – " in title else (title, "", "")
        cat = next((B14_BON_CATS[c[12:]] for c in cls if c.startswith("product_cat-") and c[12:] in B14_BON_CATS), "Vini")
        price = _price(pe.get_text(" ", strip=True).replace("€", "")) if pe else None
        rows.append(_mk(venue_id, cat, _strip_fmt(_no_vintage(wine)), prod or None, title, price,
                        year=str(find_vintage(wine) or ""), fmt=_fmt_of(wine)))
    return rows


def _dash_list(venue_id: str, lines, top_rx, skip_rx=None) -> list[WineRow]:
    """Unpriced HTML lists: capital headings, rows 'Wine [2015] – Producer (grapes)'."""
    rows: list[WineRow] = []
    top, sub = "?", ""
    for s in lines:
        s = _tidy(s)
        if not s:
            continue
        if s == s.upper() and len(s) < 50 and not re.search(r"\s[–-]\s", s):
            if top_rx.search(s):
                top, sub = s, ""
            else:
                sub = s
            continue
        m = re.match(r"^(?P<w>.+?)\s*[–-]\s+(?P<p>[^()]+?)\s*(?:\((?P<g>[^)]*)\)?)?$", s)
        sec = f"{top} / {sub}" if sub and top != "?" else (sub or top)
        if not m or sec == "?" or (skip_rx and skip_rx.search(sec)):
            continue
        w = m.group("w")
        ys = re.findall(YEAR, w)
        rows.append(_mk(venue_id, sec, _tidy(re.sub(rf"\s*{YEAR}(?:\s*/\s*{YEAR})*", " ", w)), m.group("p"), s, None,
                        year=ys[0] if len(ys) == 1 else "", grapes=(m.group("g") or None), fmt=_fmt_of(w)))
    return rows


def b14_dasergio(venue_id: str, raw: bytes) -> list[WineRow]:
    """690 Da Sergio (/vino-2/): no prices; 'Barolo 2015 – Oddero', headings in capitals."""
    soup = _soup(raw)
    for x in soup(["script", "style", "nav", "footer", "header"]):
        x.decompose()
    lines = soup.get_text("\n", strip=True).splitlines()
    return _dash_list(venue_id, lines, re.compile(r"BOLLICINE|VINI|CHAMPAGNE|ROSATI|ROSSI|BIANCHI|DOLCI|PASSITI"),
                      re.compile(r"CALICE|GRAPP|DISTILL|BIRR", re.I))


def b14_ponteottavi(venue_id: str, raw: bytes) -> list[WineRow]:
    """684 Ponte Ottavi (/menu/): 'Wine' / '€ 70,00' / 'Az. Agr. Producer 2019 15%' after the kitchen menu,
    from 'SPUMANTI E CHAMPAGNE' to 'BIRRE'. Entries with no producer line (Paolo: 8) are skipped."""
    soup = _soup(raw)
    for x in soup(["script", "style", "nav", "footer", "header"]):
        x.decompose()
    t = [_tidy(x) for x in soup.get_text("\n", strip=True).splitlines()]
    try:
        a = t.index("SPUMANTI E CHAMPAGNE")
    except ValueError:
        return []
    b = next((k for k in range(a, len(t)) if re.match(r"^(?:BIRRE|DISTILLATI|GRAPPE|AMARI)\b", t[k])), len(t))
    t = t[a:b]
    isp = [bool(re.match(r"^€\s*\d", x)) for x in t]
    rows: list[WineRow] = []
    top, sub, used = "Spumanti e Champagne", "", set()
    for k, x in enumerate(t):
        if isp[k] or k in used:
            continue
        if k + 1 < len(t) and isp[k + 1]:
            continue                                     # a wine name: read at its price line
        if x == x.upper() and not re.search(r"\d", x) and len(x) < 40:
            if re.match(r"^(?:VINI|SPUMANTI|PROSECCHI|CHAMPAGNE)\b", x):
                top, sub = x.title(), ""
            elif x != "-":
                sub = x.title()
    for k, x in enumerate(t):
        if not isp[k] or k == 0:
            continue
        name, prod = t[k - 1], t[k + 1] if k + 1 < len(t) else ""
        if not prod or (k + 2 < len(t) and isp[k + 2]) or re.match(r"^\d+\s*%", prod) or prod == prod.upper() and \
                re.match(r"^(?:VINI|SPUMANTI|PROSECCHI)\b", prod):
            continue
        # section: last heading before the name
        sec = None
        for j in range(k - 2, -1, -1):
            h = t[j]
            if isp[j] or (j + 1 < len(t) and isp[j + 1]) or (j > 0 and isp[j - 1]):
                continue
            if h == h.upper() and not re.search(r"\d", h) and h != "-":
                sec = h.title() if not sec else sec
                if re.match(r"^(?:Vini|Spumanti|Prosecchi|Champagne)\b", h.title()):
                    sec = h.title() if sec == h.title() else f"{h.title()} / {sec}"
                    break
        y = re.findall(YEAR, name + " " + prod)
        fmt = 1500 if re.search(r"magnum", name, re.I) else None
        p = re.sub(r"^(?:Az\.?\s*Agr\.?|Azienda Agricola)\s*", "", prod, flags=re.I)
        p = _tidy(re.sub(rf"\b{YEAR}\b|\d+(?:[.,]\d)?\s*%|\b5 STELLE\b|bottiglia numerata|annata", " ", p, flags=re.I))
        w = _tidy(re.sub(rf"(?i)\bmagnum\b|\bANNO\b|\b{YEAR}\b|\d+(?:[.,]\d)?\s*%", " ", name))
        if w == w.upper():
            w = _soft_title(w)
        rows.append(_mk(venue_id, sec or top, w, p or None, f"{name} | {x} | {prod}", _price(x.replace("€", "")),
                        year=y[0] if y else "", fmt=fmt))
    return rows


def b14_algiubagio(venue_id: str, raw: bytes) -> list[WineRow]:
    """600 Algiubagiò (/menu/): no prices; 'WINE Label, Producer [2016]' under capital headings, inside
    'Vini Bianchi' / 'Vini Rossi' / 'Rosati e da dessert'. The 'CONSIGLIATI' blocks repeat wines and are
    skipped, and so is everything from 'Aperitivi e Cocktails' (gin, cocktails)."""
    soup = _soup(raw)
    for x in soup(["script", "style", "nav", "footer", "header"]):
        x.decompose()
    t = [_tidy(x) for x in soup.get_text("\n", strip=True).splitlines()]
    try:
        a = max(i for i, x in enumerate(t) if x.startswith("Carta dei Vini"))
    except ValueError:
        return []
    rows: list[WineRow] = []
    top, sub, skip = "?", "", False
    for x in t[a + 1:]:
        if x.startswith("Aperitivi") or x.startswith("APERITIVI"):
            break
        if re.fullmatch(r"Vini Bianchi|Vini Rossi|Rosati e da dessert", x):
            top, sub, skip = x, "", False
            continue
        if x == x.upper() and "," not in x:
            skip = "CONSIGLIATI" in x
            if not skip and len(x) > 2 and not re.fullmatch(r"(?:DESSERT )?WINES", x):
                sub = x.rstrip(" /")
            continue
        if skip or "," not in x or top == "?":
            continue
        wine, _, prod = x.rpartition(",")
        ys = re.findall(YEAR, prod + " " + wine)
        prod = _tidy(re.sub(rf"\b{YEAR}\b|^Az\.?\s*Agr\.?\s*|\s*Az\.?\s*Agr(?:icola)?\.?\s*", " ", prod)).strip(" .")
        if re.search(r"\b0[.,]5|0[.,]375|\bmezz", wine, re.I):
            continue
        sec = "Vini rosati" if re.search(r"ROSATI", sub) else "Vini da dessert" if re.search(r"DESSERT", sub) else \
            "Prosecchi" if sub == "PROSECCHI" else (f"{top} / {sub}" if sub else top)
        w = _tidy(re.sub(rf"\b{YEAR}\b", " ", wine))
        rows.append(_mk(venue_id, sec, _soft_title(w) if w.split()[0].isupper() else w, prod or None, x, None,
                        year=ys[0] if len(ys) == 1 else ""))
    return rows


B14_AROMI_TABS = {"tab-champagne": "Champagne", "tab-sparkling": "Sparkling", "tab-white-wines": "White wines",
                  "tab-rose-wines": "Rosé wines", "tab-red-wines": "Red wines", "tab-sweet-wines": "Sweet wines"}


def b14_aromi(venue_id: str, raw: bytes) -> list[WineRow]:
    """605 Aromi (Salient nectar_food_menu_item in tabs): no prices; name, then 'Producer<br>grapes'.
    Only the bottle tabs are read (by-the-glass, beer/grappa/sake and the kitchen tabs are not)."""
    soup = _soup(raw)
    rows: list[WineRow] = []
    for tid, title in B14_AROMI_TABS.items():
        tab = soup.find(id=tid)
        if not tab:
            continue
        sub = ""
        for el in tab.find_all("div"):
            cls = el.get("class") or []
            if "nectar-responsive-text" in cls:
                sub = _tidy(el.get_text(" ", strip=True))
                continue
            if "nectar_food_menu_item" not in cls:
                continue
            n = el.select_one(".item_name")
            d = el.select_one(".item_description")
            if not n:
                continue
            name = _tidy(n.get_text(" ", strip=True))
            parts = [_tidy(x) for x in d.get_text("\n", strip=True).split("\n")] if d else []
            pr = el.select_one(".item_price")
            price = _price(pr.get_text(" ", strip=True).replace("€", "")) if pr and re.search(r"\d", pr.get_text()) else None
            rows.append(_mk(venue_id, f"{title} / {sub}" if sub and sub != title else title, _no_vintage(name),
                            parts[0] if parts else None, f"{name} | {' | '.join(parts)}", price,
                            year=str(find_vintage(name) or ""), grapes=parts[1] if len(parts) > 1 else None))
    return rows


def b14_duemori(venue_id: str, raw: bytes) -> list[WineRow]:
    """688 Due Mori (vini.php): div.vino with .nome, 'Cantina: X', 'Tipologia: grapes'; no prices and no
    sections, so the wine's colour is guessed from its name and grapes (winecat)."""
    soup = _soup(raw)
    rows: list[WineRow] = []
    for v in soup.select("div.vino"):
        n = v.select_one(".nome")
        if not n:
            continue
        name = _tidy(n.get_text(" ", strip=True))
        c = v.select_one(".cantina")
        g = v.select_one(".tipologia")
        prod = _tidy(re.sub(r"^\s*Cantina:\s*", "", c.get_text(" ", strip=True))) if c else None
        grapes = _tidy(re.sub(r"^\s*Tipologia:\s*", "", g.get_text(" ", strip=True))) if g else None
        rows.append(_mk(venue_id, "Vini", _no_vintage(name), prod or None, f"{name} | {prod} | {grapes}", None,
                        year=str(find_vintage(name) or ""), grapes=grapes))
    return rows


REGION_IMPORTERS = {
    "b14_laudatovino": b14_laudatovino,
    "b14_belmond_menu": b14_belmond_menu,
    "b14_doforni": b14_doforni,
    "b14_gigio": b14_gigio,
    "b14_duemori": b14_duemori,
    "b14_aromi": b14_aromi,
    "b14_algiubagio": b14_algiubagio,
    "b14_ponteottavi": b14_ponteottavi,
    "b14_dasergio": b14_dasergio,
    "b14_bon": b14_bon,
    "b14_lataverna": b14_lataverna,
    "b14_aipini": b14_aipini,
    "b14_bancogiro": b14_bancogiro,
    "b14_amarone": b14_amarone,
    "b14_safetable": b14_safetable,
    "b14_dabiasio": b14_dabiasio,
    "b14_artisti": b14_artisti,
    "b14_vecioportal": b14_vecioportal,
    "b14_tavernetta": b14_tavernetta,
    "b14_ab": b14_ab,
    "b14_fuorimodena": b14_fuorimodena,
    "b14_plenus": b14_plenus,
    "b14_vero": b14_vero,
    "b14_magazzini": b14_magazzini,
    "b14_alfredo": b14_alfredo,
    "b14_busatto": b14_busatto,
    "b14_cantinetta": b14_cantinetta,
    "b14_pepenero": b14_pepenero,
    "b14_diningroom": b14_diningroom,
    "b14_dacarla": b14_dacarla,
    "b14_raffaele": b14_raffaele,
    "b14_magazen": b14_magazen,
    "b14_gondolieri": b14_gondolieri,
    "b14_monaco": b14_monaco,
    "b14_corone": b14_corone,
    "b14_testiere": b14_testiere,
    "b14_antinoo": b14_antinoo,
    "b14_assassini": b14_assassini,
    "b14_adriatica": b14_adriatica,
    "b14_venicemart": b14_venicemart,
    "b14_sanmarco": b14_sanmarco,
    "b14_cortesconta": b14_cortesconta,
    "b14_wildner": b14_wildner,
    "b14_rioba": b14_rioba,
    "b14_mercanti": b14_mercanti,
}
REGION_FETCHERS = {
    "b14_multi_pdf": _multi_pdf_fetch,
    "b14_woo_pages": _woo_pages_fetch,
}
