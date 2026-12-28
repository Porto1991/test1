"""Importers for batch 09 of Paolo's list of new venues (Emilia-Romagna outside
the provincial capitals: Modena hills, Formigine, Sassuolo, Cento, Comacchio,
Cervia / Milano Marittima, Faenza, Brisighella, Bagnacavallo, Russi).
Sources are in sources_b09.json (ids ``n<census n>_<slug>``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``REGION_IMPORTERS`` under a ``b09_`` name. Sources that
need more than one request have a fetcher in ``REGION_FETCHERS``: every
request goes through ``shops._get`` (same UA, robots.txt checked, 401/403/429
-> Blocked) and ``roma._sleep_for`` (>= 1.5 s between requests).

Paolo's per-venue notes (skip glasses, half bottles, magnums / large formats,
beer, spirits, food, house wine) are applied in each importer; pipeline.keep_row
removes the rest.
"""
from __future__ import annotations

import base64
import json
import re
from urllib.parse import urljoin

import requests

from .model import WineRow
from .region_extra import _mk, _pget, _tidy
from .shops import _pdf_text, _soup, _split_urls
from .textutil import clean_space, find_vintage, parse_price
from .roma import ZW_RX
from .region_centro_sud import _despace_caps

# a price at the end of a line: '€ 18,00', '18,00 €', '€. 6,00', '.....5,00 €', '  25'
TAIL_PRICE = re.compile(r"^(?P<body>.*?\S)(?:\s*€\.?\s*|\s*\.{2,}\s*|\s{2,}|\s+(?=€?\d))"
                        r"(?P<price>\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d{1,4}(?:[.,]\d{1,2})?)\s*(?:€|euro)?\s*$", re.I)
GLASS = re.compile(r"calic|bicchier|by the glass|al bicchiere|mescita|coravin", re.I)
HALF = re.compile(r"mezz[ae]|mezzine|0[,.]375|375\s*ml|37[,.]5\s*cl|piccol[ie] (?:bottigli|format)|half", re.I)
BIG = re.compile(r"\bl\.?\s?1[,.]5\b|\bl\.?\s?3\b|magnum|grandi formati|jeroboam|j[eè]roboam|mathusalem|1[,.]5\s*l|3\s*l\b|formati speciali|"
                 r"\b1500\s*ml|\b3000\s*ml", re.I)
NOT_WINE = re.compile(r"birr|beer|distillat|grapp|liquor|amari\b|cocktail|analcol|bibite|sak[eè]\b|sidr|cider|"
                      r"\bgin\b|whisk|\brum\b|vodka|cognac|caff[eè]|acqua|soft drink|drink", re.I)
PAGE_NO = re.compile(r"^\s*(?:pag(?:ina)?\.?\s*)?\d{1,3}\s*$", re.I)


def _sec(text: str, default: str = "") -> str:
    """Normalise a heading to a section name (drives the red/white/sparkling filter)."""
    t = text.lower()
    for rx, name in ((r"\bchampagne", "Champagne"), (r"\b(?:bollicin|bolle|bolla|spumant|metodo classico|metodo charmat|"
                                                       r"franciacorta|trento ?doc|sparkling|cr[ée]mant|prosecco|"
                                                       r"frizzant|lambrusc)", "Bollicine"),
                     (r"\b(?:rosat|ros[èé]\b|rose\b)", "Rosati"), (r"\b(?:bianch|white)", "Bianchi"),
                     (r"\b(?:orange|macerat)", "Orange"),
                     (r"\b(?:dolc|passit|dessert|liquoros|muffat|vendemmia tardiva|meditazione)", "Dolci"),
                     (r"\b(?:ross[io]|red)\b", "Rossi")):
        if re.search(rx, t):
            return name
    return default


def _lines(raw: bytes, layout=True) -> list[str]:
    out = []
    for pdf in _pdfs(raw):
        for page in _pdf_text(pdf, layout).split("\f"):
            out += [ZW_RX.sub("", l).replace("\xa0", " ").rstrip() for l in page.splitlines()]
            out.append("\f")
    return out


def _pdfs(raw: bytes) -> list[bytes]:
    if raw[:4] == b"%PDF":
        return [raw]
    try:
        return [base64.b64decode(p["b64"]) for p in json.loads(raw)["pdfs"]]
    except (ValueError, KeyError, TypeError):
        return []


def _price(s: str | None) -> float | None:
    if not s:
        return None
    s = s.strip()
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?", s):
        return parse_price(s)
    return float(s.replace(",", "."))


def _title(s: str | None) -> str | None:
    if not s:
        return None
    s = clean_space(s)
    if sum(c.isupper() for c in s) >= 0.7 * max(1, sum(c.isalpha() for c in s)):
        s = " ".join(w if re.fullmatch(r"(?:[IVX]+|D\.?O\.?C\.?G?\.?|DOCG?|IGT|IGP|DOP|AOC|S\.?A\.?|SRL|SS)", w)
                     else w.capitalize() if not re.match(r"[A-Z]['’]", w) else w[:2] + w[2:].capitalize()
                     for w in s.split())
    return s


# ==========================================================================
# Fetchers
# ==========================================================================
def b09_page_pdfs_fetch(list_url: str) -> bytes:
    """'page_url | regex-for-pdf-links | regex-to-skip' -> every PDF linked from the page (one JSON blob)."""
    parts = [p.strip() for p in list_url.split(" | ")]
    page, want = parts[0], re.compile(parts[1] if len(parts) > 1 else r"\.pdf", re.I)
    skip = re.compile(parts[2], re.I) if len(parts) > 2 else None
    s = requests.Session()
    html = _pget(page, s).text
    urls = []
    for href in re.findall(r'href="([^"]+)"', html):
        u = urljoin(page, href.replace("&amp;", "&"))
        if want.search(u) and not (skip and skip.search(u)) and u not in urls:
            urls.append(u)
    pdfs = []
    for u in urls:
        r = _pget(u, s)
        if r.content[:4] == b"%PDF":
            pdfs.append({"url": u, "b64": base64.b64encode(r.content).decode()})
    return json.dumps({"pdfs": pdfs}).encode()


def b09_pdfs_fetch(list_url: str) -> bytes:
    """'url1 | url2' -> the PDFs in one JSON blob."""
    s = requests.Session()
    pdfs = []
    for u in _split_urls(list_url):
        r = _pget(u, s)
        pdfs.append({"url": u, "b64": base64.b64encode(r.content).decode()})
    return json.dumps({"pdfs": pdfs}).encode()


# ==========================================================================
# 1084 Il Castello (Castelvetro): producer line, then 'WINE   90,00 €' and
# 'Grapes: ...'; section headings in the index. Large formats at the end.
# ==========================================================================
def b09_castello_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, prod, section, skip = [], None, "Champagne", False
    lines = [l for l in _lines(raw) if l.strip() or l == "\f"]
    for i, l in enumerate(lines):
        if l == "\f":
            skip = skip and section == "index"
            continue
        s = clean_space(l)
        if re.match(r"(?i)indice", s):
            skip, section = True, "index"
        if re.fullmatch(r"(?i)champagne", s):
            skip = False
        if skip or PAGE_NO.match(s) or s.startswith("Grapes") or s.startswith("*"):
            continue
        if re.fullmatch(r"(?i)grandi formati", s):
            skip = True                                    # big bottles: to the end of the page / list
            continue
        if re.fullmatch(r"(?i)(champagne(?: rose)?|metodo classico|metodo rose|lambrusco|rossi fermi|"
                        r"bianchi fermi|rosati fermi|passiti|la cantina ferrari)", s):
            section = {"la cantina ferrari": "Bollicine", "metodo rose": "Bollicine",
                       "metodo classico": "Bollicine"}.get(s.lower(), s)
            prod = "Ferrari" if s.lower() == "la cantina ferrari" else None
            continue
        m = TAIL_PRICE.match(s)
        nxt = next((x.strip() for x in lines[i + 1:i + 3] if x.strip()), "")
        if m and "€" in s and nxt.startswith("Az."):
            continue                                       # large-format pages: 'WINE – REGION  490 €' / 'Az. X'
        if m and "€" in s:
            wine = re.sub(r"\s+[–-]\s+(?:[A-Z][A-Za-z ]+)$", lambda x: "" if x.group(0).isupper() else x.group(0),
                          m.group("body"))
            wine = re.sub(r"\s+[–-]\s+((?:19|20)\d{2})$", r" \1", wine)
            rows.append(_mk(venue_id, _sec(section, "Rossi"), _title(wine), prod, s, _price(m.group("price"))))
            continue
        if s.startswith("“") or re.search(r"[,.]$", s) or len(s) > 45:
            continue                                       # taglines
        if TAIL_PRICE.match(nxt) and "€" in nxt and prod != "Ferrari":
            prod = s
    return rows


