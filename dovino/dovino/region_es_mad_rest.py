"""Madrid restaurants and wine bars (bares de vinos) that publish their carta de vinos online.

Sources are in sources_es_mad_rest.json (ids ``es_mad_``); every importer and fetcher is registered under an
``es_mad_rest_`` name. Prices are EUR as printed ("1.250 €" = 1250, "45,50" = 45.5).

Sections come from the list headings (Espumosos, Blancos, Rosados, Tintos, Generosos, Dulces...) and are kept in
Spanish: winecat reads them for the red/white/sparkling filter. "Por copas" pages, beer, vermouth, spirits,
cocktails and food are skipped; with two prices on a line the first is the glass and the last the bottle.
"""
from __future__ import annotations

import re
from urllib.parse import urljoin

import requests

from .model import WineRow
from .region_extra import _mk, _pdf_lines, _price, _tidy, _upper
from .roma import ProducerSplitter
from .shops import _get
from .textutil import clean_space, strip_accents

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
NUM = r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d{1,4}(?:[.,]\d{1,2})?"
GLASS_MAX = 10.0          # a lone price below this on a two-column list is a glass price

# --------------------------------------------------------------------------- sections
SEC_WORDS = [  # (regex on the accent-free lower-case heading, section name)
    (r"espumos|champagne|cavas?\b|corpin+at|sparkling|burbuja|clàssic penedès|classic penedes|cremant", "Espumosos"),
    (r"generos|jerez|sherry|fortified|manzanilla|montilla", "Generosos"),
    (r"dulce|sweet|postre|licoros|oporto|\bporto\b", "Dulces"),
    (r"naranja|orange|brisad|maceraci", "Orange"),
    (r"rosado|rose wine|\brose\b|clarete", "Rosados"),
    (r"blanco|white", "Blancos"),
    (r"tinto|\bred\b|reds\b", "Tintos"),
]
SKIP_SEC = re.compile(r"(?i)\bcopas?\b|by the glass|glass|cerveza|beer|vermut|vermouth|sidra|cider|licor|destilad|"
                      r"spirit|whisk|ginebra|\bgin\b|\bron\b|rum\b|cognac|brandy|aguardiente|orujo|coctel|cóctel|"
                      r"cocktail|refresco|agua\b|water|cafe|café|infusion|sin alcohol|0,0|maridaje|pairing|armon")


def _n(s: str) -> str:
    return strip_accents(s or "").lower()


def _sec_name(s: str) -> str | None:
    t = _n(s)
    for rx, name in SEC_WORDS:
        if re.search(rx, t):
            return name
    return None


class _Sec:
    """Current section: a kind (Tintos, Blancos...) plus whether we are inside a skipped block (copas, beer)."""

    def __init__(self):
        self.kind, self.skip, self.magnum = "?", False, False

    def heading(self, s: str, allow_skip: bool = True) -> bool:
        """Read a heading line; True when it was one. 'Nuestros magnums' sets the magnum format for the wines
        below it until a main heading ('Blancos de España', 'Generosos'; bare 'Blancos' / 'Tintos' keep it)."""
        if allow_skip and SKIP_SEC.search(s) and not re.search(r"(?i)botell|bottle", s):
            self.skip = True
            return True
        if re.search(r"(?i)\bmagnums?\b", s) and len(s) < 40:
            self.magnum, self.skip = True, False
            return True
        name = _sec_name(s)
        if name and re.match(r"(?i)(d\.?\s?o|a\.?\s?o\.?\s?c?|i\.?g\.?p|v\.?t|doc|aoc|igp|vdp|v\.d\.p)\b", s.strip()) \
                and self.kind != "?" and not re.search(r"(?i)espumos|blanco|tinto|rosado", s):
            return True                            # an appellation ('D.O. Montilla-Moriles') is not a style heading
        if name:
            if not re.fullmatch(r"(?i)(vinos\s+)?(blancos|tintos|rosados|espumosos)", s.strip()):
                self.magnum = False
            self.kind, self.skip = name, False
            return True
        return False


# --------------------------------------------------------------------------- helpers
def _prices(tail: str) -> tuple[float | None, float | None]:
    """'4,25 €   35,00 €' -> (glass 4.25, bottle 35); '36,00 €' -> (None, 36); '4,25 €' alone -> (4.25, None)."""
    vals = [_price(m) for m in re.findall(NUM, tail)]
    vals = [v for v in vals if v]
    if not vals:
        return None, None
    if len(vals) >= 2:
        return vals[-2], vals[-1]
    return None, vals[0]


