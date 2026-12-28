"""Importers for batch 07 of Paolo's list of new venues (Emilia-Romagna outside
the provincial capitals: Riviera romagnola, Valmarecchia, Cesenate, Bolognese).
Sources are in sources_b07.json (ids ``n<census n>_<slug>``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``REGION_IMPORTERS`` under a ``b07_`` name. Paolo's
per-venue instructions (no glasses, half bottles, spirits, beer; magnums
dropped where he says so) are applied in each importer; pipeline.keep_row
removes the rest.
"""
from __future__ import annotations

import re

from .importers import pdf_to_text
from .model import WineRow
from .shops import _format, _section_from_words, _soup
from .textutil import clean_space, find_vintage

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<!\d){YEAR}(?!\d)")
PRICE_TOK = re.compile(r"^(?:€|euro|eur)?\s*(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:€|euro)?$", re.I)
SKIP_RX = re.compile(r"birr|beer|cocktail|distillat|grapp|whisk|\brum\b|\bgin\b|vodka|cognac|armagnac|calvados|"
                     r"amar[io]\b|liquor|analcol|alcol\s*free|dealcol|zero alcol|\bacqua\b|caff[eè]|vermouth|"
                     r"spritz|aperitiv|soft drink|bibite|tonic", re.I)
HALF_RX = re.compile(r"0[,.]375|37[,.]5\s*cl|\b375\s*ml|mezz[ae] bottigli|half bottle|piccolin|0[,.]50?\s*l|50\s*cl", re.I)
GLASS_RX = re.compile(r"calic[ei]|al bicchiere|by the glass|mescita|da brindare|coravin|caraff", re.I)


def _tidy(s: str | None) -> str:
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*.]+|[\s,;:–—\-|·•*.]+$", "", s or ""))


def _no_year(s: str) -> str:
    return _tidy(re.sub(r"\s+([,)])", r"\1", re.sub(r"\(\s*\)", " ", YEAR_RX.sub(" ", s))))


def _num(s: str) -> float | None:
    """'1.250,00' / '36,00' / '69.00' / '85' -> float."""
    t = re.sub(r"(?i)€|euro|eur", "", s or "").strip()
    if not t:
        return None
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?", t):
        t = t.replace(".", "")
    t = t.replace(",", ".")
    try:
        v = float(t)
    except ValueError:
        return None
    return v if v > 0 else None


def _fmt(*texts: str) -> int:
    t = " ".join(x or "" for x in texts)
    if re.search(r"jeroboam|3\s*l(?:itri|t)?\b", t, re.I):
        return 3000
    if re.search(r"magnum|1[,.]5\s*l", t, re.I):
        return 1500
    f = _format(t)
    return f or 750


def _row(vid, section, wine, producer, price, raw, *, glass=None, vintage=None, fmt=None, grapes=None,
         region=None) -> WineRow:
    wine_c = _no_year(wine) or clean_space(wine)
    producer = _tidy(producer) or None
    flags = []
    if not producer:
        flags.append("producer_missing")
    if price is None and glass is None:
        flags.append("price_missing")
    return WineRow(
        venue_id=vid, section=section or "", wine=wine_c, producer=producer,
        vintage=vintage if vintage is not None else find_vintage(wine),
        format_ml=fmt or _fmt(wine), price_bottle=price, price_glass=glass, region=region, grapes=grapes,
        raw=clean_space(raw)[:400], flags=flags)


def _unquote(s: str) -> str:
    return clean_space(re.sub(r"[“”\"«»]", " ", s))


def _cells(line: str) -> list[str]:
    return [c.strip() for c in re.split(r"\s{2,}|\t+", line.strip()) if c.strip()]


def _split_prices(cells: list[str]) -> tuple[list[str], list[float]]:
    prices = []
    while cells and PRICE_TOK.match(cells[-1]):
        prices.insert(0, _num(PRICE_TOK.match(cells[-1]).group(1)))
        cells = cells[:-1]
    return cells, prices


TYPE_WORDS = [
    (re.compile(r"champagne|francia.*bollic|bollicine francesi", re.I), "Champagne"),
    (re.compile(r"bollicin|spumant|metodo classico|frizzant|franciacorta|sparkling|bolle|charmat|trento\s*doc", re.I),
     "Bollicine"),
    (re.compile(r"rosat|ros[eéè]\b|rosé", re.I), "Rosati"),
    (re.compile(r"\borange|macerat", re.I), "Orange"),
    (re.compile(r"dolc|passit|dessert|liquoros|da meditazione|muffat", re.I), "Dolci"),
    (re.compile(r"bianc|white|blanc", re.I), "Bianchi"),
    (re.compile(r"ross[io]|\bred|rouge", re.I), "Rossi"),
]


def _type_of(s: str) -> str | None:
    for rx, name in TYPE_WORDS:
        if rx.search(s):
            return name
    return None


# ==========================================================================
# 933 La Siesta al Nona (Riccione): PDF, "wine   producer   bottle [glass]";
# the type heading (BIANCHI/BOLLICINE/CHAMPAGNE/ROSSI) is the page footer.
# ==========================================================================
def b07_siesta_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    for page in pdf_to_text(raw).split("\f"):
        lines = page.splitlines()
        foot = None
        for ln in lines:
            s = ln.strip()
            if re.fullmatch(r"BIANCHI|BOLLICINE|CHAMPAGNE|ROSSI|SPUMANTI METODO CLASSICO", s):
                foot = "Bollicine" if s.startswith("SPUMANTI") else s.title()
        sub = None
        for ln in lines:
            s = ln.strip()
            if not s:
                continue
            if re.fullmatch(r"[A-Z’'À-Ù .\-0-9,]+", s) and not re.search(r"\d{2},\d{2}", s):
                if re.search(r"ROSATI", s):
                    sub = "Rosati"
                elif re.search(r"DOLCI", s):
                    sub = "Dolci"
                elif re.search(r"MAGNUM", s):
                    sub = "Magnum"
                elif re.search(r"JEROBOAM", s):
                    sub = "Jeroboam"
                elif re.search(r"PICCOLINE", s):
                    sub = "Half"
                elif re.search(r"FRIZZANTI|SPUMANTI|CHARMAT", s):
                    sub = "Bollicine"
                continue
            cells, prices = _split_prices(_cells(ln))
            if not prices or len(cells) < 2:
                continue
            if sub == "Half" or HALF_RX.search(s):
                continue
            wine, producer = " ".join(cells[:-1]), cells[-1]
            sec = foot or "?"
            fmt = 750
            if sub in ("Rosati", "Dolci", "Bollicine"):
                sec = sub
            elif sub == "Magnum":
                fmt, sec = 1500, _type_of(wine) or "Bollicine"
            elif sub == "Jeroboam":
                fmt, sec = 3000, _type_of(wine) or "Bollicine"
            if sec == "Bianchi" and re.search(r"frizzant|spumant|brut|dosaggio", wine, re.I):
                sec = "Bollicine"
            rows.append(_row(vid, sec, _unquote(wine), producer, prices[0], ln, fmt=fmt,
                             glass=prices[1] if len(prices) > 1 else None))
    return rows


# ==========================================================================
# 935 Da Fino (Riccione): PDF, "Name [– Producer] YYYY   Euro 40,00", then
# "(vitigni...)" and "Producer-Locality (XX)". Half bottles open the list;
# beers, glasses and the "Proposte del Mese" (duplicates) are skipped.
# ==========================================================================
def _fino_producer(line: str) -> str:
    s = re.sub(r"\(\w{2}\)\s*$", "", line).strip()
    m = re.search(r"\s*[-–]\s*", s)
    if m:
        return s[:m.start()]
    m = re.search(r"\.(?=[A-Z])", s)
    return s[:m.start()] if m else s


def b07_dafino_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    sec, skip, pending = "?", False, None
    lines = pdf_to_text(raw).splitlines()

    def flush(prod_line):
        nonlocal pending
        if pending:
            name, price, ln = pending
            producer = None
            m = re.search(r"\s[–-]\s+([^()–]+)$", name)
            if m and not re.search(r"\d", m.group(1)):
                name, producer = name[:m.start()], m.group(1)
            elif prod_line:
                producer = _fino_producer(prod_line)
            name = re.sub(r"\bs\.a\.?", " ", name)
            name = re.sub(r"\s[–-]\s*(?=\(|$)", " ", name)
            rows.append(_row(vid, sec, name, producer, price, ln))
        pending = None

    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        lead = len(ln) - len(ln.lstrip())
        m = re.search(r"Euro\s*(\d[\d.,]*)\s*$", s)
        if m:
            flush(None)
            if not skip:
                pending = (s[:m.start()].strip(), _num(m.group(1)), s)
            continue
        if (lead >= 4 and len(s) < 40) or re.fullmatch(r"Bianchi|Brut Ros[eè]", s):
            flush(None)
            if re.search(r"mezz|birr|calice|proposte", s, re.I):
                skip = True
                continue
            if lead >= 10 or s.startswith("Bianchi"):
                skip = False if not re.search(r"mezz", s, re.I) else skip
            t = _type_of(s)
            if s.startswith("Bianchi") and lines.index(ln) < 30:
                skip = True
            if t:
                sec = "Champagne" if "Francesi" in s else t
            continue
        if s.startswith("(") or not pending:
            continue
        if re.search(r"\(\w{2}\)\s*$|[-–.]", s) and not _type_of(s) or re.search(r"\(\w{2}\)\s*$", s):
            flush(s)
    flush(None)
    return rows


# ==========================================================================
# 945 Vite - San Patrignano (Coriano): PDF columns "wine  vintage|S.A.
# producer  price"; type headings Vini Spumanti / Champagne / Vini Bianchi /
# Rosati / ROSSI (country and region lines in between are ignored).
# ==========================================================================
VINT_CELL = re.compile(rf"^(?:{YEAR}(?:\s*/\s*{YEAR})?\.?|S\.?\s?A\.?|N\.?V\.?)$", re.I)