# ==========================================================================
# 1089 Enoteca del Calcagnino / 1090 Babi's (same group, same layout):
#   Producer        Denomination “Name” 2021         € 50,00
#                        “Name” 2021                 <- continuation
#                        (grapes)                    <- ignored
# Regions at column 0 without price; sections centred.
# ==========================================================================
def b09_calcagnino_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, prod, section, cur = [], None, "", None
    REG = re.compile(r"(?i)^(emilia|veneto|piemonte|liguria|lombardia|franciacorta|oltrep|trentino|friuli|toscana|"
                     r"marche|umbria|lazio|abruzz|molise|campania|puglia|basilicata|calabria|sicilia|sardegna|"
                     r"valle d|alto adige|italia|francia|france|champagne|lambruschi|germania|austria|spagna|"
                     r"borgogna|bordeaux|loira|alsazia|rodano|langhe)")

    def flush():
        nonlocal cur
        if cur:
            rows.append(_mk(venue_id, cur[0], cur[1], cur[2], cur[3], cur[4]))
        cur = None

    for l in _lines(raw):
        if l == "\f":
            continue
        s = l.strip()
        if not s or PAGE_NO.match(s):
            continue
        indent = len(l) - len(l.lstrip())
        m = TAIL_PRICE.match(l.rstrip())
        if m and "€" in l:
            flush()
            body = m.group("body").rstrip()
            parts = re.split(r"\s{3,}", body.strip())
            if indent < 4 and len(parts) >= 2:
                prod, wine = clean_space(parts[0]).rstrip(" -"), clean_space(" ".join(parts[1:]))
            else:
                wine = clean_space(body)
            if GLASS.search(section) or BIG.search(wine + " " + section) or HALF.search(wine):
                continue
            cur = [_sec(section, "Rossi"), wine, prod, s, _price(m.group("price"))]
            continue
        if indent < 4 and not s.startswith("("):
            flush()
            if REG.match(s) or len(s) > 40:
                continue
            prod = s                                          # producer alone on its line
            continue
        if re.search(r"(?i)\b(bollicine|bianchi|rossi|rosè|rosati|rosé|dolci|passiti|vini|metodo)\b", s) \
                and not s.startswith(("“", '"', "(")) and indent >= 10 and len(s) < 50:
            flush()
            section = s
            continue
        if cur and not s.startswith("(") and (re.search(r"[“”\"]", s) or re.fullmatch(r"(?:19|20)\d{2}", s)
                                              or re.search(r"(?:19|20)\d{2}\s*$", s)):
            cur[1] = clean_space(cur[1] + " " + s)
            cur[3] += " | " + s
    flush()
    return rows


# ==========================================================================
# 1091 La Locanda delle Ore: 'Wine DOC        PRODUCER     € 23,00'
# (half bottles and glasses first; regions as upper-case lines)
# ==========================================================================
def b09_ore_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    return _three_col(venue_id, _lines(raw))


def b09_sogno_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """1141 Sogno del Mare 270: 'Wine   Producer   € 75,00' under 'Vini Bianchi  Azienda  Prezzo'."""
    return _three_col(venue_id, _lines(raw), default="Champagne")


def _three_col(venue_id: str, lines: list[str], default: str = "Rossi") -> list[WineRow]:
    """'Wine DOC        PRODUCER     € 23,00'; headings (sections / half bottles / large formats /
    beer) on lines without a price; a half-bottle heading lasts to the end of its page."""
    rows, section, half, skip = [], default, False, False
    for l in lines:
        s = l.strip()
        if l == "\f":
            half = False
        if not s:
            continue
        m = TAIL_PRICE.match(s)
        if not (m and "€" in s):
            head = re.split(r"\s{2,}", s)[0]
            if len(head) < 45 and (_sec(head) or SKIP_HEAD.search(head)):
                if HALF.search(head):
                    half = True
                skip = bool(SKIP_HEAD.search(head))
                if not skip:
                    section = head
            continue
        if half or skip or GLASS.search(s):
            continue
        parts = re.split(r"\s{2,}", m.group("body").strip())
        prod = parts.pop() if len(parts) >= 2 else None
        if prod is None:
            mm = re.match(r"^(.*?\S)\s+([A-Z][A-Z'’.&\- ]{3,})$", parts[0])
            if mm:
                parts, prod = [mm.group(1)], mm.group(2)
        wine = clean_space(" ".join(parts))
        if BIG.search(wine) or HALF.search(wine) or NOT_WINE.search(wine):
            continue
        rows.append(_mk(venue_id, _sec(section, default), wine, _title(prod), s, _price(m.group("price"))))
    return rows

# ==========================================================================
# Generic: producer on its own line above its wines, 'Wine ... price' lines,
# headings (sections / regions) centred or matching a section word.
# ==========================================================================
SKIP_HEAD = re.compile(r"j[eéè]roboam|mathusalem|calic|bicchier|mezz[ae]\b|mezzine|0[,.]375|piccol[ei] (?:bottigli|format)|magnum|"
                       r"grandi formati|m a g n u m|birr|beer|distillat|grapp|liquor|amari\b|cocktail|analcol|"
                       r"alcool.?free|sak[eè]|sidr|sfuso|vin[oi] della casa|caraff|bevande|bibite|drink|gin tonic", re.I)
ABV = re.compile(r"\b\d{1,2}(?:[,.]\d)?\s*%\s*(?:vol\.?)?", re.I)
GRAPES_PAREN = re.compile(r"\s*\(([^()]*[a-zà-ÿ][^()]*)\)\s*")


LETTER_SPACED = re.compile(r"^((?:[A-ZÀ-Ý'’.&] ){3,}[A-ZÀ-Ý'’.&])(\s*\(.*\))?\s*$")


def _despace(s: str) -> str:
    """'J E A N V E S S E L L E (Bouzy)' -> 'Jean Vesselle (Bouzy)' when a known producer
    matches the letters, else 'Jeanvesselle (Bouzy)'; other letter-spaced text via _despace_caps."""
    m = LETTER_SPACED.match(s.strip())
    if not m:
        return _despace_caps(s)
    letters = m.group(1).replace(" ", "")
    key = re.sub(r"[^a-z0-9]", "", _nk(letters))
    name = _spaceless_producers().get(key) or re.sub(r"^F\.Lli", "F.lli ", letters.title())
    return name + (" " + m.group(2).strip() if m.group(2) else "")


def _nk(s: str) -> str:
    from .producers import _n
    return _n(s)


_SPACELESS: dict[str, str] = {}


def _spaceless_producers() -> dict[str, str]:
    if not _SPACELESS:
        from .producers import _table
        for k, printed in _table().items():
            _SPACELESS.setdefault(k.replace(" ", ""), printed)
        _SPACELESS.setdefault("", "")
    return _SPACELESS


def _clean_body(body: str) -> tuple[str, str | None]:
    b = re.sub(r"^[•·\-–*]\s*", "", body.strip())
    b = ABV.sub(" ", b)
    b = re.sub(r"\s*€\.?\s*$", "", b)
    b = re.sub(r"(?i)\s*[—–-]\s*d[eé]g\.?\s*\d{2,4}", " ", b)
    grapes = None
    m = GRAPES_PAREN.search(b)
    if m and re.search(r"(?i)chardonnay|pinot|nebbiolo|sangiovese|merlot|cabernet|glera|syrah|riesling|sauvignon|"
                       r"vermentino|trebbiano|garganega|corvina|barbera|lambrusco|grenache|meunier|blend|uve|%|"
                       r"albana|malvasia|moscato|cortese|aglianico|primitivo|montepulciano|erbamat|fiano|greco",
                       m.group(1)):
        grapes = clean_space(m.group(1))
        b = b[:m.start()] + " " + b[m.end():]
    b = re.sub(r"\s+'(\d{2})\b", r" ’\1", b)
    return clean_space(b).strip(" -–,"), grapes


def _header_list(venue_id: str, lines: list[str], *, section: str = "", default: str = "Rossi",
                 need_euro: bool = False, head_indent: int = 18, prod_fn=None, skip_rx=SKIP_HEAD,
                 sec_fn=None, start_rx=None, loose_heads: bool = False, sticky_skip: bool = False,
                 head_rx=None) -> list[WineRow]:
    rows, prod, skip, big = [], None, False, False
    started = start_rx is None
    body_lines = [l for l in lines if l.strip() or l == "\f"]
    for i, l in enumerate(body_lines):
        if l == "\f":
            continue
        s = clean_space(_despace(l).replace("_", " "))
        if not s:
            continue
        if not started:
            started = bool(start_rx.search(s))
            if not started:
                continue
        if PAGE_NO.match(s) or s.startswith(("*", "(")) or re.search(r"(?i)\bs\.\s?r\.$", s):
            continue
        indent = len(l) - len(l.lstrip())
        m = TAIL_PRICE.match(s)
        if m and (not need_euro or "€" in s) and re.search(r"[A-Za-z]", m.group("body")):
            if skip:
                continue
            if prod and re.match(r"(?i)prodotto|sold out|esaurit", prod):
                continue
            wine, grapes = _clean_body(m.group("body"))
            if not wine or HALF.search(s) or BIG.search(s) or GLASS.search(s) or NOT_WINE.search(wine):
                continue
            sec = sec_fn(section, wine) if sec_fn else _sec(section, default)
            if sec == "Rosati" and re.search(r"(?i)\bbrut\b|pas dos|dosaggio zero|nature\b|metodo classico", wine):
                sec = "Bollicine rosé"
            rows.append(_mk(venue_id, sec, wine, prod, s, _price(m.group("price")), grapes=grapes))
            continue
        if skip_rx.search(s) and len(s) < 60 and not re.search(r"\([A-ZÀ-Ý][a-zà-ÿ]", s):
            skip = True
            big = big or bool(sticky_skip and re.search(r"(?i)magnum", s))
            continue
        if head_rx is not None and head_rx.search(s):
            section, skip = s, False
            continue
        if _sec(s) and len(s) < 45 and "(" not in s and (indent >= head_indent or s.isupper()
                                                          or loose_heads and len(s.split()) <= 4):
            if not big:
                section, skip = s, False
            continue
        if indent >= head_indent:
            continue                                        # region / tagline
        nxt = next((clean_space(x) for x in body_lines[i + 1:i + 4] if x.strip() and x != "\f"
                    and not clean_space(x).startswith(("*", "(")) and not re.fullmatch(r"€", clean_space(x))), "")
        if TAIL_PRICE.match(nxt) and len(s) < 70 and not re.match(r"[a-zà-ÿ“\"]", s):
            prod = prod_fn(s) if prod_fn else _title(re.sub(r"\s*\([^)]*\)\s*$", "", s))
    return rows