def _noyear(s: str) -> str:
    """Wine name without its vintage(s): 'Único Reserva Especial (2011-2012-2013)' -> 'Único Reserva Especial'."""
    s = re.sub(rf"\(\s*{YEAR}(?:\s*[-/,y]\s*{YEAR})*\s*\)", " ", s)
    return _tidy(re.sub(rf"(?<![\d.,]){YEAR}(?![\d.,])", " ", s))


def _year(s: str) -> str | None:
    m = re.search(rf"(?<![\d.,]){YEAR}(?!\d|[.,]\d)", s)
    return m.group(0) if m else None


def _magnum(s: str) -> tuple[str, int | None]:
    m = re.search(r"(?i)\(?\b(magnum|mg)\b\.?\)?|\(?\b1[.,]5\s*l(?:itros?|t)?\b\.?\)?", s)
    if m:
        return _tidy(s[:m.start()] + " " + s[m.end():]), 1500
    m = re.search(r"(?i)\(?\b(?:(?:botella|btlla|bot)\.?\s*)?(\d{2}(?:[.,]5)?)\s*cl\.?\)?|\(?\b0[.,](375|5|50|62)\s*l\b\.?\)?", s)
    if m:
        cl = float((m.group(1) or "").replace(",", ".")) if m.group(1) else float("0." + m.group(2)) * 100
        if 30 <= cl < 75:
            return _tidy(s[:m.start()] + " " + s[m.end():]), int(round(cl * 10))
    return s, None


# --------------------------------------------------------------------------- fetcher
# page that links the list -> regex of the list file name; the newest upload (/YYYY/MM/ in the path) wins,
# because these pages keep old links next to the new one.
NEWEST_PDF = {
    "https://restaurantelana.com/": r"WEB-CARTA-LANA-VINOS[^\"']*\.pdf",
}


def newest_pdf_fetch(list_url: str) -> bytes:
    """list_url = the page in NEWEST_PDF: read it (robots checked), follow the newest matching PDF link."""
    s = requests.Session()
    page = _get(list_url, s)
    page.raise_for_status()
    rx = re.compile(NEWEST_PDF[list_url], re.I)
    links = [urljoin(list_url, h) for h in re.findall(r"href=[\"']([^\"']+)[\"']", page.text) if rx.search(h)]
    if not links:
        raise RuntimeError("no wine-list link on the page")

    def age(u: str) -> tuple:
        m = re.search(r"/(20\d\d)/(\d\d)/", u)
        k = re.search(r"-(\d+)\.pdf$", u)
        return (m.group(1), m.group(2)) if m else ("0", "0"), int(k.group(1)) if k else 0

    r = _get(max(links, key=age), s)
    r.raise_for_status()
    return r.content


# --------------------------------------------------------------------------- multi-line items
# 'Wine name 2019 ........ [glass €]  bottle €' followed by detail lines (producer, grapes, D.O.)
ITEM_RX = re.compile(rf"^(?P<name>\S.*?)\s*(?:[.…]{{2,}}[\s.…]*|\t+\s*|\s{{2,}})(?P<tail>(?:(?:{NUM})\s*€?\s*(?:/\s*copa\s*)?"
                     rf"[\s.…/]*){{1,2}})$", re.I)


def _block_items(lines: list[str], sec: _Sec, stop_rx: re.Pattern | None = None, start_rx: re.Pattern | None = None):
    """-> [(section, name, glass, bottle, [detail lines], raw)] for lists where each wine is one priced line
    followed by unpriced detail lines."""
    items, started = [], start_rx is None
    for line in lines:
        s = line.strip().replace("\u200b", "")
        if not s or re.fullmatch(r"\d{1,3}|#\w+|p[aá]g\.?\s*\d+", s, re.I):
            continue
        if not started:
            started = bool(start_rx.search(s))
            if started:
                sec.heading(s)
            continue
        if stop_rx and stop_rx.search(s):
            break
        m = ITEM_RX.match(s)
        if m and not re.fullmatch(rf"(?i)(?:.*\s{{3,}})?magnum|botella.*|copa.*|{YEAR}", m.group("name").strip()):
            glass, bottle = _prices(m.group("tail"))
            items.append([sec.kind, sec.skip, m.group("name") + (" MAGNUM" if sec.magnum else ""), glass, bottle, [], s])
            continue
        if m:                                      # 'Magnum   47,50' on a detail line
            if items and re.fullmatch(r"(?i)(?:.*\s{3,})?magnum", m.group("name").strip()):
                items[-1][5].append(s)
            continue
        if _is_heading(s) and sec.heading(s):
            continue
        if items and not _is_heading(s):
            items[-1][5].append(s)
    # vintages of one wine share the detail lines printed after the last of them
    for i in range(len(items) - 2, -1, -1):
        a, b = items[i], items[i + 1]
        if not a[5] and b[5] and a[0] == b[0] and _k1(a[2]) == _k1(b[2]):
            a[5] = list(b[5])
    return items