def b07_vite_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    sec = "?"
    for ln in pdf_to_text(raw).splitlines():
        s = ln.strip()
        if not s:
            continue
        cells, prices = _split_prices(_cells(ln))
        if not prices:
            m = re.fullmatch(r"(?:San Patrignano\s+|Vini\s+)?(Spumanti|Champagne|Bianchi|Ros[eè]|Rosati|ROSSI|Rossi|"
                             r"Dolci|Passiti|Vini Dolci)", s)
            if m:
                sec = {"Spumanti": "Bollicine", "Rosè": "Rosati", "Rose": "Rosati", "ROSSI": "Rossi"}.get(
                    m.group(1), m.group(1))
            continue
        if len(cells) < 2:
            continue
        producer = cells[-1]
        rest = cells[:-1]
        vintage = None
        if len(rest) >= 2 and VINT_CELL.match(rest[-1]):
            vintage = find_vintage(rest[-1])
            rest = rest[:-1]
        wine = " ".join(rest)
        m = re.search(r"\s(S\.A\.)$", wine)
        if m:
            wine = wine[:m.start()]
        if vintage is None:
            vintage = find_vintage(wine)
        rows.append(_row(vid, sec, _unquote(wine), producer, prices[-1], ln, vintage=vintage))
    return rows


# ==========================================================================
# 946 Gente di Mare (Cattolica): PDF, "Producer, Wine [YYYY][, Place] € 72"
# with a grape/ageing line under it; centred headings give type, Magnum and
# Alcol Free (skipped).
# ==========================================================================
def b07_gentedimare_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    typ, parent, fmt, skip = "?", "?", 750, False
    for ln in pdf_to_text(raw).splitlines():
        s = ln.strip()
        if not s:
            continue
        m = re.search(r"€\s*(\d[\d.,]*)\s*$", s)
        if not m:
            if len(ln) - len(ln.lstrip()) >= 15:
                skip = bool(re.search(r"alcol free|calic|mezz", s, re.I))
                if s == "Magnum":
                    fmt = 1500
                    if parent == "Rosati":                 # white magnums follow the rosés
                        typ = "Bianchi"
                    continue
                fmt = 750
                if s == "Champagne":
                    parent = "Champagne"
                elif re.search(r"Cremant|Bollicine", s):
                    parent = "Bollicine"
                elif re.search(r"Bianchi", s):
                    parent = "Bianchi"
                elif re.search(r"Rossi", s):
                    parent = "Rossi"
                elif s == "I Rosé":
                    parent = "Rosati"
                typ = parent
                if parent not in ("Champagne", "Bollicine") and re.search(r"Ros[ée]\s*$", s):
                    typ = "Rosati"
            continue
        if skip:
            continue
        body = s[:m.start()].strip()
        parts = [p.strip() for p in body.split(",") if p.strip()]
        if len(parts) < 2:
            continue
        producer, wparts = parts[0], parts[1:]
        if typ == "Champagne" and len(wparts) >= 2:
            wparts = wparts[:-1]                       # village
        wine = re.sub(r"\s+,", ",", ", ".join(wparts))
        rows.append(_row(vid, typ, wine, producer, _num(m.group(1)), s, fmt=fmt))
    return rows


# ==========================================================================
# 953 San Pietrino (Santarcangelo): PDF columns "Producer  Wine  YYYY  22,00€",
# then denomination / grapes / village lines. Big formats dropped (Paolo).
# ==========================================================================
def b07_sanpietrino_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    sec, skip, pend = "?", False, None
    for ln in pdf_to_text(raw).splitlines() + [""]:
        s = ln.strip()
        m = re.match(rf"^(\S.*?)\s{{2,}}(\S.*?)\s{{2,}}({YEAR}|S\.?A\.?|NV)?\s*(\d[\d.,]*)\s*€$", s)
        if pend and not m and s and ln.startswith(" ") and not pend[3]:
            pend[3] = s                                 # denomination line
            continue
        if pend and (m or not ln.startswith(" ") or not s):
            prod, wine, vint, den, price, raw_ln = pend
            if den and not re.search(r"\d+\s*%", den) and den.lower() not in wine.lower():
                wine = f"{wine} - {den}"
            rows.append(_row(vid, sec, wine, prod, price, raw_ln, vintage=find_vintage(vint or "")))
            pend = None
        if m:
            if skip or re.search(r"magnum|1[,.]5\s*l", m.group(2), re.I):
                continue
            pend = [m.group(1), m.group(2), m.group(3), None, _num(m.group(4)), s]
            continue
        if re.fullmatch(r"(Rossi|Bianchi|Bollicine|Rosati|Spumanti|Champagne|Dolci|Passiti)[a-zA-Z ]*", s):
            skip = "formati" in s
            sec = _type_of(s) or sec
            if re.search(r"frizzant", s):
                sec = "Bollicine"
    return rows


# ==========================================================================
# 950 La Sangiovesa (Santarcangelo): PDF, per page: VILLAGE / Producer /
# "WINE NAME   [glass /] bottle" / DENOMINATION ... YYYY / GRAPES; the page
# footer "11 / ROSSI ROMAGNA" gives the type. Aperitifs, beer, the house
# page (repeated later) and half bottles are skipped.
# ==========================================================================
def b07_sangiovesa_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    producer = None
    for page in pdf_to_text(raw).split("\f"):
        foot = re.search(r"^\s*\d+\s*/\s*([A-Z][A-Z ’'\-]+?)\s*$", page, re.M)
        if not foot:
            continue
        ft = foot.group(1)
        if re.search(r"APERITIV|BIRR|TENUTA SAIANO|CALIC", ft):
            continue
        sec = "Bollicine" if "SPUMANTI" in ft else (_type_of(ft) or "?")
        cur = None

        def flush():
            nonlocal cur, producer
            if cur:
                wine, price, den, ln = cur
                vint = None
                if den and YEAR_RX.search(den[-1]):
                    vint = find_vintage(den[-1])
                    wine = f"{wine} - {_no_year(' '.join(den))}"
                if not HALF_RX.search(wine):
                    rows.append(_row(vid, sec, wine.title(), producer, price, ln, vintage=vint))
            cur = None

        for ln in page.splitlines():
            s = ln.strip()
            if not s or s is foot.group(0).strip() or re.fullmatch(r"\d+\s*/\s*[A-Z][A-Z ’'\-]+", s):
                continue
            m = re.match(r"^(.+?)\s{2,}(?:(\d+(?:[.,]\d+)?)\s*/\s*)?(\d+(?:[.,]\d+)?)$", s.replace("\t", "  "))
            if m and m.group(1).upper() == m.group(1):
                flush()
                cur = (clean_space(m.group(1)), _num(m.group(3)), [], s)
                continue
            if s.upper() != s:                          # mixed case: producer
                flush()
                producer = s
                continue
            if cur is not None and (not cur[2] or not YEAR_RX.search(cur[2][-1])) and "%" not in s:
                cur[2].append(s)
                if len(cur[2]) > 3:
                    cur[2].clear()
            elif cur is not None and cur[2] and not YEAR_RX.search(cur[2][-1]):
                cur[2].clear()
        flush()
    return rows


# ==========================================================================
# 952 Osteria da Oreste (Santarcangelo): PDF, "YYYY - Producer Wine, grapes
# price" (price sometimes on the next line). Producer and wine are not
# separated: known producers (producers.json) first, else ProducerSplitter.
# ==========================================================================
def b07_oreste_pdf(vid: str, raw: bytes) -> list[WineRow]:
    from .producers import guess
    from .roma import ProducerSplitter
    items, sec, pend = [], "Bollicine", None
    for ln in pdf_to_text(raw).splitlines():
        s = ln.strip()
        if not s or re.fullmatch(r"(?:bottiglia|costo|pag\. ?\d+)", s):
            continue
        h = re.match(r"^(Bollicine|Champagne|Bianchi|Rosati|Rossi|Orange|Macerati|Dolci)\b", s)
        if h:
            sec, pend = h.group(1), None
            continue
        if re.fullmatch(r"\d{2,4}", s):
            if pend:
                items.append((sec, pend, _num(s)))
                pend = None
            continue
        m = re.match(r"^(.*\S)\s{2,}(\d{2,4})$", s)
        body, price = (m.group(1), _num(m.group(2))) if m else (s, None)
        if not re.match(rf"^{YEAR}\s*[-–]|^[A-Z].*,", body):
            continue                                    # region / country line
        if price is None:
            pend = body
            continue
        items.append((sec, body, price))
        pend = None
    names = []
    for sec, body, price in items:
        vint = re.match(rf"^({YEAR})\s*[-–]?\s*", body)
        txt = body[vint.end():] if vint else body
        name, _, grapes = txt.partition(",")
        names.append((sec, name.strip(), grapes.strip(), find_vintage(vint.group(1)) if vint else None, price, body))
    sp = ProducerSplitter([n for _, n, *_ in names])
    rows = []
    for sec, name, grapes, vint, price, body in names:
        prod = guess(name)
        flags = []
        if prod and _norm_start(name, prod):
            wine = name[len(prod):].strip()
        else:
            wine, prod, guessed = sp.split(name)
            if guessed:
                flags.append("producer_guess")
        r = _row(vid, sec, wine or name, prod, price, body, vintage=vint, grapes=grapes or None)
        r.flags += flags
        rows.append(r)
    return rows


def _norm_start(name: str, prod: str) -> bool:
    return name.lower().startswith(prod.lower()) and len(name) > len(prod) + 2


# ==========================================================================
# Producer printed at the end of the line ("Sangiovese Riserva Az. La Casetta",
# "Barolo Buon Padre Viberti"): marker words first (Az., Cantina, Fattoria,
# Tenuta...), then producers learnt from the marked lines, then the text after
# the last closing quote. Returns (wine, producer or None).
# ==========================================================================
TAIL_MARK = re.compile(r"\b(?:Az\.?\s*Agr\.?|Az[.,]|Azienda(?: Agricola)?|Cantin[ae]|Fattoria|Tenuta|Tenute|Podere|"
                       r"Maison|Domaine|Ch[aâ]teau|Castello|Cascina|Poderi|Marchesi|Weingut|Kellerei)\s*\S", re.I)