def _prod_place(s: str) -> str | None:
    """'Bellavista Erbusco (BS)' -> known producer, else the line without '(BS)'."""
    from .producers import guess
    t = re.sub(r"\s*\([^)]*\)\s*$", "", s).strip()
    g = guess(t)
    if g and _norm_start(t, g):
        return g
    return _title(re.sub(r"^(?:Azienda Agricola|Az\.? ?Agr\.?)\s+", "", t, flags=re.I))


def _norm_start(t: str, g: str) -> bool:
    from .producers import _n
    return _n(t).startswith(_n(g)) or _n(t).startswith(_n(re.sub(r"^(?:Cantina|Tenuta|Azienda Agricola) ", "", g)))


def b09_al_porto_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """1130 Al Porto (Cervia): 'Producer Town (PV)' then 'Wine ’16 (grapes)   55'. Magnums and sake skipped."""
    def sec_fn(sec, wine):                                 # 'In giro per l'Europa', 'Il nuovo Mondo': still whites
        return "Bianchi" if re.search(r"(?i)giro per|nuovo mondo", sec) else _sec(sec, "Bollicine")
    return _header_list(venue_id, _lines(raw), section="Bollicine", default="Bollicine", prod_fn=_prod_place,
                        start_rx=re.compile(r"Bolle Metodo Classico", re.I), sec_fn=sec_fn,
                        head_rx=re.compile(r"(?i)^(?:in giro per|il nuovo mondo)"))


def b09_globus_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """1137 Globus Beach 255: 'B O L L I N G E R (Ay, Marne)' then 'Wine 2015   230,00€'."""
    return _header_list(venue_id, _lines(raw), section="Champagne", default="Bollicine", need_euro=True,
                        sticky_skip=True)


def b09_tripunt_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """1115 Osteria Tripunt: upper-case producer, 'Wine 2020   45', '*grapes'."""
    return _header_list(venue_id, _lines(raw), default="Bollicine", start_rx=re.compile(r"^Bollicine$"),
                        loose_heads=True, prod_fn=lambda x: _title(re.split(r"\s+-\s+", x)[0]))


def b09_pierino_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """1114 Milano da Pierino: 'PRODUCER (Region)' then '• Wine   12,5% vol.  €. 24,00'."""
    lines = [l.replace("_", " ") for l in _lines(raw)]
    i = next((k for k, l in enumerate(lines) if re.fullmatch(r"\s*Bollicine Italiane\s*", l)), 0)
    return _header_list(venue_id, lines[i:], default="Bollicine", need_euro=True, loose_heads=True)



# ==========================================================================
# 1108 Trattoria La Rosa 1908: 'Wine (Producer) (F2)   [Magnum|0,375]  2022  52,00'
# ==========================================================================
ROSA_LINE = re.compile(r"^(?P<name>.+?)\s*\((?P<prod>[^()]+)\)(?P<rest>.*?)\s+(?P<year>(?:19|20)\d{2}|s\.?\s?a\.?|"
                       r"\d{2}(?:/\d{2})+)\s+(?P<price>(?:\d{1,3}\.\d{3}|\d{1,4})(?:,\d{2})?)\s*$", re.I)


def b09_rosa_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, skip = [], "Bollicine", False
    for l in _lines(raw):
        s = clean_space(l)
        if not s:
            continue
        m = ROSA_LINE.match(s)
        if not m:
            if len(s) < 50 and not re.search(r"\d|\(", s):
                if re.search(r"(?i)magnum|grandi formati", s):
                    skip = True
                elif _sec(s) or re.search(r"(?i)^(?:spumanti|champagne|vini )", s):
                    section, skip = s, False
            continue
        if skip or BIG.search(m.group("rest")) or HALF.search(m.group("rest")) or \
                re.search(r"\bL$", m.group("name")):
            continue
        name = re.sub(r"\s*\([^)]*\)", "", m.group("name"))
        year = m.group("year")
        y = year if re.fullmatch(r"(?:19|20)\d{2}", year) else None
        rows.append(_mk(venue_id, _sec(section, "Rossi"), name + (f" {y}" if y else ""), m.group("prod"), s,
                        _price(m.group("price"))))
    return rows


# ==========================================================================
# Inline producer: 'Denomination Name Producer 2019   € 40,00' -> producer from
# the shared producer list (producers.json) when one matches, else none.
# ==========================================================================
def _guess_split(text: str) -> tuple[str, str | None]:
    from .producers import PREFIX, _n, guess
    g = guess(text)
    if g and re.match(r"(?:di|del|della|dei|d) ", PREFIX.sub("", _n(g)) + " ") and \
            re.search(r"(?i)\b(?:brunello|rosso|vino nobile|morellino|chianti|cantina|vin santo)\s+" + re.escape(
                PREFIX.sub("", _n(g)).split()[0]) + r"\b", _n(text)):
        g = None                                           # 'Cantina di Montalcino' inside 'Brunello di Montalcino'
    if not g:
        return text, None
    words = text.split()
    gns = [_n(g).split(), PREFIX.sub("", _n(g)).split()]
    for i in range(len(words)):
        for j in range(i + 1, min(len(words), i + 8) + 1):
            if _n(" ".join(words[i:j])).split() in gns:
                if i > 0 and re.fullmatch(r"(?i)cantina|cantine|tenuta|tenute|fattoria|podere|azienda|castello", words[i - 1]):
                    i -= 1
                    g = clean_space(words[i] + " " + g) if not _n(g).startswith(_n(words[i])) else g
                if i == 0 or j == len(words) or j == len(words) - 1 and find_vintage(words[-1]):
                    rest = words[:i] + words[j:]
                    if rest:
                        return clean_space(" ".join(rest)), g
                return text, g
    return text, g


def _inline(venue_id: str, lines: list[str], *, default: str = "Rossi", need_euro: bool = True,
            start_rx=None, head_indent: int = 10) -> list[WineRow]:
    rows, section, skip = [], default, False
    started = start_rx is None
    for l in lines:
        s = clean_space(l)
        if not s:
            continue
        if not started:
            started = bool(start_rx.search(s))
            continue
        m = TAIL_PRICE.match(s)
        if m and (not need_euro or "€" in s) and re.search(r"[A-Za-z]", m.group("body")):
            if skip:
                continue
            wine, grapes = _clean_body(m.group("body"))
            if HALF.search(s) or BIG.search(s) or GLASS.search(s) or NOT_WINE.search(wine) or len(wine) < 3:
                continue
            wine, prod = _guess_split(wine)
            rows.append(_mk(venue_id, _sec(section, default), wine, prod, s, _price(m.group("price")), grapes=grapes,
                            guessed=prod is not None))
            continue
        if len(s) < 60:
            if SKIP_HEAD.search(s):
                skip = True
            elif _sec(s):
                section, skip = s, False
    return rows


def b09_zita_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """1097 Locanda Zita: 'Franciacorta Cà Del Bosco Cuvée   € 40,00' (producer inside the name)."""
    return _inline(venue_id, _lines(raw), default="Bollicine")


# ==========================================================================
# 1112 Gnam: wine on one line, 'Producer, Place ........ 30,00 €' on the next
# ==========================================================================
def b09_gnam_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, skip, pending = [], "", True, None
    for l in _lines(raw):
        s = clean_space(l)
        if not s:
            continue
        m = TAIL_PRICE.match(s)
        if m and "€" in s:
            if not skip and pending:
                prod = re.split(r"\s*,\s*|\s+\(", re.sub(r"\.{2,}.*$", "", m.group("body")))[0].strip(" .")
                if re.match(r"(?i)solo |loc\.", prod):
                    prod = None
                if not (HALF.search(pending) or BIG.search(pending)):
                    rows.append(_mk(venue_id, _sec(section, "Rossi"), pending, prod, pending + " | " + s,
                                    _price(m.group("price"))))
            pending = None
            continue
        if re.fullmatch(r"(?i)(?:vini |bollicine|champagne).{0,30}", s) or GLASS.search(s) or SKIP_HEAD.search(s):
            skip = bool(GLASS.search(s) or SKIP_HEAD.search(s))
            if not skip:
                section = s
            pending = None
            continue
        pending = s
    return rows


# ==========================================================================
# 1152 Palazzo Baldini: 'Wine (grapes) ‘19, Producer    32' after 'Carta dei vini'
# ==========================================================================
def b09_baldini_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, started, skip, pending_price = [], "Bollicine", False, False, None
    for l in _lines(raw):
        s = clean_space(l.replace("\u200b", ""))
        if not s:
            continue
        if not started:
            started = s.lower() == "carta dei vini"
            continue
        if re.fullmatch(r"\d{1,4}", s):
            pending_price = s                                 # price printed above its wine
            continue
        m = TAIL_PRICE.match(s)
        body, price = (m.group("body"), m.group("price")) if m and "," in s else (s, None)
        if price is None and "," in s and pending_price:
            price, pending_price = pending_price, None
        if price is None:
            if len(s) < 40 and not re.search(r"\d", s):
                if SKIP_HEAD.search(s):
                    skip = True
                elif _sec(s):
                    section, skip = s, False
            continue
        pending_price = None
        if skip or BIG.search(body) or HALF.search(body) or GLASS.search(body):
            continue
        if section.upper().startswith("CHAMPAGNE") or re.match(r"(?i)champagne", section):
            prod, _, wine = body.partition(",")
        else:
            wine, _, prod = body.rpartition(",")
        wine, grapes = _clean_body(wine)
        fm = re.search(r"\s*(\d{2,3})\s*cl$", prod)
        if fm:
            prod, wine = prod[:fm.start()], f"{wine} {fm.group(1)} cl"
        rows.append(_mk(venue_id, _sec(section, "Rossi"), wine, prod.strip(), s, _price(price), grapes=grapes,
                        fmt=int(fm.group(1)) * 10 if fm else None))
    return rows