def _k1(s: str) -> str:
    return (_n(s).split() or [""])[0]


def _is_heading(s: str) -> bool:
    return (_upper(s) and len(s) < 70) or bool(re.match(r"(?i)^(vinos?|wines?)\s+(blanc|tint|rosad|espum|generos|dulce|"
                                                        r"naranja|por|de\s+(madrid|jerez)|white|red|ros|sparkl|sweet)", s)
                                               and len(s) < 70)


def _first_sentence(s: str) -> str:
    """'Bodegas R. López de Heredia. Viura...' -> 'Bodegas R. López de Heredia' (initials are not sentence ends)."""
    s = re.split(r"\s{2,}", s.strip())[0]
    parts = re.split(r"(?<![\s.][A-Z])(?<!^[A-Z])\.\s*(?=[A-Z0-9%(])", s)
    return _tidy(parts[0])


def _bodega(details: list[str]) -> str | None:
    """The producer named 'Bodega(s) X' (or 'Celler', 'Domaine'...) in the detail lines."""
    for d in details:
        for part in re.split(r"\.\s+", d):
            m = re.search(r"(?i)\b((?:bodegas?|celler|cellers|domaine|ch[aâ]teau|maison|weingut|quinta|adega|"
                          r"vi[ñn]edos|viticultores)\b.*)$", part)
            if m:
                return _tidy(re.sub(r"\s*\(.*$", "", m.group(1)))
    return None


def es_mad_rest_pedraza(venue_id: str, raw: bytes) -> list[WineRow]:
    """Taberna Pedraza: 'NAME 2019   23,50' then 'Bodegas Crayón. Godello. D.O. Valdeorras' (producer = first
    sentence); 'Magnum 47,50' on the detail line is a second row. The first page (por copas, vermut) is skipped."""
    sec = _Sec()
    rows = []
    items = _block_items(_pdf_lines(raw), sec, start_rx=re.compile(r"^CARTA DE VINOS"))
    for kind, skip, name, glass, bottle, details, s in items:
        if skip:
            continue
        name = re.sub(r"\.\s*(D\.O\.|Corpinat|Corpinnat).*$", "", name)
        prod_line = next((d for d in details if not re.match(r"(?i)magnum", d.strip())), "")
        producer = _first_sentence(prod_line) or None if prod_line else None
        wine = re.sub(rf"\s*{YEAR}\s*$", "", name)
        wine = re.sub(rf"\s+{YEAR}(?=\s)", "", wine) if _year(name) else wine
        y = _year(name) or ""
        rows.append(_mk(venue_id, kind, wine.title() if wine.isupper() else wine, producer, s + " | " + " ".join(details),
                        bottle, year=y, glass=glass, fmt=750))
        for d in details:
            mg = re.search(rf"(?i)magnum\s+({NUM})\s*$", d)
            if mg:
                rows.append(_mk(venue_id, kind, wine.title() if wine.isupper() else wine, producer, d, _price(mg.group(1)),
                                year=y, fmt=1500))
    return rows


def es_mad_rest_catapa(venue_id: str, raw: bytes) -> list[WineRow]:
    """Taberna La Catapa: 'Wine 2021 ........ [4,25 €]  35,00 €' then 'Bodegas X (Town, Province)  (Botella 50 cl.)'
    and 'Variedad de uva: ...'. Index pages, beers, vermouths and glass-only lines are skipped."""
    sec = _Sec()
    rows = []
    lines = [l for l in _pdf_lines(raw) if "PÁG." not in l and "PAG." not in l]
    for kind, skip, name, glass, bottle, details, s in _block_items(lines, sec):
        if skip or bottle is None:
            continue
        if glass is None and bottle < GLASS_MAX:
            continue                                # glass-only offer ('Manzanilla Selección 4,25 €')
        name, fmt = _magnum(name)
        full = " ".join(details)
        if fmt is None:
            _, fmt = _magnum(full)
        prod = next((d for d in details if not re.match(r"(?i)variedad|uva", d.strip())), None)
        producer = _tidy(re.sub(r"\s*\(.*$", "", prod.strip())) if prod else None
        rm = re.search(r"\(((?:D\.O|A\.O|I\.G\.P|V\.T|D\.O\.C|Vino de)[^()]*)\)", name)
        region = rm.group(1) if rm else None
        if rm:
            name = _tidy(name[:rm.start()] + " " + name[rm.end():])
        name = re.sub(r"(?i)\s*(última botella|ultima botella)\s*$", "", name)
        y = _year(name) or ""
        wine = _noyear(name) if y else name
        grapes = next((_tidy(d.split(":", 1)[1]) for d in details if re.match(r"(?i)\s*variedad", d) and ":" in d), None)
        rows.append(_mk(venue_id, kind, wine, producer, s + " | " + full, bottle, year=y,
                        glass=glass, fmt=fmt, grapes=grapes, region=region))
    return rows