TAIL_JUNK = re.compile(r"\s*\b(?:BIO|Bio|\(Bio\)|biologico)\s*$")


class TailProducers:
    def __init__(self, names: list[str]):
        self.known: set[str] = set()
        for n in names:
            m = TAIL_MARK.search(n)
            if m and m.start() > 0:
                tail = TAIL_JUNK.sub("", n[m.start():])
                self.known.add(tail.lower())
                core = re.sub(r"^(?:Az\.?\s*Agr\.?|Az[.,]|Azienda(?: Agricola)?|Cantin[ae])\s*", "", tail, flags=re.I)
                if len(core) >= 4:
                    self.known.add(core.lower())

    def split(self, name: str) -> tuple[str, str | None]:
        n = TAIL_JUNK.sub("", name).strip()
        m = TAIL_MARK.search(n)
        if m and m.start() > 0 and not re.search(r"[\"“”]", n[m.start():]):
            return n[:m.start()].strip(), re.sub(r"^Az[.,]\s*", "", n[m.start():]).strip()
        low = n.lower()
        for k in sorted(self.known, key=len, reverse=True):
            if low.endswith(" " + k) and len(low) > len(k) + 3:
                return n[:-len(k)].strip(), n[-len(k):].strip()
        q = max(n.rfind('"'), n.rfind("”"))
        if 0 < q < len(n) - 3:
            tail = n[q + 1:].strip()
            if tail and tail[0].isupper() and not re.search(r"\d", tail):
                return n[:q + 1].strip(), tail
        return n, None


# ==========================================================================
# 977 Il Ristorantino da Dino (Anzola): PDF "Name Producer   € 12.00"; type
# headings; glasses, half bottles ("mezzine"), drinks skipped; magnums kept
# as 1500 ml; rows without a producer dropped (Paolo).
# ==========================================================================
def b07_dadino_pdf(vid: str, raw: bytes) -> list[WineRow]:
    items, sec, fmt, skip = [], "?", 750, True
    for ln in pdf_to_text(raw).splitlines():
        s = ln.strip()
        if not s:
            continue
        m = re.match(r"^(.*\S)\s+€\s*(\d[\d.,]*)$", s)
        if not m:
            if re.search(r"MEZZINE|calice|Bevande", s, re.I):
                skip = True
            elif re.search(r"MAGNUM", s):
                skip, fmt, sec = False, 1500, "?"
            elif re.search(r"STRANIERI", s):
                skip, fmt, sec = False, 750, "?"
            elif re.fullmatch(r"(?:LE NOSTRE )?(?:BOLLICINE|CHAMPAGNE|Bianchi|ROSATI|ROSSI|Rossi|VINI DA DESSERT)", s):
                if not (skip and fmt == 750 and s in ("Bianchi", "Rossi") and not items):
                    skip, fmt = False, 750
                    sec = {"VINI DA DESSERT": "Dolci"}.get(s, _type_of(s) or s.title())
            continue
        if skip:
            continue
        items.append((sec, m.group(1), _num(m.group(2)), fmt))
    tp = TailProducers([i[1] for i in items])
    rows = []
    for sec, name, price, fmt in items:
        name = re.sub(r"\s*(?:Magnum\s*)?da\s*(?:Lt\.?\s*)?1,5\s*(?:lt\.?)?", " ", name, flags=re.I)
        wine, prod = tp.split(name)
        if not prod:
            continue
        sec2 = sec if sec != "?" else (_type_of(wine) or "?")
        rows.append(_row(vid, sec2, _unquote(wine), prod, price, name, fmt=fmt))
    return rows


# ==========================================================================
# 956 Al Mastin Vecchio (Verucchio): PDF, two lines per wine: "NAME", then
# "grapes/denomination [YYYY]   Producer   price" (zero-width spaces between
# columns). Headings give the type; 375 cl, magnums and jeroboams dropped.
# ==========================================================================
def b07_mastin_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    sec, skip, prev = "?", False, None
    text = pdf_to_text(raw).replace("\u200b", "  ")
    for ln in text.splitlines():
        s = ln.strip()
        if not s:
            continue
        cells, prices = _split_prices(_cells(ln))
        if not prices:
            if len(ln) - len(ln.lstrip()) >= 12 and s.upper() == s:
                if re.search(r"FORMATO|MAGNUM|JEROBOAM|CALIC", s):
                    skip = True
                elif re.search(r"VINI|SPUMANTI|CHAMPAGNE", s):
                    skip = False
                    sec = "Bollicine" if "SPUMANTI ITAL" in s else ("Champagne" if "CHAMPAGNE" in s else
                                                                  (_type_of(s) or "?"))
                prev = None
                continue
            prev = s
            continue
        if skip or not cells:
            prev = None
            continue
        if len(cells) >= 2:
            detail, producer = " ".join(cells[:-1]), cells[-1]
        else:
            detail, producer = cells[0], None
        name = prev or ""
        prev = None
        if not name:
            continue
        vint = find_vintage(detail) or find_vintage(name)
        if re.search(r"sboccatura|sbocc\.", detail, re.I):
            vint = find_vintage(name)
        wine = f"{_no_year(name)} - {_no_year(re.sub(r'(?i)[–-]?\s*sboccatura\s*' + YEAR, ' ', detail))}"
        rows.append(_row(vid, sec if sec != "?" else (_type_of(wine) or "?"), wine, producer, prices[-1], name + " | " + s, vintage=vint))
    return rows


# ==========================================================================
# 957 La Rocca (Verucchio): wine list inside the full menu PDF; columns
# "Wine  Grape/denomination  Producer  € 25,00" after "Carta dei Vini";
# house wines and the beer/drinks part dropped.
# ==========================================================================
def b07_roccaverucchio_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    text = pdf_to_text(raw)
    i = text.find("Carta dei Vini")
    if i < 0:
        return rows
    sec, skip = "?", False
    for ln in text[i:].splitlines():
        s = ln.strip()
        if not s:
            continue
        m = re.match(r"^(.*\S)\s+€\s*(\d[\d.,]*)$", s)
        if not m:
            if re.search(r"birr|beer|bevande|drinks|amari|caff", s, re.I):
                break
            if re.search(r"della casa", s, re.I):
                skip = True
            elif re.search(r"Bianchi|Rossi|Ros[ée]|Bollicine|Champagne|Dolci|Passiti", s, re.I) and \
                    len(ln) - len(ln.lstrip()) >= 8:
                skip = False
                sec = _type_of(s) or sec
            continue
        if skip:
            continue
        cells = _cells(m.group(1))
        if len(cells) < 3:
            continue
        wine, grapes, producer = cells[0], " ".join(cells[1:-1]), cells[-1]
        name = _unquote(wine)
        if grapes and not re.search(r"\d+\s*%|-\s*$", grapes) and grapes.lower() not in name.lower():
            name = f"{name} - {grapes}"
        rows.append(_row(vid, sec, name, producer, _num(m.group(2)), s, grapes=grapes.strip(" -") or None))
    return rows


# ==========================================================================
# 972 Locanda alla Mano (Forlimpopoli): PDF, "PRODUCER – Village (XX)" then
# "WINE NAME – description ........ € 38,00"; "...VINI BIANCHI ..." headings;
# glasses, half bottles and vermouth skipped.
# ==========================================================================
def b07_locanda_mano_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    sec, producer, cand, skip = "Bollicine", None, None, False
    for ln in pdf_to_text(raw).splitlines():
        s = ln.strip()
        if not s:
            continue
        h = re.match(r"^\.{2,}\s*(.*?)[.…\s]*$", s)
        if h or re.match(r"^VINI\s+Dolci", s):
            t = h.group(1) if h else s
            skip = bool(re.search(r"mezz|calic|vermouth|dolci", t, re.I))
            sec = _type_of(t) or sec
            if re.search(r"FRIZZANTI|BOLLICINE", t):
                sec = "Bollicine"
            cand = None
            continue
        m = re.match(r"^(.*?)[\s.…]*€\s*(\d[\d.,]*)\s*$", s)
        if not m:
            if len(ln) - len(ln.lstrip()) >= 30 and s.upper() == s:
                continue                                 # region heading
            cand = s
            continue
        body, price = m.group(1).strip(), _num(m.group(2))
        if skip or re.search(r"^A CALICE|\bml\s*(?:375|500)|0[,.]375", body, re.I):
            cand = None
            continue
        if body[:1].islower() and cand:
            body = cand + " " + body
        elif cand:
            producer = re.split(r"\s+[–-]\s+|\s*–\s*", cand)[0]
        cand = None
        name = re.split(r"\s*–\s*|\s+-", body)[0].strip(" .")
        vint = find_vintage(body)
        yy = re.search(r"\s[‘’']\s?(\d{2})\b", name)
        if yy:
            vint, name = 2000 + int(yy.group(1)), name[:yy.start()].strip()
        if not name or HALF_RX.search(body):
            continue
        rows.append(_row(vid, sec, name.title() if name.isupper() else name, producer.title() if producer and
                         producer.isupper() else producer, price, s, vintage=vint))
    return rows


# ==========================================================================
# WooCommerce Store API blobs (fetcher woo_store): 929 San Lorenzo,
# 947 Zona Cesarini, 969 Burioli, 980 Fatafadiga. Wine categories only,
# 750 ml only where Paolo asks to drop magnums / big formats, producer from
# the shop's brand / Produttore attribute or the "Wine – Producer" title.
# ==========================================================================
WOO_TYPE = [
    (re.compile(r"champagne", re.I), "Champagne"),
    (re.compile(r"spumant|bollicin|bolla|frizzant|metodo classico|prosecco|franciacorta|trento doc|cr[eé]mant|"
                r"ancestrale|charmat|alta langa", re.I), "Bollicine"),
    (re.compile(r"rosat|ros[eèé]\b", re.I), "Rosati"),
    (re.compile(r"orange|anfora", re.I), "Orange"),
    (re.compile(r"passit|dolc|liquoros|marsala|porto|sherry", re.I), "Dolci"),
    (re.compile(r"bianc", re.I), "Bianchi"),
    (re.compile(r"ross", re.I), "Rossi"),
]
WOO_JUNK = re.compile(r"\(?\s*astucciat[oa]\s*\)?|\bastuccio\b|\bcassetta\s+legno\b|\bcl\.?\s*\d+\b|\b\d+\s*cl\b|"
                      r"\b0[,.]75\s*l(?:t)?\.?|\bmagnum\b|\bbio\b(?=\s*$)", re.I)