# ==========================================================================
# 1154 Osteria Ritrovata di Du Butò: 'Producer' at column 0, '- Name  [2022]  28',
# description on the next line (denomination, grapes).
# ==========================================================================
def b09_dubuto_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, prod, skip, cur = [], "Bollicine", None, False, None
    lines = [l.replace("\t", "    ") for l in _lines(raw)]
    for l in lines:
        s = clean_space(l)
        if not s or PAGE_NO.match(s):
            continue
        indent = len(l) - len(l.lstrip())
        if re.search(r"(?:\. ){4,}", s):
            continue                                          # table of contents
        m = re.match(r"^-\s*(?P<name>.+?)\s+(?:(?P<year>(?:19|20)\d{2})\s+)?(?P<price>\d{1,4}(?:[.,]\d{2})?)$", s)
        if m:
            cur = None
            if skip or BIG.search(s) or HALF.search(s):
                continue
            name = m.group("name") + (f" {m.group('year')}" if m.group("year") else "")
            cur = _mk(venue_id, _sec(section, "Rossi"), name, prod, s, _price(m.group("price")))
            rows.append(cur)
            continue
        if indent < 3:
            prod, cur = (s if len(s) < 50 else prod), None
            continue
        if indent >= 15 and len(s) < 50 and (_sec(s) or SKIP_HEAD.search(s)):
            cur = None
            if SKIP_HEAD.search(s):
                skip = True
            else:
                section, skip = s, False
            continue
        if cur is not None and indent >= 5 and not cur.grapes:
            denom = s.split(",")[0]
            if not re.search(r"(?i)%|mesi|metodo classico$", denom) and len(denom) < 50:
                cur.wine = clean_space(cur.wine + " " + denom)
            g = re.search(r"\d+%\s*(.+)$", s)
            cur.grapes = clean_space(g.group(1)) if g else None
            cur.raw += " | " + s
            cur = None
            continue
        if len(s) < 50:
            if SKIP_HEAD.search(s):
                skip = True
            elif _sec(s):
                section, skip = s, False
    return [r for r in rows if not (HALF.search(r.wine) or BIG.search(r.wine))]


# ==========================================================================
# 1144 San Biagio Vecchio: table 'Vitigno/Nome  Annata  Produttore  Località  Prezzo'
# (column positions from the header repeated on each page); grape line above the name.
# ==========================================================================
def b09_sanbiagio_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, skip, cols, grape = [], "", True, None, None
    for l in _lines(raw):
        if not l.strip():
            continue
        if re.match(r"\s*Vitigno/Nome", l):
            cols = {k: l.index(k) for k in ("Annata", "Produttore", "Località", "Prezzo") if k in l}
            continue
        s = clean_space(l)
        m = re.search(r"€\s*(\d{1,4}(?:[.,]\d{2})?)\s*$", l)
        if not m or cols is None:
            if len(s) < 60 and not re.search(r"€", s):
                if SKIP_HEAD.search(s) or re.search(r"(?i)\bpag \d", s) and False:
                    skip = True
                elif _sec(s.rstrip(":")) and (l.startswith(" ") or s.endswith(":") or s.isupper()
                                             or re.match(r"(?i)(?:vini|bollicine)", s)):
                    section, skip = s.rstrip(":"), False
                elif cols is not None and len(s.split()) <= 4:
                    grape = s
            continue
        if skip:
            continue
        fields = [(f.start(), f.group(0)) for f in re.finditer(r"\S+(?: \S+)*", l[:m.start()])]
        name, year, prod = [], None, []
        for pos, txt in fields:
            if pos < cols.get("Annata", 999) - 6 and not prod:
                name.append(txt)
            elif re.fullmatch(r"(?:19|20)\d{2}|s\.?a\.?", txt, re.I) and year is None:
                year = txt
            elif pos < cols.get("Località", 999) - 4:
                prod.append(txt)
        wine = clean_space(" ".join(name))
        if not wine or HALF.search(s) or BIG.search(s) or GLASS.search(s):
            continue
        y = year if year and year[0].isdigit() else None
        rows.append(_mk(venue_id, _sec(section, "Rossi"), wine + (f" {y}" if y and y not in wine else ""),
                        clean_space(" ".join(prod)) or None, s, _price(m.group(1)), grapes=grape))
        grape = None
    return rows



# ==========================================================================
# 1138 Cantina Marittima (Passweb shop): several category grids; titles
# 'Wine Producer' with no separator -> producer from the shared producer list,
# rows without a recognised producer dropped (Paolo); small formats skipped.
# ==========================================================================
def b09_passweb_multi_fetch(list_url: str) -> bytes:
    from .region_piemonte import passweb_fetch
    pages = []
    for u in _split_urls(list_url):
        pages += json.loads(passweb_fetch(u))["pages"]
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def b09_marittima(venue_id: str, raw: bytes) -> list[WineRow]:
    from .pipeline import ALL_IMPORTERS
    out = []
    for r in ALL_IMPORTERS["tiles_passweb"](venue_id, raw):
        if not 700 <= r.format_ml <= 1000 or BIG.search(r.wine) or re.search(r"(?i)\b0[,.](?:375|5)\s*l", r.wine):
            continue
        wine = re.sub(r"(?i)\s*0[,.]75\s*lt?\b", "", r.wine)
        wine, prod = _guess_split(wine)
        if not prod:
            continue
        r.wine, r.producer = clean_space(wine), prod
        r.flags = [f for f in r.flags if f != "producer_missing"] + ["producer_guess"]
        out.append(r)
    return out



# ==========================================================================
# 1150 Stappami (WooCommerce, woo_store fetcher): the 'Produttore' attribute is
# often the distributor, so it is used only when the title contains it; else the
# producer is the last comma part of 'Name, Denomination 2023, Producer', else
# a producer recognised from the shared list. Wine categories only.
# ==========================================================================
STAPPAMI_WINE = {"I Rossi": "Rossi", "Bianchi": "Bianchi", "Champagne": "Champagne", "Bollicine": "Bollicine",
                 "Passiti": "Dolci", "Rosati": "Rosati"}
STAPPAMI_NOT = re.compile(r"(?i)^(?:gin|rum|whisky|amari|grappe|blended|barbados|liquori|vodka|cognac|"
                          r"armagnac|brandy|tequila|mezcal|distillati|birre?|sake)$")


def b09_stappami(venue_id: str, raw: bytes) -> list[WineRow]:
    from .producers import _n, guess
    rows = []
    for p in json.loads(raw).get("products", []):
        cats = p.get("categories") or []
        sec = next((STAPPAMI_WINE[c] for c in cats if c in STAPPAMI_WINE), None)
        if not sec or any(STAPPAMI_NOT.match(c) for c in cats) or p.get("in_stock") is False:
            continue
        title = clean_space(re.sub(r"\s*\.\s*$", "", p["name"]))
        if HALF.search(title) or BIG.search(title) or re.search(r"(?i)\b(?:50|37[,.]5|20|25)\s*cl\b", title):
            continue
        attr = [a for a in (p.get("attributes") or {}).get("Produttore") or [] if a]
        parts = [x.strip() for x in title.split(",") if x.strip()]
        if len(parts) >= 3 and len(parts[-1].split()) == 1 and not find_vintage(parts[-1]):
            parts = parts[:-1]                             # '..., Francesconi Paolo, Faenza': town
        prod, wine = None, None
        for k, part in enumerate(parts):
            if k and len(part.split()) <= 4 and any(" " + _n(a) + " " in " " + _n(part) + " " for a in attr):
                prod, wine = part, ", ".join(parts[:k] + parts[k + 1:])
        if prod is None:
            for a in attr:                                 # attribute inside the name: 'Domus Caia ... Ferrucci'
                if " " + _n(a) + " " in " " + _n(title) + " ":
                    prod = a
        if prod is None and len(parts) >= 2 and not find_vintage(parts[-1]) and len(parts[-1].split()) <= 4 \
                and not re.search(r"(?i)provenza|borgogna|toscana|piemonte|docg?\b|igt|riserva|brut|extra|"
                                  r"nature|rosso|bianco|blanc|premier|grand cru", parts[-1]):
            prod, wine = parts[-1], ", ".join(parts[:-1])
        if prod is None:
            prod = guess(title)
        if not prod:
            continue
        if wine is None:
            wine = ", ".join(parts)
            words, pw = wine.split(), _n(prod).split()
            for k in range(len(words) - len(pw), -1, -1):  # cut the producer out of the title
                if _n(" ".join(words[k:k + len(pw)])).split() == pw:
                    wine = " ".join(words[:k] + words[k + len(pw):])
                    break
        wine = clean_space(re.sub(r"\s*,\s*(?=,|$)", "", wine)).strip(" ,.") or title
        price = int(p["price"]) / 10 ** int(p.get("minor", 2)) if p.get("price") else None
        rows.append(_mk(venue_id, sec, wine, prod, title, price))
    return rows