def es_mad_rest_patio_atocha(venue_id: str, raw: bytes) -> list[WineRow]:
    """El Patio de Atocha (Hotel Palacio de Atocha): 'Wine \\t\\t 45€' then 'D.O. X. grapes' and 'Bodega Y'.
    Only the 'Vinos por botellas' part is read (the copas page comes first)."""
    sec = _Sec()
    rows = []
    items = _block_items(_pdf_lines(raw), sec, start_rx=re.compile(r"(?i)por botellas|by the bottle"))
    for kind, skip, name, glass, bottle, details, s in items:
        if skip or bottle is None:
            continue
        producer = _bodega(details)
        if not producer:
            last = details[-1].strip() if details else ""
            producer = last if last and not re.match(r"(?i)(d\.o|a\.o\.c|i\.g\.p|v\.t|corpinnat|\d)", last) else None
        if producer:
            producer = re.sub(r"(?i)^bodegas?\s+(?!y\b|de\b|del\b)", "", producer)
        name, fmt = _magnum(name)
        y = _year(name) or ""
        wine = _noyear(name) if y else name
        wine = re.sub(r"(?i)\s*\(orange wine\)", "", wine)
        rows.append(_mk(venue_id, kind, wine, producer, s + " | " + " ".join(details), bottle, year=y, fmt=fmt))
    return rows


# --------------------------------------------------------------------------- producer header + wine lines
def es_mad_rest_cornamusa(venue_id: str, raw: bytes) -> list[WineRow]:
    """Cornamusa (Palacio de Cibeles): headings 'TINTOS' / 'D.O. ...' / 'SUB-ZONA ...', a producer line, then
    'Wine (grapes)   36€' lines. The 'Vinos por copa' page is skipped."""
    sec = _Sec()
    rows, producer = [], None
    started = False
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s or re.fullmatch(r"\d{1,3}", s):
            continue
        if not started:
            if re.match(r"(?i)vinos por copa", s):
                started = True
                sec.heading(s)
            continue
        m = re.match(rf"^(?P<body>\S.*?)\s{{2,}}(?:(?P<g>{NUM})\s*€\s+)?(?P<p>{NUM})\s*€$", s) \
            or re.match(rf"^(?P<body>\S.*?\))\s*(?P<p>{NUM})\s*€$", s)
        if m:
            if sec.skip or re.match(r"(?i)(d\.?\s?o\b|a\.o\.c|i\.g\.p)", s):
                continue                           # 'D.O. Rueda Comenge (Verdejo)  6€' = the por copa page
            body = m.group("body")
            fm = re.search(r"(?i)\s+(\d{2,3})\s*cl\.?\s*$", body)
            fmt_cl = int(fm.group(1)) * 10 if fm else None
            body = body[:fm.start()] if fm else body
            if (_upper(body) and len(body.split()) <= 2) or re.search(r"(?i)\bsidra\b", body):
                continue
            gm = re.search(r"\(([^()]*)\)\s*$", body)
            grapes = gm.group(1) if gm else None
            wine = _tidy(body[:gm.start()]) if gm else body
            wine, fmt = _magnum(wine)
            fmt = fmt or fmt_cl
            if fmt is None and sec.magnum:
                fmt = 1500
            glass = _price(m.group("g")) if m.groupdict().get("g") else None
            rows.append(_mk(venue_id, sec.kind, wine, producer, s, _price(m.group("p")), grapes=grapes, fmt=fmt,
                            glass=glass))
            continue
        if _upper(s) or re.match(r"(?i)de viaje por|sub-?zona|d\.o|a\.o\.c|i\.g\.p|v\.t\b|d\.o\.c", s):
            if sec.heading(s):
                producer = None
            continue
        producer = s
    return rows


# --------------------------------------------------------------------------- one line per wine
HOUSE = r"(?:bodegas?|celler|cellers|domaine|dom\.|ch[aâ]teau|maison|adegas?|quinta|weingut|herdade|cantina|tenuta|clos|vi[ñn]a)"
PART = r"(?:de|del|della|di|da|do|dos|la|las|los|le|les|du|des|d'|d’|y|i|&|e)"