FORTIFIED = re.compile(r"marsala|porto\b|port\b|sherry|madeira|vermouth|liquoros|chinato|ratafi|mistella", re.I)
WOO_CFG = {
    "n929_enoteca_san_lorenzo": dict(cats=r"^(?:Vino(?: Rosso| Bianco| Spumante| Rosato| Frizzante| Passito| Dolce|"
                                          r" Ancestrale| in Anfora| Rosso Francia| Bianco Francia| Rosè Francia)?|"
                                          r"Champagne(?: Rosé)?|Spumante Rosé|Prosecco|Franciacorta|Trento Doc|"
                                          r"Metodo Classico|Crémant|Orange Wines|Alta Langa)$",
                                     drop=r"Gift Box|Mixology|Gin|Rum|Whisky|Liquore|Amari|Grappa|Spirits|Mignon|"
                                          r"Sciroppi|Cocktail|Alcohol Free|Vino Liquoroso|Vino Aromatizzato|Bag in Box|"
                                          r"Vermouth|Sherry|Marsala|Porto|Calici|Accessori|Birra|Cognac",
                                     only750=True),
    "n947_zona_cesarini": dict(cats=r"^(?:Vini Rossi|Vini Bianchi|Bollicine|Vini Dolci|Vini Rosati|Rossi|Bianchi|"
                                    r"Rosè|Bolla)$", drop=r"Al Calice|Magnum|BAR|FOOD|Distillati|Amari|Birre|Cocktail",
                               only750=True, split=True),
    "n969_enoteca_burioli": dict(cats=None, drop=r"Gastronomia|Distillati|Accessori|Confezioni|Box da|Eventi|Olii|"
                                                  r"Birre|Il Regalo|badge|No ADV",
                                 only750=True, in_stock=True),
    "n980_fatafadiga": dict(cats=None, drop=r"^$", only750=False, dash=True),
}


def b07_woo(vid: str, raw: bytes) -> list[WineRow]:
    import json
    cfg = WOO_CFG.get(vid, dict(cats=None, drop=r"^$", only750=False))
    prods = json.loads(raw)["products"]
    drop = re.compile(cfg["drop"], re.I)
    cats_rx = re.compile(cfg["cats"]) if cfg.get("cats") else None
    pre = []
    for p in prods:
        cats = p.get("categories") or []
        name = clean_space(p["name"])
        if any(drop.search(c) for c in cats):
            continue
        if cats_rx and not any(cats_rx.search(c) for c in cats):
            continue
        if cfg.get("in_stock") and not p.get("in_stock"):
            continue
        attrs = p.get("attributes") or {}
        typ = " ".join(attrs.get("Tipologia", [])) + " " + " ".join(cats)
        if re.search(r"gastronomi|olio|aceto|panettone|grappa|distillat|liquore", typ, re.I) or FORTIFIED.search(name):
            continue
        fmt_s = " ".join(attrs.get("Formato", []))
        fmt = _fmt(name + " " + fmt_s.replace("0.75 LT", "75 cl").replace("1.5 LT", "1,5 l"))
        if cfg["only750"] and (fmt != 750 or re.search(r"magnum|jeroboam|1[,.]5\s*l|150\s*cl|cl\.?\s*150|"
                                                         r"37[,.]5|0[,.]375|cl\.?\s*50\b|\b50\s*cl", name + fmt_s, re.I)):
            continue
        if re.search(r"\b(?:70|50|100|20)\s*cl\b|\b(?:700|500|200)\s*ml\b", fmt_s + " " + name, re.I) and \
                not re.search(r"vino|wine|champagne|spumant", typ, re.I):
            continue
        price = int(p["price"]) / (10 ** int(p.get("minor") or 2)) if p.get("price") else None
        producer = (attrs.get("Produttore") or [None])[0] or ((p.get("brands") or [None])[0])
        wine = name
        if cfg.get("dash"):
            m = re.search(r"\s[–—-]\s+([^–—]+)$", name)
            if m:
                wine, producer = name[:m.start()], re.sub(r"\s*\(.*?\)\s*$", "", m.group(1))
        if producer:
            w = re.sub(re.escape(producer), " ", wine, flags=re.I)
            if len(clean_space(w)) >= 3:
                wine = w
        vint = find_vintage((attrs.get("Annata") or [""])[0]) or find_vintage(name)
        wine = _no_year(WOO_JUNK.sub(" ", wine))
        wine = _tidy(re.sub(r"\s+[–—-]\s*$|^\s*[–—-]\s+", "", wine))
        wine = re.sub(r"\s+(?:Marchesi|Tenuta|Cantina|Cantine|Az\.?\s*Agr\.?)$", "", wine)
        sec = "?"
        for rx, nm in WOO_TYPE:
            if rx.search(typ):
                sec = nm
                break
        if sec == "?" or (sec in ("Rossi", "Bianchi") and re.search(r"spumant|brut|frizzant|metodo classico", name, re.I)):
            sec = _type_of(name) or sec
        pre.append([sec, wine, producer, vint, fmt, price, f"{name} | {', '.join(cats)} | {p.get('price')}"])
    if cfg.get("split"):
        from .producers import guess
        from .roma import ProducerSplitter
        sp = ProducerSplitter([x[1] for x in pre])
        for x in pre:
            if x[2]:
                continue
            g = guess(x[1])
            if g and x[1].lower().startswith(g.lower()) and len(x[1]) > len(g) + 2:
                x[1], x[2] = x[1][len(g):].strip(), g
            else:
                w, prod, guessed = sp.split(x[1])
                x[1], x[2] = w, prod
                if guessed:
                    x.append("producer_guess")
    rows = []
    for x in pre:
        sec, wine, producer, vint, fmt, price, raw_s = x[:7]
        r = _row(vid, sec, wine, producer, price, raw_s, vintage=vint, fmt=fmt)
        r.flags += x[7:]
        rows.append(r)
    return rows


# ==========================================================================
# 985 Palazzo de' Rossi (Sasso Marconi): PDF, "Wine YYYY" / "Producer € 28".
# ==========================================================================
def b07_palazzorossi_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    sec, prev = "?", None
    for ln in pdf_to_text(raw).splitlines():
        s = ln.strip()
        if not s:
            continue
        m = re.match(r"^(.*?)\s*€\s*(\d[\d.,]*)$", s)
        if m and prev:
            rows.append(_row(vid, sec, prev, m.group(1), _num(m.group(2)), prev + " | " + s))
            prev = None
            continue
        if s.upper() == s and _type_of(s):
            sec = "Bollicine" if re.search(r"SPUMANT|BOLLICIN", s) else _type_of(s)
            prev = None
            continue
        prev = s if not m else None
    return rows


# ==========================================================================
# 986 Osteria di Sperticano (Marzabotto): PDF, centred PRODUCER and
# "Village-Province" lines, wine text (one or two lines) and a centred
# "39 euro" (or "39 euro/85 euro MAGNUM") price line. Magnum-only rows dropped.
# ==========================================================================
def b07_sperticano_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    sec, producer, last_upper, buf = "?", None, None, []
    for ln in pdf_to_text(raw).splitlines():
        s = ln.strip()
        if not s:
            continue
        lead = len(ln) - len(ln.lstrip())
        m = re.match(r"^(\d+(?:[.,]\d+)?)\s*euro\b(.*)$", s, re.I)
        if m:
            txt = clean_space(" ".join(buf))
            buf = []
            if not txt or (re.search(r"magnum", m.group(2), re.I) and "/" not in m.group(2)) or HALF_RX.search(txt):
                continue
            txt = re.sub(r"\*$", "", txt)
            head, par, tail = txt.partition("(")
            name = head.strip() if len(head.strip()) >= 4 else txt
            grapes = re.search(r"\(([^()]*)\)", txt) if par else None
            rows.append(_row(vid, sec, name, producer, _num(m.group(1)), txt,
                             grapes=grapes.group(1) if grapes else None))
            continue
        if lead >= 8:
            buf = []
            if re.fullmatch(r"BOLLICINE|BIANCHI|ROSSI|ROSATI|VINI DOLCI|DOLCI|PASSITI|CHAMPAGNE|MACERATI|ORANGE", s):
                sec = _type_of(s) or s.title()
                last_upper = None
            elif s.upper() == s:
                last_upper = s
            elif re.search(r"[-–]", s) and last_upper and len(s) < 60:
                producer = last_upper.title() if len(last_upper) > 4 else last_upper
                last_upper = None
            continue
        buf.append(s)
    return rows


# ==========================================================================
# 973 Paolo Teverini (Bagno di Romagna): PDF, "Wine YYYY   € 54" then
# "Producer - Village - PR". Glasses (AL CALICE, 100 ml) and big formats
# skipped; "Le grandi riserve" and historic bottles kept.
# ==========================================================================
def b07_teverini_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    sec, skip, pend = "?", False, None
    for ln in pdf_to_text(raw).splitlines():
        s = ln.strip()
        if not s:
            continue
        m = re.match(r"^(.*?\S)\s*€\s*(\d[\d.,]*)$", s)
        if m:
            pend = None if skip or re.search(r"\(\s*\d+\s*ml\s*\)|magnum|1[,.]5\s*l", m.group(1), re.I) \
                else (m.group(1), _num(m.group(2)), s)
            continue
        if re.fullmatch(r"[A-Z][A-Z’' ]{4,}", s):
            if re.search(r"CALICE|GRANDI FORMATI", s):
                skip = True
            elif re.search(r"SPUMANTI|CHAMPAGNE|VINI|BOTTIGLIE|RISERVE", s):
                skip = False
                if re.search(r"SPUMANTI|CHAMPAGNE|VINI", s):
                    sec = "Bollicine" if "SPUMANTI" in s else (_type_of(s.replace("DA DESSERT", "DOLCI")) or sec)
                elif "BOTTIGLIE" in s:
                    sec = "?"
            pend = None
            continue
        if pend:
            name, price, raw_ln = pend
            parts = [x.strip() for x in re.split(r"\s+-\s+", s)]
            producer = " - ".join(parts[:-2]) if len(parts) >= 3 else parts[0]
            sec2 = sec if sec != "?" else ("Dolci" if re.search(r"barsac|sauternes|porto|passit|vin santo|tokaj|"
                                                                 r"recioto|madeira", name, re.I) else _type_of(name) or "?")
            rows.append(_row(vid, sec2, name, producer, price, raw_ln + " | " + s))
            pend = None
    return rows