# ==========================================================================
# 1094 La Bottega del Vino (PrestaShop with a Creative Elements theme: the
# generic prestashop fetcher finds no 'product-miniature' articles). Pages
# ?page=N until no new product; titles 'Wine Producer 2022 13%vol' -> producer
# from the shared producer list, rows without one dropped; bulk wine skipped.
# ==========================================================================
def b09_presta_pages_fetch(list_url: str) -> bytes:
    s, pages, seen = requests.Session(), [], set()
    for n in range(1, 30):
        url = list_url + ("&" if "?" in list_url else "?") + f"page={n}"
        html = _pget(url, s).text
        ids = set(re.findall(r'data-id-product="(\d+)"', html))
        if not ids or ids <= seen:
            break
        seen |= ids
        pages.append({"url": url, "html": html})
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def b09_bottega(venue_id: str, raw: bytes) -> list[WineRow]:
    from .shops import _section_from_words
    rows, seen = [], set()
    for pg in json.loads(raw)["pages"]:
        for art in _soup(pg["html"]).select("article[data-id-product]"):
            pid = art.get("data-id-product")
            if pid in seen:
                continue
            seen.add(pid)
            parts = [t for t in art.stripped_strings if t.lower() != "anteprima"]
            pr = next((t for t in parts if re.search(r"\d+,\d{2}\s*€", t)), None)
            title = next((t for t in parts if t != pr), None)
            if not title or not pr:
                continue
            t = clean_space(re.sub(r"(?i)\b\d{1,2}(?:,\d?)?\s*%\s*vol\b|\b75\s*cl\b|\(biologico\)", " ", title))
            if re.search(r"(?i)sfuso|bag in box|\blitri\b|\b5\s*l\b", t) or BIG.search(t) or HALF.search(t):
                continue
            wine, prod = _guess_split(t)
            if not prod:
                continue
            wine = clean_space(re.sub(r"\s+-\s*(?=-|$)|^-\s*", " ", wine)).strip(" -,")
            rows.append(_mk(venue_id, _section_from_words(t), _title(wine) if wine.isupper() else wine, prod, title,
                            parse_price(pr), guessed=True))
    return rows



# ==========================================================================
# 1093 Enoteca Benincasa (Shopify): titles 'WINE DOC 2012 PRODUCER ML 750 cod X';
# vendor = producer. Only 75 cl bottles (spirits are 70 cl, liqueurs and food
# have other sizes); size, code and producer cut from the name.
# ==========================================================================
def b09_benincasa(venue_id: str, raw: bytes) -> list[WineRow]:
    from .pipeline import ALL_IMPORTERS
    from .producers import _n
    out = []
    for r in ALL_IMPORTERS["shopify"](venue_id, raw):
        t = r.wine
        if not re.search(r"(?i)\bML\.?\s*750\b", t) or re.search(r"(?i)grappa|liquor|brandy|whisky|amaro|"
                                                                   r"distillat|birra|aceto|olio\b", t):
            continue
        t = re.sub(r"(?i)\s*\bML\.?\s*750\b.*$", "", t)
        prod = r.producer or ""
        if prod:
            words, pw = t.split(), _n(re.sub(r"(?i)^(?:cantina|cantine|tenuta|az\.? agr\.?)\s+", "", prod)).split()
            for k in range(len(words) - len(pw), -1, -1):
                if pw and _n(" ".join(words[k:k + len(pw)])).split() == pw:
                    words = words[:k] + words[k + len(pw):]
                    break
            t = " ".join(words)
        t = clean_space(t).strip(" -")
        if not t:
            continue
        r.wine, r.producer = _title(t), _title(prod) or None
        out.append(r)
    return out



# ==========================================================================
# HTML helpers
# ==========================================================================
def _html_lines(raw: bytes, select: str | None = None) -> list[str]:
    soup = _soup(raw)
    for t in soup(["script", "style", "noscript", "header", "footer", "nav"]):
        t.decompose()
    roots = soup.select(select) if select else [soup]
    out = []
    for r in roots:
        out += [clean_space(x) for x in r.get_text("\n").splitlines() if clean_space(x) and clean_space(x) != "\u200b"]
    return out


PRICE_LINE = re.compile(r"^(?P<pre>.*?)\s*€\s*(?P<price>\d{1,4}(?:[.,]\d{1,2})?)\s*(?:€)?$|"
                        r"^(?P<pre2>.*?)\s*(?P<price2>\d{1,4}(?:[.,]\d{1,2})?)\s*€$")


def _upper_blocks(venue_id: str, lines: list[str], *, default: str = "Rossi", stop_rx=None) -> list[WineRow]:
    """Blocks 'PRODUCER / Wine (one or more lines) / € 25'; upper-case lines in front of the
    producer are headings (sections, regions)."""
    rows, section, block, seen, skip = [], default, [], set(), False
    for s in lines:
        if stop_rx and stop_rx.search(s):
            break
        m = PRICE_LINE.match(s)
        if not m:
            block.append(s)
            continue
        pre = (m.group("pre") if m.group("price") else m.group("pre2")) or ""
        price = m.group("price") or m.group("price2")
        if pre:
            block.append(pre)
        ups = [i for i, x in enumerate(block) if x.isupper() and len(x) < 60]
        if ups and ups[-1] < len(block) - 1:
            pi = ups[-1]
            for h in block[:pi]:
                if h.isupper():
                    if SKIP_HEAD.search(h):
                        skip = True
                    elif _sec(h):
                        section, skip = h, False
            prod, wine = block[pi], clean_space(" ".join(block[pi + 1:]))
            wine = re.sub(r"\(\s+", "(", re.sub(r"\s+\)", ")", wine))
            key = (wine.lower(), prod.lower())
            if not skip and key not in seen and not (HALF.search(wine) or BIG.search(wine) or GLASS.search(wine)):
                seen.add(key)
                rows.append(_mk(venue_id, _sec(section, default), wine, _title(prod), " | ".join(block + [s]),
                                _price(price)))
        block = []
    return rows


def b09_enoteca_romana(venue_id: str, raw: bytes) -> list[WineRow]:
    """1088 Enoteca Romana (Pagelayer tabs BOLLICINE / BIANCHI / ROSSI / INTERNAZIONALI / DULCIS IN FUNDO,
    accordions per region): 'PRODUCER / Wine / € 25'. Glasses, magnums and spirits tabs skipped."""
    soup = _soup(raw)
    rows, seen = [], set()
    for tab in soup.select("[pagelayer-tab-title]"):
        title = tab.get("pagelayer-tab-title") or ""
        if re.search(r"(?i)calice|magnum|alcolic", title):
            continue
        for acc in tab.select(".pagelayer-accordion-tabs"):
            head = acc.get_text(" ", strip=True)
            if SKIP_HEAD.search(head) or re.search(r"(?i)alcolic", head):
                continue
            body = acc.find_next_sibling()
            if body is None:
                continue
            lines = [clean_space(x) for x in body.get_text("\n").splitlines() if clean_space(x)]
            sec = head if _sec(head) else ("Dolci" if re.search(r"(?i)dulcis", title) else title)
            for r in _upper_blocks(venue_id, lines, default=_sec(sec, "Rossi")):
                if (r.wine.lower(), (r.producer or "").lower()) not in seen:
                    seen.add((r.wine.lower(), (r.producer or "").lower()))
                    rows.append(r)
    return rows



# ==========================================================================
# 1109 I Pazzi di Flemming: .vino-item.<Category> cards; producer in the <i>
# '- Az.Ag.Tizzano, Casalecchio di Reno, Bo'; bottle price after the bottle icon.
# ==========================================================================
PAZZI_SEC = {"bollicine_italia": "Bollicine", "bollicine_europa": "Bollicine", "champagne": "Champagne",
             "bianchi": "Bianchi", "riesling": "Bianchi", "rossi": "Rossi", "rosati": "Rosati",
             "dolci-porto-cherry": "Dolci", "dolci": "Dolci", "rose": "Rosati"}