def _split_prod(sp: ProducerSplitter, text: str) -> tuple[str, str | None, bool]:
    """'Producer Wine' -> (wine, producer, guessed)."""
    wine, producer, guessed = _split_prod0(sp, text)
    m = re.match(r"(?i)^(estate|wines?|winery|vineyards?|cellars?|family|viticultores?|bodegas?|vinos|wine company)\b\s*", wine)
    if producer and m:                         # 'Harlan Estate', 'Riccitelli Wines ...'
        producer, wine = producer + " " + m.group(0).strip(), wine[m.end():]
    if producer and re.fullmatch(rf"(?i){PART}|el|los|las|a|o|the|il|lo", producer):
        return text, None, False                   # 'La Pialade': an article is not a producer
    if not wine.strip():
        wine = text
    return wine, producer, guessed


def _split_prod0(sp: ProducerSplitter, text: str) -> tuple[str, str | None, bool]:
    toks = text.split()
    low = [t.lower() for t in toks]
    for i in (0, 1):                           # 'Clos D'Agon Clos D'Agon Blanco', 'Adega A Coroa A Coroa Lías'
        for n in (4, 3, 2, 1):
            if (i == 0 or re.fullmatch(HOUSE, low[0])) and len(toks) >= i + 2 * n and n + i >= 1 \
                    and low[i:i + n] == low[i + n:i + 2 * n]:
                return " ".join(toks[i + n:]), " ".join(toks[:i + n]), False
    m = re.match(rf"(?i)^({HOUSE}\s+(?:{PART}\s+)*(?!{PART}\s)\S+)\s+(.+)$", text)
    if m and not re.match(r"(?i)^vi[ñn]a\s", text):
        return m.group(2), m.group(1), True
    if re.match(rf"(?i)^(?:ch[aâ]teau|clos|domaine)\s", text):
        return text, text, True                # 'Château Pavie': the estate is the wine
    return sp.split(text)


def es_mad_rest_tasqueria(venue_id: str, raw: bytes) -> list[WineRow]:
    """La Tasquería: 'Producer Wine 2022, grape, grape   61,00€' under 'Blancos Nacionales - Spanish White' and
    D.O. headings; the producer is split off by repeated prefixes and house words (flagged producer_guess when
    guessed). The first pages (por copas, wine pairing) are skipped."""
    sec = _Sec()
    items, pending = [], ""
    started = False
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if re.search(r"(?i)espumosos\s*-\s*sparkling", s) and not started:
            started = True
        if not started:
            continue
        m = re.match(rf"^(?P<body>\S.*?)\s{{2,}}(?P<p>{NUM})\s*€$", s)
        if m:
            body = _tidy(pending + " " + m.group("body")) if pending else m.group("body")
            pending = ""
            if not sec.skip:
                items.append((sec.kind, body, _price(m.group("p")), s))
            continue
        if re.search(r"\s-\s", s) and not re.search(r",", s) and len(s) < 80 and _sec_name(s):
            sec.heading(s)
            pending = ""
            continue
        if SKIP_SEC.search(s) and len(s) < 60:
            sec.skip = True
            continue
        if re.search(rf",\s*$|{YEAR},?\s*$", s):    # wrapped item ('... Especial 1978,')
            pending = s
            continue
        pending = ""                               # region heading ('DO Bierzo (Castilla y León)')
    texts = [re.split(rf"\s+{YEAR}\b|,", b)[0] for _, b, _, _ in items]
    sp = ProducerSplitter(texts)
    rows = []
    for (kind, body, price, s), head in zip(items, texts):
        wine, producer, guessed = _split_prod(sp, head)
        rest = body[len(head):]
        y = _year(rest[:6]) or ""
        grapes = _tidy(rest.split(",", 1)[1]) if "," in rest else None
        wine, fmt = _magnum(wine)
        r = _mk(venue_id, kind, wine, producer, s, price, year=y, grapes=grapes, fmt=fmt, guessed=guessed)
        rows.append(r)
    return rows


MONTHS = r"(?:ENE|FEB|MAR|ABR|MAY|JUN|JUL|AGO|SEP|SEPT|OCT|NOV|DIC|VERANO|INVIERNO|PRIMAVERA|OTOÑO)"
LANA_PROD = re.compile(r"^(?P<prod>[A-ZÀ-Þ0-9'’&.\- ]{2,}?)\s*\|\s*[A-ZÀ-Þ0-9'’&.,\-| ]+$")
LANA_ITEM = re.compile(r"^(?P<body>\S.*?)\s*(?:(?P<fmt>\d{1,2}\s*(?:,\s*\d)?)\s*L)?\s{2,}(?P<p>\d{2,5})$")