# ==========================================================================
# 931 Da Lele (Riccione): Elementor page, one <p> per wine: <strong>name</strong>
# <br>"Az. Producer – da uve ..." ... <strong>€ 26,00</strong>; sections from the
# menu anchors (half bottles skipped).
# ==========================================================================
LELE_SEC = {"bianchidelterritorio": "Bianchi", "rossidelterritorio": "Rossi", "passitidelterritorio": "Dolci",
            "bianchi": "Bianchi", "bianchifrancia": "Bianchi", "bianchigermania": "Bianchi", "vinirosati": "Rosati",
            "vinidolci": "Dolci", "vinirossi": "Rossi", "mezzebottiglie": None}


def b07_dalele_html(vid: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows: list[WineRow] = []
    sec: str | None = "?"
    for el in soup.select(".elementor-menu-anchor, .elementor-heading-title, .elementor-widget-text-editor p"):
        if "elementor-menu-anchor" in (el.get("class") or []):
            sec = LELE_SEC.get(el.get("id"), sec)
            continue
        if el.name != "p":
            t = el.get_text(" ", strip=True)
            if t in ("BOLLICINE", "CHAMPAGNE"):
                sec = "Bollicine" if t == "BOLLICINE" else "Champagne"
            elif t == "ALSAZIA":
                sec = "Bianchi"
            continue
        if sec is None:
            continue
        parts = [clean_space(x) for x in el.get_text("\n").split("\n") if clean_space(x)]
        price = next((_num(m.group(1)) for x in reversed(parts) for m in [re.search(r"€\s*(\d[\d.,]*)", x)] if m), None)
        if price is None or len(parts) < 2:
            continue
        az = next((i for i, x in enumerate(parts) if re.match(r"(?i)az\.|da uve", x)), None)
        if az is None or az == 0:
            continue
        name = " ".join(parts[:az])
        if HALF_RX.search(name):
            continue
        m = re.match(r"(?i)az\.\s*(.*?)\s*(?:[–-]\s*da\b.*)?$", parts[az])
        producer = m.group(1).strip(" -–") if m else None
        grapes = re.search(r"(?i)da (?:uve\s+)?(.*)", parts[az])
        typ = sec
        if re.search(r"champagne", name, re.I):
            typ = "Champagne"
        elif re.search(r"spumant|brut|franciacorta|trento doc|metodo classico|prosecco|cr[eé]mant|frizzant|pas dos",
                       name, re.I):
            typ = "Bollicine"
        rows.append(_row(vid, typ, _unquote(name), producer, price, " | ".join(parts),
                         grapes=grapes.group(1) if grapes else None))
    return rows


# ==========================================================================
# 937 Vela Blu (Riccione): custom HTML (.vbw-section > .vbw-subsection >
# .vbw-wine with <em>producer</em> name, grapes, glass and bottle price).
# House wines and half bottles skipped.
# ==========================================================================
def b07_velablu_html(vid: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows: list[WineRow] = []
    for sec_el in soup.select(".vbw-section"):
        head = sec_el.select_one(".vbw-section-head")
        ht = head.get_text(" ", strip=True) if head else ""
        if re.search(r"della Casa|Piccole|Mezze", ht):
            continue
        sec = "Bollicine" if "Bollicine" in ht else ("Rosati" if "Rosati" in ht else
                                                     "Bianchi" if re.search(r"Bianchi|Borgogna", ht) else "?")
        for sub in sec_el.select(".vbw-subsection"):
            t = sub.select_one(".vbw-subsection-title")
            title = t.get_text(" ", strip=True) if t else ""
            for w in sub.select(".vbw-wine"):
                nm = w.select_one(".vbw-wine-name")
                if not nm:
                    continue
                em = nm.find("em")
                producer = em.get_text(" ", strip=True) if em else None
                if em:
                    em.extract()
                name = clean_space(nm.get_text(" "))
                if re.search(r"Franciacorta|Trento|Prosecco|Chablis|Rebola", title) and title.split()[0] not in name:
                    name = f"{title.split(' e ')[0]} {name}"
                pb = w.select_one(".vbw-wine-price-bottle")
                pg = w.select_one(".vbw-wine-price-calice")
                gr = w.select_one(".vbw-wine-grapes")
                typ = "Champagne" if sec == "Bollicine" and re.search(r"Champagne", title) and \
                    not re.search(r"Cr[eé]mant", name) else sec
                rows.append(_row(vid, typ, name, producer, _num(pb.get_text()) if pb else None,
                                 w.get_text(" | ", strip=True), glass=_num(pg.get_text()) if pg else None,
                                 grapes=gr.get_text(" ", strip=True) if gr else None))
    return rows


def _lines(raw: bytes) -> list[str]:
    soup = _soup(raw)
    for t in soup(["script", "style", "noscript", "header", "footer", "nav"]):
        t.decompose()
    return [clean_space(x) for x in soup.get_text("\n").splitlines() if clean_space(x)]


# ==========================================================================
# 951 Lazaroun (Santarcangelo): HTML lines 'Name Denom "Producer" 14% vol. –
# € 20,00'; headings give the type; glasses, beer and half bottles skipped.
# ==========================================================================
def b07_lazaroun_html(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    sec, skip = "Rossi", False
    for s in _lines(raw):
        m = re.match(r"^(.*?)\s*[–-]\s*€\s*(\d[\d.,]*)$", s)
        if not m:
            if len(s) > 60:
                continue
            if re.search(r"Chi riposa", s):
                break
            if re.search(r"mescita|calice|Birre|Mezze", s, re.I):
                skip = True
                continue
            t = None
            if re.search(r"Champagne|Spumanti|Prosecc|Cartize|Franciacorta|Frizzanti", s):
                t = "Champagne" if s.startswith("Gli Champagne") else "Bollicine"
            elif re.search(r"dessert|dolci", s, re.I):
                t = "Dolci"
            elif re.search(r"Ros[eè]\b", s):
                t = "Rosati"
            elif re.search(r"Bianchi", s):
                t = "Bianchi"
            elif re.search(r"Rossi", s):
                t = "Rossi"
            if t:
                sec, skip = t, False
            elif re.match(r"^(?:L[’']|Il |La |Le |Lo |I )", s) and skip:
                skip = False                             # first region heading after the half bottles: reds
            continue
        if skip:
            continue
        body = m.group(1)
        if HALF_RX.search(body):
            continue
        q = re.findall(r"“([^”“]+)”?", body)
        producer = q[-1].strip() if q else None
        wine = body
        if producer:
            wine = body[:body.rfind("“" + q[-1])]
        wine = re.sub(r"\d+(?:[.,]\d+)?\s*%\s*vol\.?.*$", "", wine)
        vint = find_vintage(body)
        wine = re.sub(rf"\b{YEAR}\s*[-/]\s*{YEAR}\b", " ", wine)
        rows.append(_row(vid, sec, _unquote(wine), producer, _num(m.group(2)), s, vintage=vint))
    return rows


# ==========================================================================
# 958 La Rocca (San Leo): HTML lines "Wine [’07]" / "25,00 €" / "Producer";
# headings Le bollicine / Champagne / Rosati / Bianchi / Rossi / Dolci.
# ==========================================================================
def b07_roccasanleo_html(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    lines = _lines(raw)
    sec = "?"
    i = 0
    while i < len(lines):
        s = lines[i]
        h = re.fullmatch(r"(?:Le |I |Vini )?(bollicine|Champagne|Rosati|Bianchi|Rossi|Dolci|Passiti|"
                         r"Vini dolci|Dessert)", s, re.I)
        if h:
            sec = _type_of(h.group(1)) or ("Bollicine" if "bollicine" in s.lower() else "?")
            if "champagne" in s.lower():
                sec = "Champagne"
            i += 1
            continue
        if i + 2 < len(lines) and re.fullmatch(r"\d[\d.,]*\s*€", lines[i + 1]) and sec != "?":
            name, price, producer = s, _num(lines[i + 1].replace("€", "")), lines[i + 2]
            vint = None
            yy = re.search(r"[’‘']\s?(\d{2})\b", name)
            if yy:
                y = int(yy.group(1))
                vint = (1900 if y > 30 else 2000) + y
                name = name[:yy.start()] + name[yy.end():]
            if not HALF_RX.search(name):
                rows.append(_row(vid, sec, name, producer, price, " | ".join(lines[i:i + 3]),
                                 vintage=vint or find_vintage(name)))
            i += 3
            continue
        i += 1
    return rows


def _blob_pages(raw: bytes) -> list[dict]:
    import json
    try:
        return json.loads(raw)["pages"]
    except (ValueError, KeyError, TypeError):
        return [{"url": "", "html": raw.decode("utf-8", errors="replace")}]


# ==========================================================================
# 967 Osteria Erbaluce (Cesenatico): five pages (rossi, bianchi, bolle,
# rosati, dolci; fetcher pages_crawl), each a wpDataTables table REGIONE |
# TIPOLOGIA | DOC | ANNATA | CANTINA | UVAGGIO | PREZZO. Price 0 = not
# priced; big formats (magnum, jeroboam...) dropped (Paolo).
# ==========================================================================
ERB_SEC = {"rossi": "Rossi", "bianchi": "Bianchi", "bolle": "Bollicine", "rosati": "Rosati", "dolci": "Dolci"}


def b07_erbaluce_html(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    for page in _blob_pages(raw):
        m = re.search(r"vini-(\w+)", page.get("url") or "")
        soup = _soup(page["html"])
        if not m:
            t = soup.title.get_text() if soup.title else ""
            m = re.search(r"(rossi|bianchi|bolle|rosati|dolci)", t, re.I)
        sec = ERB_SEC.get((m.group(1) if m else "").lower(), "?")
        for tr in soup.select("table tbody tr"):
            td = [clean_space(x.get_text(" ")) for x in tr.find_all("td")]
            if len(td) < 7 or not td[1]:
                continue
            region, name, denom, year, prod, grapes, price = td[:7]
            if re.search(r"magnum|jeroboam|mathusalem|balthazar|1[,.]5\s*l|3\s*l\b|doppio|imperial", name, re.I):
                continue
            if HALF_RX.search(name):
                continue
            wine = _unquote(name)
            if denom and denom.upper() in ("DOC", "DOCG", "IGT", "IGP", "AOC", "DOP", "VDT") and \
                    not re.search(rf"\b{denom}\b", wine, re.I):
                wine = f"{wine} {denom}"
            sec2 = "Champagne" if sec == "Bollicine" and (re.search(r"champagne", name, re.I) or
                                                      re.fullmatch(r"(?i)francia|france|champagne", region)) \
                else sec
            rows.append(_row(vid, sec2, wine, prod, _num(price), " | ".join(td), vintage=find_vintage(year),
                             grapes=grapes or None, region=region.title() or None))
    return rows


# ==========================================================================
# 978 La Corte dei Molini (Castel Maggiore): HTML lines grouped by producer
# heading, "Wine [(Producer)] €. 12,00"; half bottles (0,375) and beer
# skipped. Type comes from the wine name (pipeline winecat) where the list
# mixes reds and whites under one producer.
# ==========================================================================
MOLINI_REGION = re.compile(r"^(?:Colli Bolognesi|Emilia Romagna|Friuli Venezia Giulia|Veneto|Trentino Alto Adige|"
                           r"Piemonte|Liguria|Toscana|Centro e Sud Italia|Alta Emilia.*|Spumanti e Champagne|"
                           r"Per accompagnare.*|I nostri Vini.*|La Corte dei Molini|icona.*|Vini .*|"
                           r"Mezze bottiglie.*)$", re.I)


def b07_cortemolini_html(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    producer, skip, dolci = None, False, False
    for s in _lines(raw):
        m = re.match(r"^(.*?)\s*€\.?\s*(\d[\d.,]*)$", s)
        if not m:
            if re.search(r"Mezze bottiglie|0,375|Birre", s, re.I):
                skip = True
            elif s == "La Corte dei Molini" or re.match(r"Vini dal Territorio|I Vini del|L'anima|Brindisi", s):
                skip = False
            if s.startswith("Per accompagnare"):
                dolci = True
            if len(s) < 90 and not MOLINI_REGION.match(s):
                producer = re.sub(r"\s+-\s+\w+$", "", s)
            continue
        if skip:
            continue
        body = m.group(1)
        if HALF_RX.search(body):
            continue
        pm = re.search(r"\(([^()]*)\)\s*$", body)
        prod = producer
        if pm and not re.search(r"\b(?:e|uve|barbara|cabernet|merlot|sangiovese)\b", pm.group(1), re.I):
            prod, body = pm.group(1).strip(), body[:pm.start()]
        rows.append(_row(vid, "Dolci" if dolci else "?", _unquote(body), prod, _num(m.group(2)), s))
    return rows


# ==========================================================================
# 979 Minelli (Pieve di Cento): HTML triplets 'NAME DENOM az.PRODUCER (region)'
# / 'rosso fermo' / '18.50 €'. The 0,375 section and magnums are dropped.
# ==========================================================================
def _minelli_split(s: str) -> tuple[str, str | None]:
    s = re.sub(r"\s*\([^()]*\)\s*$", "", s).strip()
    m = re.search(r"\b(?:az|AZ|Az)[.,]\s*(?:agr[.,]?\s*)?(.+)$", s)
    if m:
        return s[:m.start()].strip(), m.group(1).strip()
    m = re.search(r"\b(?:docg|doc|igt|igp|dop|aoc|vsq|v\.s\.q)\b\.?[,\s]*(.+)$", s, re.I)
    if m and len(m.group(1)) > 2:
        return s[:m.start(1)].strip(" ,"), m.group(1).strip()
    return s, None


def b07_minelli_html(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    lines = _lines(raw)
    skip = False
    for i, s in enumerate(lines):
        if s == "Vini da 0.375 l" and i > 40:
            skip = True
        elif s == "Vini Internazionali" and i > 40:
            skip = False
        m = re.fullmatch(r"(\d[\d.,]*)\s*€", s)
        if not m or i < 2 or skip:
            continue
        kind, head = lines[i - 1], lines[i - 2]
        if not re.search(r"ross|bianc|rosat|frizz|fermo|dolce|passit|orange|spumant|champagne|vino", kind, re.I):
            kind, head = "", lines[i - 1]
        if re.search(r"magnum|1[,.]5\s*l|0[,.]375|0\.375", head, re.I):
            continue
        wine, producer = _minelli_split(head)
        k = kind.lower()
        sec = ("Dolci" if re.search(r"dolce|passit", k) else "Orange" if "orange" in k else
               "Bollicine" if re.search(r"frizz|spumant|metodo|champagne", k) else
               "Rosati" if "rosat" in k else "Bianchi" if "bianc" in k else "Rossi" if "ross" in k else "?")
        price = _num(m.group(1).replace(".", ",") if re.fullmatch(r"\d+\.\d{2}", m.group(1)) else m.group(1))
        up = sum(c.isupper() for c in wine) > 0.6 * max(1, sum(c.isalpha() for c in wine))
        producer = re.sub(r"^(?:az|AZ|Az)\s+", "", producer) if producer else None
        rows.append(_row(vid, sec, _unquote(wine).title() if up else _unquote(wine),
                         producer.title() if producer else None, price, f"{head} | {kind} | {s}"))
    return rows


# ==========================================================================
# 981 Trattoria dal Piccolo (San Giovanni in Persiceto): HTML triplets
# '"NAME"  Producer' / '€ 25,00' / 'Denomination YYYY'; type headings.
# ==========================================================================
def b07_dalpiccolo_html(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    lines = _lines(raw)
    sec = "?"
    for i, s in enumerate(lines):
        if re.fullmatch(r"(?:Vini\s+)?(?:bianchi|rossi|rosati|bollicine|spumanti|champagne|dolci|passiti|"
                        r"Lambrusco|Metodo classico)", s, re.I):
            sec = "Bollicine" if re.search(r"lambrusco|metodo|bollicine|spumanti", s, re.I) else _type_of(s) or sec
            continue
        m = re.fullmatch(r"€\s*(\d[\d.,]*)|(\d[\d.,]*)\s*€", s)
        if not m or i == 0:
            continue
        head = lines[i - 1]
        if HALF_RX.search(head + " " + (lines[i + 1] if i + 1 < len(lines) else "")):
            continue
        den = lines[i + 1] if i + 1 < len(lines) and not lines[i + 1].startswith(("“", '"', "€")) else ""
        q = re.match(r"^[“\"](.+?)\s*[”\"“]\s*(.*)$", head)
        if q:
            name, producer = q.group(1).strip(), q.group(2).strip()
        else:
            name, producer = head, None
        producer = re.sub(r"^(?:Soc\.?\s*Ag\.?|Az\.?\s*Ag\.?r?\.?)\s*", "", producer or "") or None
        vint = find_vintage(den)
        wine = name.title() if name.isupper() else name
        if den and not re.match(r"^(?:Vini|€)", den):
            wine = _no_year(den) if wine.lower() in den.lower() else f"{wine} - {_no_year(den)}"
            if re.search(r"passito|dolce", den, re.I):
                sec = "Dolci"
        rows.append(_row(vid, sec, wine, producer, _num(m.group(1) or m.group(2)), f"{head} | {s} | {den}",
                         vintage=vint))
    return rows


# ==========================================================================
# Lists without prices (Paolo noted it): name + producer pairs.
# 984 La Grotta dal 1918 (Mongardino): .vini-section > .wine-item.
# 983 Dai Mugnai (Monteveglio): Elementor <p>name<br>producer</p> under h2.
# 939 La Moule (Riccione): <h5>name</h5><p>producer</p> under h3 headings;
#     half bottles (0,375) and spirits at the end skipped.
# ==========================================================================
def b07_grotta_html(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    for sec_el in _soup(raw).select(".vini-section"):
        t = sec_el.select_one(".vini-section__title")
        title = t.get_text(" ", strip=True) if t else ""
        if re.search(r"casa|birr|bibit", title, re.I):
            continue
        sec = "Bollicine" if "Bollicine" in title else (_type_of(title) or "?")
        for it in sec_el.select(".wine-item"):
            n, pr = it.select_one(".wine-item__name"), it.select_one(".wine-item__producer")
            if not n:
                continue
            name = n.get_text(" ", strip=True)
            producer = pr.get_text(" ", strip=True) if pr else None
            typ = "Champagne" if sec == "Bollicine" and re.search(r"Veuve|Champagne|Blanc de Blancs", name + " " +
                                                                    (producer or "")) else sec
            rows.append(_row(vid, typ, name, producer, None, f"{name} | {producer}"))
    return rows


def b07_mugnai_html(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    sec = "?"
    for el in _soup(raw).select("h2, .elementor-widget-text-editor p"):
        if el.name == "h2":
            sec = _type_of(el.get_text(" ", strip=True)) or sec
            continue
        if sec == "?" or not el.find("br"):
            continue
        parts = [clean_space(x) for x in el.get_text("\n").split("\n") if clean_space(x)]
        if len(parts) < 2:
            continue
        name, producer = " ".join(parts[:-1]), parts[-1]
        if re.fullmatch(r"(?i)docg?|igt", producer):
            continue
        typ = "Bollicine" if re.search(r"spumant|frizzant|rifermentat|ancestrale|metodo classico|vivace", name, re.I) \
            else sec
        rows.append(_row(vid, typ, _unquote(name), re.sub(r"\s+bio(?:logico)?$", "", producer, flags=re.I), None,
                         " | ".join(parts)))
    return rows


def b07_moule_html(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    sec, skip = "?", False
    soup = _soup(raw)
    for el in soup.select("h3, h5, h4"):
        t = el.get_text(" ", strip=True)
        if el.name == "h3":
            if re.search(r"0,375|per finire", t, re.I):
                skip = True
            elif re.search(r"Vini|Spumanti|Bollicine", t):
                skip = False
                if re.search(r"Spumanti|Bollicine|Frizzanti", t):
                    sec = "Bollicine"
                elif re.search(r"Ros[eè]", t):
                    sec = "Rosati"
                elif re.search(r"Rossi", t):
                    sec = "Rossi"
                elif re.search(r"Bianchi", t):
                    sec = "Bianchi"
            continue
        if skip or el.name != "h5":
            continue
        p = el.find_next_sibling("p")
        producer = p.get_text(" ", strip=True) if p else None
        if SKIP_RX.search(t):
            continue
        rows.append(_row(vid, sec, _unquote(t), producer, None, f"{t} | {producer}"))
    return rows


# ==========================================================================
# 976 Enoteca Tramvia (Casalecchio): HTML blocks "Name [YYYY]" / grapes /
# ageing / "Producer - Village (PR) € 40"; region and type headings between
# blocks; in Champagne a producer heading precedes the wine name. 0,375
# skipped, magnums kept as 1500 ml; glasses, beer and spirits skipped.
# ==========================================================================
TRAM_HEAD = re.compile(r"^(?:Emilia Romagna|Marche|Sicilia|Lombardia|Trentino Alto Adige|Veneto|Piemonte|Franciacorta|"
                       r"Champagne|Toscana|Abruzzo|Lazio|Sardegna|Puglia|Calabria|Friuli Venezia Giulia|Slovenia|"
                       r"Francia|Austria|Nuova Zelanda|Germania|Spagna|Campania|Umbria|Liguria|Basilicata|Molise|"
                       r"Valle d'Aosta|Alto Adige|Trentino|Oltrepò Pavese|Borgogna|Bordeaux|Loira|Rodano|Alsazia|"
                       r"Bollicine|Bianchi|Rosati|Rossi|Vini .*|Dolci|Passiti|Orange|Macerati|Lista dei vini)$", re.I)
TRAM_NOTE = re.compile(r"lieviti|sboccatura|magnum|jeroboam|\d+\s*%|^vino (?:bio|non|natur)|^0,375|litri|"
                       r"limited edition|affinament|permanenza|selezionate uve|^\d", re.I)


def b07_tramvia_html(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    sec, skip, block, last_name = "Bollicine", False, [], None
    for s in _lines(raw):
        m = re.match(r"^(.*?)\s*€\s*(\d[\d.,]*)$", s)
        if not m:
            h = TRAM_HEAD.match(s)
            if h:
                t = s.lower()
                if re.search(r"calic|birr|distill|grapp|amari|liquor", t):
                    skip = True
                elif t in ("bollicine", "champagne", "bianchi", "rosati", "rossi", "dolci", "passiti", "orange",
                           "macerati") or t.startswith("vini "):
                    skip = False
                    sec = {"bollicine": "Bollicine", "champagne": "Champagne"}.get(t) or _type_of(s) or sec
                    if "dolc" in t or "passit" in t:
                        sec = "Dolci"
                block = []
                continue
            if re.search(r"calic|birr|distillat|grapp|amari", s, re.I) and len(s) < 30:
                skip = True
            block.append(s)
            continue
        cur, block = block, []
        if skip or not cur:
            continue
        prod_part, price = m.group(1), _num(m.group(2))
        cur = [re.sub(r"^\.{3,}\s*", "", x) for x in cur]
        names = [x for x in cur if not TRAM_NOTE.search(x)]
        if not names:
            if last_name and re.fullmatch(rf"{YEAR}", cur[0].strip()):
                names = [f"{last_name} {cur[0].strip()}"]
            else:
                continue
        name = names[0]
        joined = " ".join(cur)
        if HALF_RX.search(joined) or re.search(r"0,375", joined):
            continue
        fmt = 3000 if re.search(r"jeroboam|3\s*litri", joined, re.I) else 1500 if re.search(r"magnum|1[.,]5\s*l",
                                                                                           joined, re.I) else 750
        if re.search(r"\s[-–]\s", prod_part):
            producer = re.split(r"\s+[-–]\s+", prod_part)[0].strip()
        elif re.fullmatch(r"(?i)a[yÿ]|epernay|reims|avize|gueux|tours sur marne|vertus|bouzy|ambonnay|cramant|"
                          r"le mesnil.*|mareuil.*|hautvillers|verzenay|chouilly|oger|dizy|cumi[eè]res|damery", prod_part.strip()):
            from .producers import guess
            producer = guess(name)
            if len(names) > 1 and len(names[0].split()) <= 3 and (not producer or
                                                                 names[0].lower() == producer.lower()):
                producer, name = names[0], names[1]
        else:
            producer = prod_part.strip() or None
            if len(names) > 1 and producer and names[0].lower() == producer.lower()[:len(names[0])].lower():
                name = names[1]
        if not _no_year(name) and len(names) > 1:
            name = " ".join(names[:2])
        last_name = _no_year(name)
        rows.append(_row(vid, sec, name, producer, price, " | ".join(cur + [s]), fmt=fmt))
    return rows


# ==========================================================================
# 949 Il Faro (Cattolica): PDF bullets "• Wine, Denom[ - Producer (Region)]
# ..... € 25" with the producer on the next line when missing; aperitifs,
# glasses, beer, spirits and small formats skipped.
# ==========================================================================
def b07_faro_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    sec, skip, pend, small = "?", True, None, False

    def flush(prod_line=None):
        nonlocal pend
        if pend:
            body, price, ln = pend
            body = re.sub(r"\s*\([^()]*\)\s*$", "", body).strip(" ,")
            producer = None
            m = re.search(r"\s[-–]\s+([^-–]+)$", body)
            if m:
                body, producer = body[:m.start()], m.group(1)
            elif prod_line:
                producer = re.sub(r"\s*\([^()]*\)\s*$", "", prod_line).strip(" ,")
            if not HALF_RX.search(ln + " " + (prod_line or "")) and not re.search(r"\b(?:0,?50|50)\s*cl", ln, re.I):
                typ = "Rosati" if sec == "Rossi" and re.search(r"rosat|ros[ée]\b", body, re.I) else sec
                rows.append(_row(vid, typ, body, producer, price, ln + " | " + (prod_line or "")))
        pend = None

    for ln in pdf_to_text(raw).splitlines():
        s = ln.strip()
        if not s:
            continue
        m = re.match(r"^[•·]\s*(.*?)\.{2,}\s*€\s*(\d[\d.,]*)\s*$|^[•·]\s*(.*?)\s+€\s*(\d[\d.,]*)\s*$", s)
        if m:
            flush()
            if not skip:
                pend = ((m.group(1) or m.group(3)).strip(), _num(m.group(2) or m.group(4)), s)
            continue
        if re.fullmatch(r"[A-Z][A-Z ,:’'&]+", s):
            flush()
            small = bool(re.search(r"PICCOLI", s))
            skip = small or bool(re.search(r"APERITIV|CALICE|BIRR|DISTILL|AMARI|LIQUOR|CAFF|BEVANDE|MEZZ", s))
            sec = "Bollicine" if "BOLLE" in s else ("Rossi" if "ROSSI" in s else _type_of(s) or sec)
            continue
        if pend:
            flush(s)
    flush()
    return rows


def _pdf_raws(raw: bytes) -> list[bytes]:
    import base64
    import json
    if raw[:4] == b"%PDF":
        return [raw]
    try:
        return [base64.b64decode(p["b64"]) for p in json.loads(raw)["pdfs"]]
    except (ValueError, KeyError, TypeError):
        return []


# ==========================================================================
# 934 La Bottega del Pesce (Riccione): two PDFs (fetcher pdf_list). Wine
# list in English: "Name | Producer" (or "Name – Producer"), "YYYY · grapes",
# ..., "[glass EUR 7.00 |] bottle EUR 32.00 [| magnum EUR ...]"; the
# Champagne list is a table "N  Producer — Cuvée  Category  g/L  72 €  page"
# printed twice (Italian and English), deduplicated.
# ==========================================================================
def b07_bottega_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    seen = set()
    for pdf in _pdf_raws(raw):
        text = pdf_to_text(pdf)
        if "SELEZIONE DEGLI CHAMPAGNE" in text or re.search(r"PRODUTTORE E CUV", text):
            for ln in text.splitlines():
                m = re.match(r"^\s*\d{1,3}\s+(.+?)\s+—\s+(.+?)\s{2,}(\S.*?)\s{2,}\S+\s+(\d[\d.,]*)\s*€", ln)
                if not m:
                    continue
                key = (m.group(1), m.group(2))
                if key in seen:
                    continue
                seen.add(key)
                cuv = m.group(2) if m.group(3).lower() in m.group(2).lower() else f"{m.group(2)} {m.group(3)}"
                rows.append(_row(vid, "Champagne", cuv.strip(), m.group(1),
                                 _num(m.group(4)), ln, vintage=find_vintage(m.group(2))))
            continue
        sec, title, year_line = "?", None, None
        for ln in text.splitlines():
            s = ln.strip()
            if not s:
                continue
            h = re.fullmatch(r"(White|Red|Rosé|Rose|Italian sparkling|Sparkling|Sweet|Dessert|Orange) wines", s)
            if h:
                sec = {"White": "Bianchi", "Red": "Rossi", "Rosé": "Rosati", "Rose": "Rosati", "Sweet": "Dolci",
                       "Dessert": "Dolci", "Orange": "Orange"}.get(h.group(1), "Bollicine")
                continue
            if s == "Wines from beyond Italy":
                sec = "?"
                continue
            if s == "Wines to finish the meal":
                sec = "Dolci"
                continue
            if re.search(r"(?<!half )\bbottle EUR\s*\d", s):
                pm = re.search(r"(?<!half )\bbottle EUR\s*(\d[\d.,]*)", s)
                gm = re.search(r"\bglass EUR\s*(\d[\d.,]*)", s)
                if title:
                    parts = re.split(r"\s+[|–—]\s+", title, maxsplit=1)
                    name, producer = parts[0], (parts[1] if len(parts) > 1 else None)
                    vint = find_vintage(year_line.split("·")[0]) if year_line else None
                    typ = sec
                    if sec == "?":
                        g = (year_line or "").lower()
                        typ = _type_of(name) or ("Rossi" if re.search(r"pinot noir|syrah|grenache|tempranillo|"
                                                                      r"cabernet|merlot|xinomavro|agiorgitiko", g)
                                                 else "Bianchi" if re.search(r"chardonnay|sauvignon|riesling|chenin|"
                                                                             r"albari|assyrtiko|godello|verdejo", g)
                                                 else "?")
                    rows.append(_row(vid, typ, _unquote(name), producer, float(pm.group(1)), title + " | " + s,
                                     glass=float(gm.group(1)) if gm else None, vintage=vint))
                title, year_line = None, None
                continue
            if len(ln) - len(ln.lstrip()) >= 10 and re.search(r"\s[|–—]\s", s) and not re.search(r"EUR|·", s):
                title, year_line = s, None
                continue
            if title and year_line is None and "·" in s:
                year_line = s
    return rows


# ==========================================================================
# 944 Follia Beach (Misano Adriatico): HTML pairs "Name — Producer[, Denom]"
# / "€26[ · 0,375 l €13; Magnum €80]"; only the 750 ml price is kept
# (Paolo: no glasses, cocktails or double formats). Stops at the spirits.
# ==========================================================================
FOLLIA_DENOM = re.compile(r"^(?:[\w’' ]+\s)?(?:DOCG?|IGT|IGP|DOP)\b|^(?:Biancame|Rimini|Rosso|Bianco|Metodo|Brut|Dosaggio|"
                          r"Montepulciano|Prosecco|Grand Cru|Cuvée|Blanc|Vernaccia|Famoso|Albana|Ravenna|Sauvignon|Chardonnay|"
                          r"Friulano|Carricante|Grillo|Etna|Fiano|Greco|Pinot|Riesling|Gewurz)", re.I)


def b07_follia_html(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    lines = _lines(raw)
    sec, started, prev = "Bianchi", False, None
    heads = {"Bollicine del territorio": "Bollicine", "Prosecco": "Bollicine", "Trentodoc": "Bollicine",
             "Franciacorta": "Bollicine", "Altre bollicine": "Bollicine", "Rossi": "Rossi", "Champagne": "Champagne",
             "Romagna": "Bianchi", "Francia": "?", "Lago di Garda": "Bianchi", "Marche e Friuli": "Bianchi",
             "Alto Adige": "Bianchi", "Friuli-Venezia Giulia": "Bianchi", "Piemonte": "Bianchi",
             "Costa adriatica": "Bianchi", "Trentino": "Bianchi", "Veneto": "Bianchi", "Campania": "Bianchi",
             "Sicilia": "Bianchi"}
    for i, s in enumerate(lines):
        if s.startswith("I territori della carta"):
            started = True
        if not started:
            continue
        if s.startswith("Gin e Vodka") or s.startswith("Gli altri cocktail"):
            break
        if s in heads:
            sec = heads[s]
            prev = None
            continue
        m = re.match(r"^€\s*(\d[\d.,]*)", s)
        if m and prev:
            name, producer = prev, None
            parts = re.split(r"\s+[—–]\s+", prev, maxsplit=1)
            if len(parts) == 2:
                name, rest = parts
                first = rest.split(",")[0].strip()
                if not FOLLIA_DENOM.search(first):
                    producer = first
                    rest = rest[len(first):].strip(" ,")
                if not producer or rest:
                    name = f"{name} {rest if producer else parts[1]}".strip()
            if not producer:
                from .producers import guess
                producer = guess(name)
            typ = sec
            if sec in ("?", "Bianchi") and re.search(r"ros[ée]|rosa\b|cerasuolo|angel", name, re.I):
                typ = "Rosati"
            elif sec == "?":
                typ = "Bianchi"
            rows.append(_row(vid, typ, name, producer, _num(m.group(1)), prev + " | " + s,
                             vintage=find_vintage(prev)))
            prev = None
            continue
        prev = s if len(s) < 120 else None
    return rows


# ==========================================================================
# 936 Hotel Dory (Riccione): two-column PDF pages. Each column is split off
# the layout text, then blocks "Producer, Village (PR)" / "Name - Denom" /
# "Vitigno: ...  [glass]  bottle"; glass prices dropped (Paolo).
# ==========================================================================
DORY_PROD = re.compile(r"\([A-Z]{2}\)+\s*$|^Maison\b|,\s*(?:Reims|Epernay|Ay|Chablis.*|Solicchiata)$")


def _dory_columns(page: str) -> list[list[str]]:
    left, right = [], []
    for ln in page.expandtabs(8).splitlines():
        cut = None
        for m in re.finditer(r"\s{3,}(?=\S)", ln):
            if m.end() >= 55 and not re.match(r"\d", ln[m.end():]):
                cut = m.end()
                break
        if cut is not None and ln[:cut].strip():
            left.append(ln[:cut].rstrip())
            right.append(ln[cut:])
        elif cut is not None:
            right.append(ln[cut:])
        else:
            left.append(ln)
    return [left, right]


def b07_dory_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    sec = "Bollicine"
    for page in pdf_to_text(raw).split("\f"):
        low = page.lower()
        if "spumanti" in low:
            sec = "Bollicine"
        elif re.search(r"\bbianchi\b", low):
            sec = "Bianchi"
        if re.search(r"\bross[ie]\b", low):
            sec = "Rossi"
        if re.search(r"vini dolci", low):
            sec = "Dolci"
        for col in _dory_columns(page):
            producer, block = None, []
            for ln in col:
                s = clean_space(ln)
                if not s:
                    continue
                if re.fullmatch(r"vini bianchi|bianchi", s, re.I):
                    sec = "Bianchi"
                    continue
                if re.fullmatch(r"ross[ie]|i vini ross[ie]", s, re.I):
                    sec = "Rossi"
                    continue
                if re.fullmatch(r"(?:I Vini )?Dolci|I Vini Dolci", s, re.I):
                    sec = "Dolci"
                    continue
                if re.fullmatch(r"[A-ZÀ-Ü ’']{4,}", s):
                    continue
                if DORY_PROD.search(s):
                    producer, block = re.sub(r",[^,]*(?:,\s*Solicchiata)?$", "", s).strip(), []
                    if re.search(r"Reims|Epernay|Ay$", s):
                        sec = "Champagne"
                    continue
                m = re.search(r"(?:\s(\d{1,2}(?:,\d)?))?\s+(\d{2,4})$", s)
                if m and producer and (block or not s[:m.start()].lower().startswith("vitign")):
                    body = s[:m.start()].strip()
                    lines = block + ([body] if body else [])
                    names = [x for x in lines if not re.match(r"(?i)vitign|\d+%|vino frizzante|dolce,", x)]
                    if names:
                        name = re.sub(r"\s+-\s+Vitign.*$", "", names[0])
                        name = re.sub(r"^(\d{4}) - ", r"\1 ", name) if not re.match(r"^(?:19|20)\d\d - IGT", name) \
                            else name[:4]
                        typ = "Rosati" if re.search(r"rosato", name, re.I) else sec
                        rows.append(_row(vid, typ, name, producer, float(m.group(2)), " | ".join([producer] + lines)
                                         + " " + m.group(0).strip()))
                    block = []
                    continue
                block.append(s)
    for r in rows:
        if re.fullmatch(YEAR, r.wine):  # "1954" is a wine name there, not a vintage
            r.vintage = None
    return rows


REGION_IMPORTERS = {
    "b07_siesta_pdf": b07_siesta_pdf,
    "b07_dafino_pdf": b07_dafino_pdf,
    "b07_vite_pdf": b07_vite_pdf,
    "b07_dory_pdf": b07_dory_pdf,
    "b07_follia_html": b07_follia_html,
    "b07_bottega_pdf": b07_bottega_pdf,
    "b07_faro_pdf": b07_faro_pdf,
    "b07_tramvia_html": b07_tramvia_html,
    "b07_grotta_html": b07_grotta_html,
    "b07_mugnai_html": b07_mugnai_html,
    "b07_moule_html": b07_moule_html,
    "b07_minelli_html": b07_minelli_html,
    "b07_dalpiccolo_html": b07_dalpiccolo_html,
    "b07_cortemolini_html": b07_cortemolini_html,
    "b07_erbaluce_html": b07_erbaluce_html,
    "b07_lazaroun_html": b07_lazaroun_html,
    "b07_roccasanleo_html": b07_roccasanleo_html,
    "b07_velablu_html": b07_velablu_html,
    "b07_dalele_html": b07_dalele_html,
    "b07_teverini_pdf": b07_teverini_pdf,
    "b07_palazzorossi_pdf": b07_palazzorossi_pdf,
    "b07_sperticano_pdf": b07_sperticano_pdf,
    "b07_woo": b07_woo,
    "b07_roccaverucchio_pdf": b07_roccaverucchio_pdf,
    "b07_locanda_mano_pdf": b07_locanda_mano_pdf,
    "b07_mastin_pdf": b07_mastin_pdf,
    "b07_dadino_pdf": b07_dadino_pdf,
    "b07_oreste_pdf": b07_oreste_pdf,
    "b07_sangiovesa_pdf": b07_sangiovesa_pdf,
    "b07_sanpietrino_pdf": b07_sanpietrino_pdf,
    "b07_gentedimare_pdf": b07_gentedimare_pdf,
}
REGION_FETCHERS: dict = {}