def b09_pazzi(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for it in _soup(raw).select("div.vino-item"):
        cls = [c.lower() for c in it.get("class", []) if c != "vino-item"]
        sec = next((PAZZI_SEC[c] for c in cls if c in PAZZI_SEC), None)
        if not sec:
            continue                                       # large formats, alcohol-free, ...
        name_el, desc, price_el = (it.select_one(".menu-item-name"), it.select_one(".menu-item-description"),
                                   it.select_one(".menu-item-price"))
        if not name_el or not price_el:
            continue
        name = clean_space(name_el.get_text(" "))
        pi = desc.select_one("i") if desc else None
        prod = clean_space(pi.get_text(" ")).lstrip("- ").strip() if pi else ""
        prod = re.split(r"\s*,\s*|\s+-\s+", re.sub(r"(?i)^(?:az\.?\s?ag(?:r)?\.?|azienda agricola|soc\.? agr\.?)\s*", "",
                                                   prod))[0].strip()
        bott = price_el.find("img", src=re.compile(r"bott"))
        sp = bott.find_next("span") if bott else None
        if not sp or not prod:
            continue
        name = re.sub(r"^CHAMPAGNE\s+", "Champagne ", name)
        if prod and name.lower().startswith("champagne " + prod.lower()):
            name = clean_space(name[len("champagne ") + len(prod):]).lstrip("- ")
        if BIG.search(name) or HALF.search(name):
            continue
        g = None
        if desc:
            first = clean_space(desc.find(string=True) or "")
            g = first if re.search(r"%|uve|vitign", first, re.I) else None
        rows.append(_mk(venue_id, sec, name, prod, clean_space(it.get_text(" "))[:300], _price(sp.get_text(strip=True)),
                        grapes=g))
    return rows



# ==========================================================================
# 1135 Peccato di Gola Cervia: tabs (#pdg-vini-N, labels in .pdg-nav), groups
# '.pdg-group-title', entries 'strong' name + '.pdg-price' + '.pdg-detail'
# ('Denomination<br>Producer D.O.C.'). Beer, glasses and half-bottle tabs skipped.
# ==========================================================================
DOC_TAIL = re.compile(r"\s*\b(?:D\.?O\.?C\.?G?\.?|I\.?G\.?[PT]\.?|D\.?O\.?P\.?|DOCG?|IGT|IGP|DOP)(?=\s|$).*$")


def b09_peccato(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    labels = {a.get("href", "").lstrip("#"): a.get_text(" ", strip=True) for a in soup.select(".pdg-nav a")}
    rows = []
    for tab in soup.select("[id^=pdg-vini-]"):
        if SKIP_HEAD.search(labels.get(tab.get("id"), "")):
            continue
        for g in tab.select(".pdg-group"):
            gt = g.select_one(".pdg-group-title")
            sec = gt.get_text(" ", strip=True) if gt else ""
            if SKIP_HEAD.search(sec) or re.search(r"(?i)in bottiglia", sec):
                continue
            for e in g.select(".pdg-entry"):
                nm, pr, det = e.select_one("strong"), e.select_one(".pdg-price"), e.select_one(".pdg-detail")
                if not nm or not pr:
                    continue
                name = clean_space(nm.get_text(" ")).lstrip("★ ").strip()
                dl = [clean_space(x) for x in det.get_text("\n").splitlines() if clean_space(x)] if det else []
                prod = DOC_TAIL.sub("", dl[-1]).strip() if dl else None
                denom = " ".join(dl[:-1])
                if dl and prod != dl[-1].strip():
                    denom = clean_space(denom + " " + dl[-1][len(prod):].strip(" "))
                wine = clean_space(f"{name} {denom}") if denom and denom.lower() not in name.lower() else name
                if HALF.search(wine) or BIG.search(wine):
                    continue
                rows.append(_mk(venue_id, _sec(sec, "Rossi"), wine, prod or None, " | ".join([name] + dl),
                                parse_price(pr.get_text())))
    return rows


# ==========================================================================
# 1149 Il Cardello: blocks 'Name / d.o.c. Producer / [town] / € 18,00'; the list
# is printed twice (deduplicated). Headings: Vini Bianchi, regions...
# ==========================================================================
DENOM_PREFIX = re.compile(r"^(?:d\.o\.c\.g\.|d\.o\.c\.|i\.g\.p\.|i\.g\.t\.|d\.o\.p\.|a\.o\.c\.|vsq|v\.s\.q\.)\s*", re.I)


def b09_cardello(venue_id: str, raw: bytes) -> list[WineRow]:
    """Table rows: name | [denomination] producer | town | € price, under h2 (type) / h3 (region)."""
    rows, seen, section, skip = [], set(), "Bollicine", False
    for e in _soup(raw).find_all(["h2", "tr"]):
        if e.name == "h2":
            h = e.get_text(" ", strip=True)
            skip = bool(SKIP_HEAD.search(h) or re.search(r"(?i)acqua|caffett|meditazione|casa", h))
            section = section if skip else h
            continue
        tds = [clean_space(td.get_text(" ")) for td in e.find_all("td")]
        if skip or len(tds) < 3 or not re.search(r"€\s*\d", tds[-1]):
            continue
        name = tds[0]
        prod = DENOM_PREFIX.sub("", tds[1]).strip() if len(tds) >= 4 else None
        denom = DENOM_PREFIX.match(tds[1]) if len(tds) >= 4 else None
        key = (name.lower(), (prod or "").lower())
        if key in seen or HALF.search(name) or BIG.search(name) or NOT_WINE.search(name):
            continue
        seen.add(key)
        wine = name + (" " + denom.group(0).strip().upper().replace(".", "") if denom else "")
        rows.append(_mk(venue_id, _sec(section, "Rossi"), wine, prod or None, " | ".join(tds), parse_price(tds[-1])))
    return rows


# ==========================================================================
# 1151 Osteria Malabocca: 'Wine ... Az. Agr. Producer' / 'Alcool: 12%' / '18'
# under headings Bolle, Bolle Rosate, Bianchi...; '(esaurito)' skipped.
# ==========================================================================
PROD_TAIL = re.compile(r"\s+(?:Az\.?\s?Agr(?:icola)?\.?|Az\.?\s?Vinicola|Azienda Agricola|Az\.|Cantina|Cantine|"
                       r"Tenuta|Fattoria|Soc\.?\s?Agr\.?|Podere|Maison|Domaine)\s*(?P<p>[^,()]+?)\s*$")


def b09_malabocca(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows, section, skip, name = [], "", True, None
    for s in lines:
        if s.startswith("Alcool"):
            continue
        if re.fullmatch(r"\d{1,4}(?:[.,]\d{1,2})?", s):
            if name and not skip and not re.search(r"(?i)esaurit|non disponibil", name):
                m = PROD_TAIL.search(name)
                wine, prod = (name[:m.start()], m.group("p")) if m else (name, None)
                if m and m.group(0).strip().split()[0] in ("Cantina", "Cantine", "Tenuta", "Fattoria", "Podere",
                                                            "Maison", "Domaine"):
                    prod = clean_space(m.group(0))
                wine = clean_space(wine).strip(" ,")
                if not (HALF.search(wine) or BIG.search(wine) or GLASS.search(wine)):
                    rows.append(_mk(venue_id, _sec(section, "Rossi"), wine, prod, f"{name} | {s}", _price(s)))
            name = None
            continue
        if len(s) < 30 and (_sec(s) or SKIP_HEAD.search(s) or re.fullmatch(r"(?i)bolle.*", s)):
            skip = bool(SKIP_HEAD.search(s)) or bool(GLASS.search(s))
            section = "Bollicine " + s if re.match(r"(?i)bolle", s) else s
            continue
        name = s
    return rows



# ==========================================================================
# 1147 La Grotta (Brisighella): .ListaVini with h2 type / h3-h4 origin /
# h5 producer headings and li.wines (winename, wineyear, wineprice, winedescription).
# ==========================================================================
def b09_grotta(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, prod = [], "", None
    root = _soup(raw).select_one(".ListaVini") or _soup(raw)
    for e in root.find_all(["h2", "h5", "li"]):
        if e.name == "h2":
            t = e.get_text(" ", strip=True)
            section = t if "level-1" in (e.get("class") or []) or not _sec(section) else (
                section if not _sec(t) else t) if False else (t if _sec(t) else section if
                                                                    "level-2" in (e.get("class") or []) else t)
            continue
        if e.name == "h5":
            prod = e.get_text(" ", strip=True)
            continue
        if "wines" not in (e.get("class") or []):
            continue
        g = lambda c: clean_space(e.select_one("." + c).get_text(" ")) if e.select_one("." + c) else ""
        name, year, price, desc = g("winename"), g("wineyear"), g("wineprice"), g("winedescription")
        if not name or HALF.search(name) or BIG.search(name):
            continue
        wine = name + (f" {year}" if re.fullmatch(r"(?:19|20)\d{2}", year) and year not in name else "")
        rows.append(_mk(venue_id, _sec(section, "Rossi"), wine, prod, f"{prod} | {name} | {year} | {price}",
                        parse_price(price.replace("Prezzo:", "")), grapes=desc or None))
    return rows


# ==========================================================================
# 1148 Albergo La Rocca: Rmenu cards 'Name, Producer, Denomination 2019 | 12% | 750ml'
# with .MPrezzo, under h2.MNomeCat. Producer recognised from the shared list.
# ==========================================================================
def b09_rocca(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for cat in _soup(raw).select(".MCartaMenu"):
        h = cat.select_one("h2.MNomeCat")
        sec = h.get_text(" ", strip=True) if h else ""
        if SKIP_HEAD.search(sec):
            continue
        for el in cat.select(".MElemento"):
            t, pr = el.select_one(".MTitolo"), el.select_one(".MPrezzo")
            if not t or not pr:
                continue
            title = clean_space(t.get_text(" "))
            parts = [clean_space(x) for x in title.split("|")]
            fmt = next((x for x in parts[1:] if re.search(r"(?i)\bml\b|\bl\b|cl\b", x)), "")
            name = parts[0].strip(" ,")
            if HALF.search(fmt + " " + name) or BIG.search(fmt + " " + name) or re.search(r"(?i)\b(?:375|500|1500)\s*ml", fmt):
                continue
            from .producers import guess
            cp = [x.strip() for x in name.split(",")]
            pref = next((x for x in cp[1:] if re.match(r"(?i)(?:az\.?\s?ag|soc\.?\s?agr|azienda|fattoria|tenuta|cantina)", x)), None)
            prod = re.sub(r"(?i)^(?:az\.?\s?agr?(?:icola)?\.?|soc\.?\s?agr\.?)\s*", "", pref) if pref else guess(name)
            wine = ", ".join(x for x in cp if x != pref) if pref else name
            rows.append(_mk(venue_id, _sec(sec, "Rossi"), wine, prod, title, parse_price(pr.get_text(" ")),
                            guessed=pref is None and prod is not None))
    return rows


# ==========================================================================
# 1155 La Cucoma: upper-case denomination heading, then '“Name” Producer (region)  25,00'
# lines and grape lines; sections (Metodo classico, Vini bianchi...) as text.
# ==========================================================================
def b09_cucoma(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows, section, denom, skip, started = [], "", "", False, False
    for s in lines:
        if re.fullmatch(r"(?i)metodo classico", s):
            started = True
        if not started or re.fullmatch(r"(?i)slide title|write your caption here|button", s):
            continue
        m = re.match(r"^(?P<body>.*?\S)\s+(?P<price>\d{1,4},\d{2})\b(?P<rest>.*)$", s)
        if m:
            if skip:
                continue
            body = m.group("body")
            q = re.search(r"[“\"](?P<n>[^”\"]+)[”\"]", body)
            name, prod = (q.group("n").strip(), body[:q.start()] + " " + body[q.end():]) if q else ("", body)
            prod = clean_space(re.sub(r"\([^)]*\)", "", prod)).strip(" -")
            prod = re.split(r"\s+(?=\d+\s*%|Pinot\b|Chardonnay\b)", prod)[0]
            wine = clean_space(f"{_title(denom)} {name}" if denom else name) or prod
            if HALF.search(wine) or BIG.search(wine):
                continue
            rows.append(_mk(venue_id, _sec(section, "Rossi"), wine, prod or None, f"{denom} | {s}",
                            _price(m.group("price"))))
            continue
        if s.isupper() and len(s) < 80 and not re.search(r"\d+\s*%", s):
            denom = s
            continue
        if len(s) < 40 and (_sec(s) or SKIP_HEAD.search(s)):
            skip = bool(SKIP_HEAD.search(s) or re.search(r"(?i)piccoli formati", s))
            section, denom = s, ""
    return rows


# ==========================================================================
# 1134 Ristorante Capitano: h3 groups, '<span>Wine Producer (BS) € 49</span>' lines;
# producer recognised from the shared list (else none).
# ==========================================================================
def b09_capitano(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, skip = [], "Bollicine", False
    soup = _soup(raw)
    for e in soup.find_all(["h3", "span"]):
        t = clean_space(e.get_text(" "))
        if e.name == "h3":
            skip = bool(SKIP_HEAD.search(t) or NOT_WINE.search(t))
            if not skip:                                   # regions after the sparkling groups are whites
                section = t if _sec(t) else ("Bianchi" if _sec(section) in ("Champagne", "Bianchi") else section)
            continue
        m = re.match(r"^(?P<body>.+?)\s*€\s*(?P<price>\d{1,4}(?:[.,]\d{1,2})?)$", t)
        if not m or e.find("span") or skip:
            continue
        body = m.group("body")
        prov = re.search(r"\s*\(([A-Z]{2})\)\s*$", body)
        body = body[:prov.start()] if prov else body
        if HALF.search(body) or BIG.search(body) or GLASS.search(body):
            continue
        wine, prod = _guess_split(body)
        rows.append(_mk(venue_id, _sec(section, "Rossi"), wine, prod, t, _price(m.group("price")),
                        guessed=prod is not None))
    return rows



# ==========================================================================
# Simple HTML line lists
# ==========================================================================
def b09_dina(venue_id: str, raw: bytes) -> list[WineRow]:
    """1132 Ristorante dalla Dina (home page, #tab-vini): '.vini-section-label' groups, items
    'Wine Producer — Region' + price; producer recognised from the shared producer list; magnums skipped."""
    tab = _soup(raw).select_one("#tab-vini")
    if tab is None:
        return []
    rows, section = [], ""
    for e in tab.find_all(["span", "div"]):
        cls = e.get("class") or []
        if "vini-section-label" in cls:
            section = clean_space(e.get_text(" "))
            continue
        if "menu-item" not in cls:
            continue
        n, p = e.select_one(".menu-item-name"), e.select_one(".menu-item-price")
        if not n or not p:
            continue
        name = clean_space(n.get_text(" "))
        body, _, region = name.partition(" — ")
        if BIG.search(body + " " + section) or HALF.search(body) or SKIP_HEAD.search(section):
            continue
        wine, prod = _guess_split(body)
        from .shops import _section_from_words
        rows.append(_mk(venue_id, _sec(section) or _section_from_words(body), wine, prod, name, parse_price(p.get_text()),
                        region=region or None, guessed=prod is not None))
    return rows


def b09_cavecia(venue_id: str, raw: bytes) -> list[WineRow]:
    """1087 Da Ca' Vecia (Wix menu page): 'Wine “Name“ Producer ........ €14,00' under upper-case
    headings; tap wine, glasses, 375 ml bottles and lines without a producer skipped (Paolo)."""
    lines = [l.replace("\u200b", "").strip() for l in _html_lines(raw)]
    rows, section, skip = [], "", True
    for s in lines:
        if not s:
            continue
        m = re.match(r"^(?P<body>.+?)\s*[.…]{3,}\s*€\s*(?P<price>\d{1,4}(?:[.,]\d{2})?)\s*$", s)
        if not m:
            if s.isupper() and len(s) < 40:
                skip = bool(SKIP_HEAD.search(s) or re.search(r"(?i)spina|dolci|antipast|primi|second|contorn", s))
                section = s
            continue
        body = m.group("body").strip(" .")
        if skip or HALF.search(body) or re.search(r"(?i)\bml\.?\s*375", body) or BIG.search(body):
            continue
        q = list(re.finditer(r"[“\"]([^“”\"]+)[“”\"]", body))
        prod = None
        if q and body[q[-1].end():].strip(" .()"):
            prod = re.sub(r"\s*\([^)]*\)", "", body[q[-1].end():]).strip(" .")
            wine = body[:q[-1].end()].strip()
        else:
            wine, prod = _guess_split(body)
        if not prod:
            continue
        rows.append(_mk(venue_id, _sec(section, "Rossi"), wine.replace("“", '"').replace("“", '"'), prod, s,
                        _price(m.group("price"))))
    return rows


def b09_veronesi(venue_id: str, raw: bytes) -> list[WineRow]:
    """1113 Il Veronesi (home page): 'Producer Wine ‘18' / '60' under 'Bollicine e Rifermentati',
    'Vini Bianchi'... and region lines; producer = repeated prefix / known producer (roma.ProducerSplitter)."""
    from .roma import ProducerSplitter
    lines = _html_lines(raw)
    start = next((i for i, l in enumerate(lines) if re.match(r"(?i)bollicine", l)), None)
    if start is None:
        return []
    items, section, prev, group, n_bolle = [], "Bollicine", None, "", 0
    for s in lines[start:]:
        if re.fullmatch(r"\d{1,4}(?:[.,]\d{1,2})?", s):
            if prev:
                items.append((section, prev, s))
            prev = None
            continue
        if re.match(r"(?i)^bollicine", s):
            n_bolle += 1
            if n_bolle > 1:
                break                                      # the list is printed twice; food follows
        if re.fullmatch(r"(?i)europei", s):
            group = section = "Bianchi europei"
            prev = None
            continue
        if re.match(r"(?i)^(?:bollicine|vini |rossi|bianchi|rosati|champagne|dolci|passiti)", s) and len(s) < 40:
            section, prev = s, None
            if not re.match(r"(?i)champagne", s):
                group = ""
            continue
        if prev is not None and group:
            section = group                                # a region line after Champagne: back to the group
        if SKIP_HEAD.search(s) and len(s) < 40:
            break
        prev = s
    splitter = ProducerSplitter([x[1] for x in items])
    rows, seen = [], set()
    for sec, name, price in items:
        if HALF.search(name) or BIG.search(name) or name in seen:
            continue
        seen.add(name)
        from .producers import guess
        g = guess(name)
        if g:
            wine, prod = _guess_split(name)
            guessed = False
        else:
            wine, prod, guessed = splitter.split(name)
        from .shops import _section_from_words
        sec = _section_from_words(name) if sec == "Bianchi europei" else _sec(sec, "Rossi")
        rows.append(_mk(venue_id, sec, wine, prod, f"{name} | {price}", _price(price), guessed=guessed))
    return rows


def b09_veliero(venue_id: str, raw: bytes) -> list[WineRow]:
    """1136 Il Veliero: 'WINE "Producer" [zone]' lines (no prices online) under 'Vini Bianchi' /
    regions; half-bottle groups skipped. The page declares UTF-8 but is Latin-1."""
    import html as htmllib
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    lines = [htmllib.unescape(htmllib.unescape(l)) for l in _html_lines(text.encode("utf-8"))]
    rows, section, skip = [], "", True
    for s in lines:
        q = re.match(r'^(?P<w>[^"]+?)\s*"\s*(?P<p>[^"]+?)\s*"\s*(?P<rest>.*)$', s)
        if q and q.group("w").split()[0].isupper():
            w = clean_space(q.group("w") + " " + q.group("rest"))
            if skip or HALF.search(w) or BIG.search(w):
                continue
            rows.append(_mk(venue_id, _sec(section, "Rossi"), _title(q.group("w")) + (" " + q.group("rest") if
                            q.group("rest") else ""), q.group("p").strip(), s, None))
            continue
        if len(s) < 50 and '"' not in s:
            if HALF.search(s) or SKIP_HEAD.search(s) or re.search(r"(?i)bevande|caff|liquori|acqua|dessert", s):
                skip = True
            elif re.match(r"(?i)(?:vini |rossi|bianchi|spumanti|champagne)", s):
                section, skip = s, False
    return rows



def _dash_list(venue_id, raw, start_rx, line_rx, stop_rx=None):
    """Price-less HTML lists: one wine per line, matched by line_rx (groups w, p); short lines are
    section headings (half bottles, beer, spirits and the like switch skipping on)."""
    lines = _html_lines(raw)
    st = next((i for i, l in enumerate(lines) if re.search(start_rx, l)), None)
    if st is None:
        return []
    rows, section, skip, seen = [], "", False, set()
    for s in lines[st:]:
        if stop_rx and re.search(stop_rx, s):
            break
        m = re.match(line_rx, s)
        if m and m.group("p") and m.group("w"):
            w, p = clean_space(m.group("w")).strip(" ,-"), clean_space(m.group("p")).strip(" ,-")
            key = (w.lower(), p.lower())
            if skip or HALF.search(s) or BIG.search(s) or re.search(r"(?i)37[,.]?5\s*cl|0[,.]375", s) or key in seen:
                continue
            seen.add(key)
            rows.append(_mk(venue_id, _sec(section, "Rossi"), w.replace("“", '"').replace("”", '"'), p, s, None))
            continue
        if len(s) < 45 and not re.search(r"[“”\"]", s) and (HALF.search(s) or not re.search(r"\d", s)):
            if HALF.search(s) or SKIP_HEAD.search(s) or NOT_WINE.search(s) or re.search(r"(?i)mezz|birr|dessert|passit", s):
                skip = True
            elif _sec(s) or re.search(r"(?i)^(?:vini|lambrus|franciacorta|valdobbiadene|prosecco)", s):
                section, skip = s, False
    return rows


def b09_vecchialama(venue_id: str, raw: bytes) -> list[WineRow]:
    """1096 Vecchia Lama: 'Wine DOC 2025 - Producer' lines, no prices online; half bottles, dessert
    wines and beer skipped (Paolo)."""
    return _dash_list(venue_id, raw, r"^Bollicine$", r"^(?P<w>.+?)\s*-\s*(?P<p>[^-]+)$", r"(?i)le birre")


def b09_aragosta(venue_id: str, raw: bytes) -> list[WineRow]:
    """1095 L'Aragosta: 'Wine “Producer”' lines (no prices online); 37,5 cl bottles skipped."""
    return _dash_list(venue_id, raw, r"(?i)^rossi fermi",
                      r"^(?P<w>[^“”\"]+?)\s*[“\"](?P<p>[^“”\"]+)[”\"]\s*$")



# ==========================================================================
# 1146 Fiuvino (Faenza, Aruba Supersite shop): '/shop/list?page=N' pages with
# '541194 - Producer - Wine 2018' / '€' / '62.00' cards.
# ==========================================================================
def b09_supersite_pages_fetch(list_url: str) -> bytes:
    s, pages, seen = requests.Session(), [], set()
    for n in range(1, 25):
        url = re.sub(r"page=\d+", f"page={n}", list_url) if "page=" in list_url else \
            list_url + ("&" if "?" in list_url else "?") + f"page={n}"
        html = _pget(url, s).text
        ids = set(re.findall(r'href="[^"]*/shop/products/([^"?#]+)"', html))
        if not ids or ids <= seen:
            break
        seen |= ids
        pages.append({"url": url, "html": html})
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


FIUVINO_SPIRITS = re.compile(r"(?i)distill|spirits|el dorado|ron barcelo|signature island|whitley neill|\bpoli\b|"
                             r"sibona|sciabola|caorunn|bonollo")


def b09_fiuvino(venue_id: str, raw: bytes) -> list[WineRow]:
    from .shops import _section_from_words
    rows, seen = [], set()
    for pg in json.loads(raw)["pages"]:
        lines = _html_lines(pg["html"].encode())
        for i, l in enumerate(lines):
            m = re.match(r"^(\d{5,7})\s+-\s+(.+)$", l)
            if not m or m.group(1) in seen:
                continue
            nxt = lines[i + 1:i + 5]
            pr = next((x for x in nxt if re.fullmatch(r"\d{1,5}[.,]\d{2}", x)), None)
            if not pr:
                continue
            seen.add(m.group(1))
            parts = [x.strip() for x in m.group(2).split(" - ")]
            text = " ".join(parts)
            if NOT_WINE.search(text) or BIG.search(text) or HALF.search(text) or len(parts) < 2 or \
                    FIUVINO_SPIRITS.search(parts[0]):
                continue
            prod, wine = parts[0], " ".join(parts[1:])
            sec = _sec(text) or _section_from_words(f"{prod} {wine}")
            if sec is None:
                continue
            rows.append(_mk(venue_id, sec, wine, prod, l, _price(pr)))
    return rows



def b09_tondelli(venue_id: str, raw: bytes) -> list[WineRow]:
    """1086 Enoteca Tondelli (shop selection page): 'Wine [– Producer]' / '€ 30,00' line pairs; producer
    after '–', else recognised from the shared producer list; spirits, liqueurs, 0,375 / 1,5 lt skipped."""
    from .shops import _section_from_words
    lines = _html_lines(raw)
    st = next((i for i, l in enumerate(lines) if l.startswith("Ecco una piccola")), None)
    if st is None:
        return []
    rows, prev = [], None
    for s in lines[st + 1:]:
        m = re.fullmatch(r"(?:€\s*)?(\d{1,4},\d{2})\s*(?:€)?", s)
        if m and prev:
            body = prev
            prev = None
            if NOT_WINE.search(body) or re.search(r"(?i)nocino|liquore|\b0,(?:375|50|70)\s*lt|\b1(?:,5)?\s*lt|magnum", body):
                continue
            if " – " in body:
                wine, prod = [x.strip() for x in body.rsplit(" – ", 1)]
                if re.fullmatch(r"(?i)bianco|rosso.*", prod):
                    wine, prod = body, None
            else:
                wine, prod = body, None
            if not prod:
                wine, prod = _guess_split(body)
            sec = _sec(body) or _section_from_words(body)
            rows.append(_mk(venue_id, sec, wine, prod, f"{body} | {s}", _price(m.group(1)), guessed=prod is not None and " – " not in body))
            continue
        if s.startswith("This website uses cookies"):
            break
        prev = s
    return rows



def b09_subpages_fetch(list_url: str) -> bytes:
    """'page_url | regex-for-links | regex-to-skip' -> the HTML of every linked page (one JSON blob)."""
    parts = [p.strip() for p in list_url.split(" | ")]
    page, want = parts[0], re.compile(parts[1], re.I)
    skip = re.compile(parts[2], re.I) if len(parts) > 2 else None
    s = requests.Session()
    html = _pget(page, s).text
    urls = []
    for href in re.findall(r'href="([^"]+)"', html):
        u = urljoin(page, href.replace("&amp;", "&")).split("#")[0]
        if want.search(u) and not (skip and skip.search(u)) and u not in urls and u.rstrip("/") != page.rstrip("/"):
            urls.append(u)
    pages = [{"url": u, "html": _pget(u, s).text} for u in urls[:40]]
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def b09_barcaccia(venue_id: str, raw: bytes) -> list[WineRow]:
    """1116 La Barcaccia: one page per region: 'VINI BIANCHI' / '- Wine -' / 'Producer', or on the
    sparkling, world and dessert pages '- Wine - Producer' (no prices); beer page skipped by the fetcher."""
    rows, seen = [], set()
    for pg in json.loads(raw)["pages"]:
        lines = _html_lines(pg["html"].encode())
        st = next((i for i, l in enumerate(lines) if l.startswith("I vini della")), None)
        if st is None:
            st = next((i for i, l in enumerate(lines) if l == "/" and i + 2 < len(lines)), None)
            if st is None:
                continue
            st += 2
            region = lines[st]
        else:
            region = lines[st - 1]
        section, wine = _sec(region), None
        for l in lines[st + 1:]:
            if l.startswith("Prenota il tuo tavolo"):
                break
            m2 = re.fullmatch(r"-\s*(.+?)\s+-\s+(.+)", l)
            m = re.fullmatch(r"-\s*(.+?)\s*-", l)
            if m:
                wine = m.group(1)
                continue
            if m2:
                wine, l = m2.group(1), m2.group(2)
            elif l.isupper() and len(l) < 40 and not wine:
                section = _sec(l) or section
                continue
            if wine:
                key = (wine.lower(), l.lower())
                if key not in seen and not (HALF.search(wine) or BIG.search(wine) or NOT_WINE.search(wine)):
                    seen.add(key)
                    reg = region if region and not _sec(region) else None
                    rows.append(_mk(venue_id, section or "Vini", wine, l, f"{region} | {wine} | {l}", None,
                                    region=reg if reg and "mondo" not in reg.lower() else None))
                wine = None
    return rows


REGION_IMPORTERS = {
    "b09_castello_pdf": b09_castello_pdf,
    "b09_calcagnino_pdf": b09_calcagnino_pdf,
    "b09_ore_pdf": b09_ore_pdf,
    "b09_al_porto_pdf": b09_al_porto_pdf,
    "b09_globus_pdf": b09_globus_pdf,
    "b09_tripunt_pdf": b09_tripunt_pdf,
    "b09_pierino_pdf": b09_pierino_pdf,
    "b09_sogno_pdf": b09_sogno_pdf,
    "b09_rosa_pdf": b09_rosa_pdf,
    "b09_zita_pdf": b09_zita_pdf,
    "b09_gnam_pdf": b09_gnam_pdf,
    "b09_baldini_pdf": b09_baldini_pdf,
    "b09_dubuto_pdf": b09_dubuto_pdf,
    "b09_sanbiagio_pdf": b09_sanbiagio_pdf,
    "b09_marittima": b09_marittima,
    "b09_stappami": b09_stappami,
    "b09_bottega": b09_bottega,
    "b09_benincasa": b09_benincasa,
    "b09_enoteca_romana": b09_enoteca_romana,
    "b09_pazzi": b09_pazzi,
    "b09_peccato": b09_peccato,
    "b09_cardello": b09_cardello,
    "b09_malabocca": b09_malabocca,
    "b09_grotta": b09_grotta,
    "b09_rocca": b09_rocca,
    "b09_cucoma": b09_cucoma,
    "b09_capitano": b09_capitano,
    "b09_dina": b09_dina,
    "b09_cavecia": b09_cavecia,
    "b09_veronesi": b09_veronesi,
    "b09_veliero": b09_veliero,
    "b09_vecchialama": b09_vecchialama,
    "b09_aragosta": b09_aragosta,
    "b09_fiuvino": b09_fiuvino,
    "b09_tondelli": b09_tondelli,
    "b09_barcaccia": b09_barcaccia,
}

REGION_FETCHERS = {
    "b09_page_pdfs": b09_page_pdfs_fetch,
    "b09_pdfs": b09_pdfs_fetch,
    "b09_passweb_multi": b09_passweb_multi_fetch,
    "b09_presta_pages": b09_presta_pages_fetch,
    "b09_supersite_pages": b09_supersite_pages_fetch,
    "b09_subpages": b09_subpages_fetch,
}