def es_mad_rest_lana(venue_id: str, raw: bytes) -> list[WineRow]:
    """Lana (Chamberí): producer headers 'BODEGA | WINEMAKER [| ...]', then 'Wine 2015  [MON | YEAR (disgorged)]
    Region | Zone   Grapes   [1,5 L]  price' columns. The disgorgement date is not the vintage. In the
    'Formatos especiales' pages the producer opens the wine name (matched against the producers seen before).
    'Por copas', vermouth and beer pages are skipped."""
    sec = _Sec()
    lines = _pdf_lines(raw)
    known = sorted({_tidy(m.group("prod")).title() for l in lines if (m := LANA_PROD.match(l.strip()))
                    and not _sec_name(l) and not SKIP_SEC.search(l)}, key=len, reverse=True)
    rows, producer, big = [], None, False
    for line in lines:
        s = line.strip()
        if not s or re.fullmatch(r"\d{1,3}", s):
            continue
        pm = LANA_PROD.match(s)
        if pm and not re.search(r"\d{2}$", s):
            if _sec_name(s) or SKIP_SEC.search(s):
                sec.heading(s.split("|")[0])
                producer = None
            else:
                producer = _tidy(pm.group("prod")).title()
            continue
        m = LANA_ITEM.match(s)
        if m and "|" in s and (producer or big) and not sec.skip and not re.search(r"\s{2,}\d{1,3}\s{2,}\d{1,3}$", s):
            cols = [c.strip() for c in re.split(r"\s{2,}", m.group("body")) if c.strip()]
            name = cols[0]
            prod, guessed = producer, False
            if big:
                prod = next((k for k in known if _n(name).startswith(_n(k) + " ")), None)
                if prod and len(name) > len(prod) + 1:
                    name = name[len(prod):].strip()
            region = next((c for c in cols[1:] if "|" in c and not re.match(MONTHS, c)), None)
            fmt = None
            if m.group("fmt"):
                fmt = int(float(re.sub(r"\s", "", m.group("fmt")).replace(",", ".")) * 1000)
            name, f2 = _magnum(name)
            y = _year(name) or ""
            wine = (_noyear(name) if y else name) or prod or name
            kind = sec.kind
            if re.search(r"(?i)\|\s*ros[ée]\b|\bros[ée]\s+\S", s) and kind in ("Tintos", "Blancos", "?"):
                kind = "Rosados"
            grapes = cols[-1] if len(cols) >= 3 and cols[-1] != region else None
            rows.append(_mk(venue_id, kind, wine, prod, s, _price(m.group("p")), year=y,
                            region=region, grapes=grapes, fmt=fmt or f2 or 750, guessed=guessed))
            continue
        if _upper(s) and len(s) < 60 and "|" not in s:
            big = bool(re.search(r"(?i)formatos?\s+especial", s))
            if sec.heading(s, allow_skip=not big):
                producer = None if big else producer
    return rows


# --------------------------------------------------------------------------- HTML lists
def _page_lines(raw: bytes) -> list[str]:
    """Visible text lines of an HTML page (inner spacing kept)."""
    import html as _html
    t = raw.decode("utf-8", errors="replace")
    t = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", t)
    t = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h\d|tr|td|span)>", "\n", t)
    t = _html.unescape(re.sub(r"<[^>]+>", "\n", t)).replace("\u00a0", " ")
    return [l.strip() for l in t.splitlines() if l.strip()]


def es_mad_rest_castela(venue_id: str, raw: bytes) -> list[WineRow]:
    """La Castela (HTML /vinos): style and D.O. headings, then 'Wine 2021 - grapes 14% - Town, Province   26'.
    The list names wines by label (producer only when it opens the name, not split). Vintages: the site says
    they change with the bodega's release."""
    sec = _Sec()
    rows = []
    for s in _page_lines(raw):
        if re.match(r"(?i)\*|iva\b|contacto", s):
            if rows and re.match(r"(?i)contacto", s):
                break
            continue
        m = re.match(rf"^(?P<body>.+?\D)\s+(?P<p>\d{{1,3}}(?:,\d{{1,2}})?)$", s)
        if m and re.search(r"\d+(?:[.,]\d+)?\s*%", s):
            if sec.skip:
                continue
            body = m.group("body")
            parts = [p.strip() for p in re.split(r"\s+-\s*|\s*-\s+|\s{3,}", body) if p.strip()]
            name = parts[0]
            gi = next((i for i, p in enumerate(parts) if re.search(r"\d+(?:[.,]\d+)?\s*%", p)), None)
            grapes = _tidy(re.sub(r"\d+(?:[.,]\d+)?\s*%.*$", "", parts[gi])) if gi is not None else None
            if gi == 0:                            # 'Cosme Palacio  Viura y Malvasia 12,5%'
                name, grapes = re.split(r"\s{2,}", body)[0], None
            region = parts[gi + 1] if gi is not None and gi + 1 < len(parts) else None
            y = _year(name) or ""
            wine = _noyear(name) if y else name
            rows.append(_mk(venue_id, sec.kind, wine, None, s, _price(m.group("p")), year=y, grapes=grapes or None,
                            region=region))
            continue
        if _upper(s) and len(s) < 60:
            sec.heading(s)
    return rows


def _unspace(s: str) -> str:
    """'B L A N C O S' / 'V I N O S   P O R   C O P A S' -> 'BLANCOS' / 'VINOS POR COPAS'."""
    t = s.strip()
    if re.fullmatch(r"\S(?:(?: |\s{3,})\S)+", t) and len(re.findall(r"(?<!\S)\S(?!\S)", t)) >= 4:
        return " ".join(w.replace(" ", "") for w in re.split(r"\s{3,}", t))
    return s


def es_mad_rest_ugochan(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ugo Chan: 'Producer Wine   85€' then 'D.O. X | grapes | 2023' (the vintage closes the detail line, which
    can wrap). Read from 'Selección breve de espumosos' on (the por copas pages come first). The producer is the
    one named in the page heading ('FRANCIA - BORGOÑA – ARNAUD ENTE') when the line starts with it, else split
    off the line start (house words, repeated prefixes)."""
    lines = [_unspace(l) for l in _pdf_lines(raw)]
    heads = set()
    for l in lines:
        parts = [p.strip() for p in re.split(r"\s+[–-]\s+", l.strip())]
        if _upper(l) and len(parts) >= 3:
            heads.add(parts[-1])
    sec = _Sec()
    items = _block_items(lines, sec, start_rx=re.compile(r"(?i)^SELECCI[OÓ]N\s+BREVE"))
    names = [it[2] for it in items]
    sp = ProducerSplitter(names)
    known = sorted(heads, key=len, reverse=True)
    rows = []
    for kind, skip, name, glass, bottle, details, s in items:
        if skip or bottle is None or (glass is None and bottle < GLASS_MAX):
            continue
        if kind == "?":
            kind = "Espumosos"
        det = " ".join(d.strip() for d in details)
        cols = [c.strip() for c in det.split("|")]
        region = cols[0] if len(cols) >= 2 else None
        grapes = cols[1] if len(cols) >= 3 else None
        y = _year(cols[-1]) if cols else None
        y = y or (_year(name) or "")
        nm, fmt = _magnum(re.sub(r"(?i)\s+en\s+magnum\b", " magnum", name))
        prod = next((k for k in known if (_n(nm) + " ").startswith(_n(k) + " ")), None)
        if prod:
            wine, producer, guessed = nm[len(prod):].strip() or nm, nm[:len(prod)], False
            producer = producer.title() if producer.isupper() else producer
        else:
            wine, producer, guessed = _split_prod(sp, nm)
        wine = _noyear(wine) if _year(wine) else wine
        rows.append(_mk(venue_id, kind, wine, producer, s + " | " + det, bottle, year=y, region=region,
                        grapes=grapes, fmt=fmt, guessed=guessed))
    return rows


APPELLATION = r"(?:D\.O\.?P?\.?(?:Ca\.|Q\.|C\.)?|V\.T\.|I\.G\.P\.?|A\.O\.C\.?|D\.O\.C\.?G?\.?|Sin D\.O\.|Vino de España|\s-\s)"


def es_mad_rest_fisgon(venue_id: str, raw: bytes) -> list[WineRow]:
    """Fisgón: 'NAME 2022 D.O. Rioja (Tempranillo, Garnacha)   [glass]  price' under style and D.O. headings, a
    tasting-note line below. Jerez lines carry the bodega: 'FINO INOCENTE 10 AÑOS, Bodegas Valdespino (...)'. No
    producer column otherwise. Vermouth skipped; lines with two prices keep the bottle one."""
    sec = _Sec()
    rows, pending = [], None
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s:
            continue
        m = re.match(rf"^(?P<body>\S.*?\S)\s{{2,}}(?:(?P<g>{NUM})\s+)?(?P<p>{NUM})$", s)
        if m and _upper(re.sub(r"\(.*?\)", "", m.group("body"))) and re.match(APPELLATION, m.group("body")):
            pending = (m.group("g"), m.group("p"))  # 'D.O. MANCHUELA   7,5  35': the wine is on the next line
            continue
        if not m and pending and re.search(APPELLATION, s):
            m = re.match(r"^(?P<body>.*)$", s)
            g, p_ = pending
            m = {"body": s, "g": g, "p": p_}
            pending = None
        elif m:
            m = m.groupdict()
        pending = pending if not m else None
        if m:
            if sec.skip:
                continue
            body = m["body"]
            gm = re.search(r"\(([^()]*)\)\s*$", body)
            grapes = gm.group(1) if gm else None
            body = body[:gm.start()].strip() if gm else body
            producer = None
            pm = re.search(r",\s*((?:Bodegas?|Celler|Domaine)\b.*)$", body)
            if pm:
                producer, body = _tidy(pm.group(1)), body[:pm.start()]
            am = re.search(APPELLATION, body)
            region = _tidy(body[am.start():]) if am else None
            name = _tidy(body[:am.start()]) if am else body
            y = _year(name) or ""
            wine = _noyear(name) if y else name
            if _upper(wine):
                wine = re.sub(r"\b(\d+)Er\b", r"\1er", wine.title())
            glass = _price(m["g"]) if m["g"] else None
            bottle = _price(m["p"])
            if glass is None and bottle < GLASS_MAX:
                glass, bottle = bottle, None
            rows.append(_mk(venue_id, sec.kind, wine, producer, s, bottle, year=y, glass=glass, region=region,
                            grapes=grapes))
            continue
        if _upper(s) and len(s) < 70:
            if not sec.heading(s, allow_skip=bool(re.search(r"(?i)verm|cervez|licor|destil|c[oó]ctel", s))):
                pass
    return rows


RIOJANO_SEC = {"crianzas": "Tintos", "reserva": "Tintos", "riojas selección": "Tintos", "rioja reserva": "Tintos",
               "magnum": "Magnum", "vinos blancos": "Blancos", "rosados - clarete": "Rosados", "cava": "Espumosos"}


def es_mad_rest_centro_riojano(venue_id: str, raw: bytes) -> list[WineRow]:
    """Centro Riojano de Madrid (HTML /carta/): section tabs (Crianzas, Reserva, Riojas Selección, Magnum, Vinos
    Blancos, Rosados - Clarete, Cava), then '€24,90' followed by the wine name. Names are labels/brands (no
    producer column, no vintages). The section names are read only after 'Back to top' (the tab list)."""
    lines = _page_lines(raw)
    start = next((i for i, l in enumerate(lines) if l.lower() == "back to top"), None)
    if start is None:
        return []
    rows, kind, price = [], "?", None
    for s in lines[start + 1:]:
        if re.match(r"(?i)direcci[oó]n$", s):
            break
        k = RIOJANO_SEC.get(clean_space(s).lower())
        if k:
            kind, price = k, None
            continue
        m = re.fullmatch(rf"€\s*({NUM})", s)
        if m:
            price = _price(m.group(1))
            continue
        if price is not None:
            name = clean_space(s)
            fmt = 1500 if kind == "Magnum" else None
            gm = re.search(r"\((verdejo|viura|tempranillo|garnacha)\)", name, re.I)
            sec = kind if kind != "Magnum" else ("Blancos" if gm and gm.group(1).lower() in ("verdejo", "viura") else "Tintos")
            rows.append(_mk(venue_id, sec, re.sub(r"\s*\((verdejo|viura)\)", "", name, flags=re.I), None,
                            f"€{price:g} {name}", price, fmt=fmt or 750))
            price = None
    return rows


REGION_IMPORTERS = {
    "es_mad_rest_centro_riojano": es_mad_rest_centro_riojano,
    "es_mad_rest_fisgon": es_mad_rest_fisgon,
    "es_mad_rest_ugochan": es_mad_rest_ugochan,
    "es_mad_rest_castela": es_mad_rest_castela,
    "es_mad_rest_pedraza": es_mad_rest_pedraza,
    "es_mad_rest_catapa": es_mad_rest_catapa,
    "es_mad_rest_patio_atocha": es_mad_rest_patio_atocha,
    "es_mad_rest_cornamusa": es_mad_rest_cornamusa,
    "es_mad_rest_tasqueria": es_mad_rest_tasqueria,
    "es_mad_rest_lana": es_mad_rest_lana,
}
REGION_FETCHERS = {
    "es_mad_rest_newest_pdf": newest_pdf_fetch,
}
