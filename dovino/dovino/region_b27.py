"""Importers for Paolo's list of New York venues, batch 27 (census 1742-1785, group newyork-2).

Sources are in sources_b27.json (ids ``n<census>_<slug>``); prices are USD bottle prices as printed.

Most lists are text PDFs (pdftotext -layout) or HTML pages with one wine per line or per two lines. ``_scan``
is the shared reader: it walks the lines, follows the headers (colour sections such as «WHITE WINE» or
«Champagne» set the section; «by the glass», «half bottles», «magnums», spirits, sake, beer... switch the
skip state on until the next colour header; other short headers are kept as the current appellation /
region, ``sub``) and hands every line that ends with a price to a per-list parser returning
``(wine, producer, vintage, format_ml)``. Multi-column PDF pages are cut into columns first (``_cols``).
Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]`` and a ``b27_`` name.
"""
from __future__ import annotations

import json
import re
import subprocess
import tempfile

from .model import WineRow
from .shops import _pdf_text, _soup
from .textutil import clean_space, find_vintage
from .region_b04 import COUNTRIES, REGIONS, PRODUCER_RX, _cap, _n, _wp, _pw, _auto, _drop_geo, _parts, _dedupe

YEAR = r"(?:19[3-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<!\d){YEAR}(?!\d)")

SKIP_RX = re.compile(
    r"by the glass|\bglass(?:es)?\b|\bbtg\b|coravin|carafe|half[- ]?bottle|\bhalf\b|halves|\b375 ?ml|\b500 ?ml|\b187 ?ml|"
    r"magnum|large[- ]format|\b1\.5 ?l|\b3 ?l\b|jeroboam|dessert|sweet|sticki|fortified|\bports?\b|porto\b|sherr|madeira|"
    r"sauternes|non[- ]?alc|alcohol[- ]free|zero[- ]proof|\bn/a\b|beer|lager|\bales?\b|cider|cocktail|spirit|\bgin\b|whisk|"
    r"vodka|tequila|mezcal|\brum\b|brandy|cognac|armagnac|calvados|liqueur|cordial|digesti|aperiti|apertif|amari\b|amaro|"
    r"grappa|bourbon|scotch|\brye\b|soju|\bsak[eé]\b|\bsool\b|draught|draft|on tap|\bcans?\b|bottled beer|vermouth|"
    r"staff picks|sommelier'?s? (?:selection|picks)|seltzer|mocktail|soft drinks?|\bjuice\b|\bcoffee\b|\btea\b",
    re.I)
COLOURS = [
    ("Sparkling", re.compile(r"champagne|sparkling|bubbl|fizz|cr[eé]mant|p[eé]tillant|p[eé]t[- ]?nat|franciacorta|"
                             r"prosecco|spumante|cava\b|frizzant|blanc de blancs|blanc de noirs", re.I)),
    ("Orange", re.compile(r"\borange\b|skin[- ]contact|\bamber\b|macerat|arancion|ramato", re.I)),
    ("Rosé", re.compile(r"\bros[eé]s?\b|\brosato\b|\brosati\b|\brosado\b|\bpink\b", re.I)),
    ("White", re.compile(r"\bwhites?\b|\bblancs?\b|\bbianch?[io]\b|\bweiss", re.I)),
    ("Red", re.compile(r"\breds?\b|\brouges?\b|\bross[io]\b|\btint[oa]s?\b", re.I)),
]
PRICE_END = re.compile(r"(?:^|[\s.·…_|/$]+)\$?\s?(\d{1,3}(?:,\d{3})+|\d{2,5})(?:\.\d{2})?\s*\.?$")
NOT_WINE = re.compile(r"(?i)\bsake\b|\bsoju\b|junmai|ginjo|daiginjo|honjozo|makgeolli|\bcider\b|non[- ]?alc|alcohol[- ]free|"
                      r"\bport\b|porto\b|tawny|madeira|sherry|\bfino\b|oloroso|amontillado|manzanilla|vermouth|"
                      r"\bbeer\b|\bipa\b|lager|\bale\b|\bstout\b|\bgin\b|vodka|tequila|mezcal|whisk|bourbon|\brum\b|"
                      r"cognac|armagnac|grappa|amaro|liqueur|seltzer|kombucha|\bjuice\b|\bsoda\b|\btonic\b")
FMT_RX = [(re.compile(r"(?i)\bmagnum\b|\b1\.5 ?l(?:t|tr)?\b|\b1500 ?ml\b|\b150 ?cl\b"), 1500),
          (re.compile(r"(?i)\b375 ?ml\b|\bhalf[- ]bottle\b|\b37\.5 ?cl\b|\(half\)|\bsplit\b"), 375),
          (re.compile(r"(?i)\b500 ?ml\b|\b50 ?cl\b"), 500),
          (re.compile(r"(?i)\b187 ?ml\b"), 187),
          (re.compile(r"(?i)\b3 ?l(?:t|tr)?\b|\bjeroboam\b|\bdouble magnum\b|\b3000 ?ml\b"), 3000),
          (re.compile(r"(?i)\b(?:4\.5|5|6|9|12|15|18) ?l(?:t|tr)?\b|rehoboam|methuselah|imperial(?=\W*$)|salmanazar|"
                      r"balthazar|nebuchadnezzar"), 6000)]
FMT_STRIP = re.compile(r"(?i)\(?\s*(?:magnum|1\.5 ?l(?:t|tr)?|1500 ?ml|150 ?cl|375 ?ml|half[- ]bottle|37\.5 ?cl|500 ?ml|"
                       r"50 ?cl|750 ?ml|187 ?ml|3 ?l(?:t|tr)?|jeroboam|double magnum|(?:4\.5|5|6|9|12|15|18) ?l(?:t|tr)?)\s*\)?")
VINT_TOK = re.compile(rf"(?:(?<![\w'’‘])(?P<y>{YEAR})(?!\d)|(?<![\w])[‘'’]\s?(?P<s>\d{{2}})(?!\d)|(?<!\w)(?P<nv>(?i:n\.?v\.?)|MV)(?!\w))")


# ==========================================================================
# text helpers
# ==========================================================================


def _fmt(s: str) -> int:
    for rx, ml in FMT_RX:
        if rx.search(s):
            return ml
    return 750


def _tidy(s: str | None) -> str:
    s = re.sub(r"(?:\s*\.){2,}", " ", s or "")
    s = s.replace("\u00a0", " ").replace("’", "'").replace("‘", "'")
    s = re.sub(r"\s*\*+\s*$", "", s)
    s = re.sub(r"\(\s*\)", "", s)
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*/]+|[\s,;:–—\-|·•*/]+$", "", s))


def _vint(s: str) -> tuple[str, int | None]:
    """Remove the (last) vintage / NV from s: returns (rest, vintage)."""
    ms = list(VINT_TOK.finditer(s))
    if not ms:
        return s, None
    m = ms[-1]
    y = None
    if m.group("y"):
        y = int(m.group("y"))
    elif m.group("s"):
        v = int(m.group("s"))
        y = 2000 + v if v <= 30 else 1900 + v
    rest = s[:m.start()] + " " + s[m.end():]
    return _tidy(rest), y


def _price_end(s: str) -> tuple[str, float | None]:
    m = PRICE_END.search(s)
    if not m:
        return s, None
    return s[:m.start()].rstrip(), float(m.group(1).replace(",", ""))


DOLLAR_END = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d{2,5})(?:\.\d{2})?\s*$")


def _price_dollar(s: str) -> tuple[str, float | None]:
    """Only '$123' at the end counts as a price (lists whose detail lines end with a vintage)."""
    m = DOLLAR_END.search(s)
    if not m:
        return s, None
    return s[:m.start()].rstrip(), float(m.group(1).replace(",", ""))


def _colour(s: str) -> str | None:
    """The colour named first ('Rosé, Orange & Pet Nat' -> Rosé), but 'Rosé Champagne' is sparkling."""
    s = re.sub(r"(?i)c[oô]tes? des blancs", " ", s)              # a Champagne district, not a colour
    hits = sorted((m.start(), -m.end(), name) for name, rx in COLOURS for m in [rx.search(s)] if m)
    if not hits:
        return None
    st, en, name = hits[0]
    en = -en
    if name == "Rosé":
        sp = next((h for h in hits if h[2] == "Sparkling"), None)
        if sp and 0 <= sp[0] - en <= 3:
            return "Sparkling"
    return name


def _despace(s: str) -> str:
    """Letter-spaced headers 'CH AM PAGN E & S PAR KL I N G' -> 'CHAMPAGNE & SPARKLING'."""
    toks = s.split()
    if len(toks) >= 3 and sum(len(t) <= 2 for t in toks) >= len(toks) / 2 and s.upper() == s:
        return re.sub(r"\s+", "", s.replace("  ", "\x00")).replace("\x00", " ").replace("&", " & ")
    return s


def _pages_sizes(raw: bytes) -> list[tuple[float, float]]:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        out = subprocess.run(["pdfinfo", "-f", "1", "-l", "9999", f.name], capture_output=True).stdout.decode(errors="replace")
    return [(float(w), float(h)) for w, h in re.findall(r"Page\s+\d+\s+size:\s+([\d.]+)\s+x\s+([\d.]+)", out)]


def _cols(raw: bytes, n: int = 2, layout: bool | str = True, cuts: list[float] | None = None,
          pages: list[int] | None = None) -> list[str]:
    """Lines of each page cut in n vertical strips (left strip first). cuts = fractions of the width."""
    out: list[str] = []
    cuts = cuts or [i / n for i in range(1, n)]
    for p, (w, h) in enumerate(_pages_sizes(raw), 1):
        if pages and p not in pages:
            continue
        xs = [0.0] + [c * w for c in cuts] + [w]
        for a, b in zip(xs, xs[1:]):
            out += _pdf_text(raw, layout, p, p, (a, 0, b - a + 1, h)).splitlines()
    return out


def _lines(raw: bytes, layout: bool | str = True) -> list[str]:
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", _pdf_text(raw, layout)).replace("\x0c", "\n").splitlines()


def _html_lines(raw: bytes, sep: str = "\n") -> list[str]:
    s = _soup(raw)
    for t in s(["script", "style", "noscript", "svg"]):
        t.decompose()
    return [clean_space(x) for x in s.get_text(sep).splitlines() if clean_space(x)]


# ==========================================================================
# the shared reader
# ==========================================================================


def _row(vid, section, wine, producer, vintage, price, raw, fmt=750, grapes=None, region=None) -> WineRow:
    wine = _tidy(wine)
    producer = _tidy(producer) or None if producer else None
    flags = [] if producer else ["producer_missing"]
    if price is None:
        flags.append("price_missing")
    return WineRow(venue_id=vid, section=section or "", wine=wine, producer=producer, vintage=vintage,
                   format_ml=fmt, price_bottle=price, region=region, grapes=grapes, raw=clean_space(raw)[:400],
                   flags=flags)


def _header_kind(s: str, maxlen: int = 60) -> str | None:
    """'skip' / 'colour' / 'sub' / None for a line without price."""
    t = _despace(s.strip())
    if not t or len(t) > maxlen or re.search(r"\d{3,}", t) and not re.search(r"(?i)\b(?:375|500|187|1500) ?ml", t):
        return None
    if re.search(r"(?i)\bplease\b|subject to|\bavailab|\binclud|gratuity|\bvintages?\b.*change|\bper person\b|corkage", t):
        return None
    if SKIP_RX.search(t) and not re.search(r"(?i)by the bottle|(?<!half )bottles?$|wines? by the bottle", t):
        return "skip"
    if _colour(t):
        return "colour"
    return "sub"


def _scan(vid: str, lines: list[str], parse, *, start: str | None = None, stop: str | None = None,
          min_price: float = 30, skip_extra: str | None = None, noskip: str | None = None, sub_len: int = 45,
          keep_fmt: tuple = (750,), sec_default: str = "?", colour_sticky: bool = False, reset: str | None = None,
          price_fn=None, join: bool = False, colour_fn=None, rose_sparkling: bool = False,
          unskip: str | None = None, block: str | None = None, block_end: str | None = None) -> list[WineRow]:
    """See the module docstring. parse(body, sub, section) -> (wine, producer, vintage, fmt) | None."""
    rows: list[WineRow] = []
    section, sub, skip = sec_default, "", False
    skip_x = re.compile(skip_extra, re.I) if skip_extra else None
    noskip_x = re.compile(noskip, re.I) if noskip else None
    started = start is None
    pending = ""
    last_sp = prev_sparkling = in_block = False
    for line in lines:
        s = clean_space(line.replace("\t", " "))
        if not s:
            continue
        if not started:
            started = bool(re.search(start, s))
            if not started or (price_fn or _price_end)(s)[1] is not None:
                continue
        if stop and re.search(stop, s, re.I):
            break
        if reset and re.search(reset, _despace(s), re.I):
            section, sub, skip = sec_default, "", False
            continue
        if block and re.search(block, s):
            in_block = True
            continue
        if in_block:
            if block_end and re.search(block_end, s):
                in_block = False
            else:
                continue
        body, price = (price_fn or _price_end)(s)
        prev_sparkling, last_sp = last_sp, False
        if price is None:
            kind = _header_kind(s, sub_len)
            t = _despace(s)
            if kind and skip_x and skip_x.search(t):
                kind = "skip"
            if kind == "sub" and colour_fn and colour_fn(t):
                kind = "colour"
            if kind == "sub" and skip and unskip and re.search(unskip, t, re.I):
                skip = False
            if kind == "skip" and noskip_x and noskip_x.search(t):
                kind = _header_kind(noskip_x.sub(" ", t), sub_len) or "sub"
                kind = "colour" if _colour(t) else kind if kind != "skip" else "sub"
            if kind == "skip":
                skip, sub, pending = True, "", ""
                c = (colour_fn or _colour)(t)
                if c:
                    section = c
            elif kind == "colour":
                c = (colour_fn or _colour)(t) or section
                if c == "Rosé" and (prev_sparkling or rose_sparkling and section == "Sparkling" and len(t) < 20) \
                        and not re.search(r"(?i)still|wine", t):
                    c = "Sparkling"                           # 'CHAMPAGNE' / 'ROSÉ'
                section, skip, sub, pending = c, False, "", ""
                if colour_sticky:
                    sub = t
                last_sp = section == "Sparkling"
            elif kind == "sub" and not re.search(r"[,;]$", s) and len(t) <= sub_len and not YEAR_RX.search(t):
                chain = (sub.split(" > ") if sub else [])[-2:] + [t]
                sub, pending = " > ".join(chain), ""
            elif join:
                pending = (pending + " " + s).strip()
            continue
        if pending:
            body, pending = pending + " " + body, ""
        if skip or price < min_price:
            continue
        if skip_x and skip_x.search(body) or NOT_WINE.search(body):
            continue
        res = parse(body, sub, section)
        if not res:
            continue
        wine, prod, vint, fmt = res[:4]
        grapes = res[4] if len(res) > 4 else None
        if fmt not in keep_fmt:
            continue
        wine = _tidy(FMT_STRIP.sub(" ", wine or ""))
        prod = _tidy(FMT_STRIP.sub(" ", prod or "")) or None
        if not wine or len(wine) < 3:
            continue
        sec = section
        if sec in ("White", "Red", "?") and re.search(r"(?i)\bros[eé]\b|\brosado\b|\brosato\b", wine) and \
                not re.search(r"(?i)champagne|brut|sparkling|cr[eé]mant|cava\b", wine):
            sec = "Rosé"
        if grapes and re.search(r"(?i)\(orange\)|skin contact", grapes + " " + s) and sec in ("White", "Rosé", "?"):
            sec = "Orange"
        rows.append(_row(vid, sec, wine, prod, vint, price, s, fmt, grapes=grapes))
    return _dedupe(rows)


# ==========================================================================
# generic line parsers
# ==========================================================================


def _clean_body(body: str, bins: bool = True) -> str:
    if bins:
        body = re.sub(r"^\s*(?:#\s*)?(?:\d{1,2}-)?\d{2,6}[a-z]?\s+(?=\S)", "", body)          # bin numbers
    body = re.sub(r"(?:\s*[.·…_]){2,}\s*", " ", body)                           # dot leaders
    return _tidy(body.replace("$", " "))


def _mk(split, bins: bool = True, sub_prefix: bool = False):
    """Parser 'body [vintage]' -> split(body) gives (wine, producer)."""
    def parse(body, sub, section):
        b = _clean_body(body, bins)
        fmt = _fmt(b)
        b = _tidy(FMT_STRIP.sub(" ", b))
        b, v = _vint(b)
        w, p = split(b)
        if sub_prefix and sub and w and _n(sub) not in _n(w) and _appellation(sub):
            w = f"{_hcap(sub)} {w}" if p else w
        return w, p, v, fmt
    return parse


GRAPE_WORDS = re.compile(
    r"(?i)^(?:chardonnay|sauvignon blanc|sauvignon|pinot noir|pinot grigio|pinot gris|pinot blanc|riesling|merlot|"
    r"cabernet sauvignon|cabernet franc|cabernet|syrah|shiraz|grenache|garnacha|tempranillo|malbec|chenin blanc|viognier|"
    r"albari[nñ]o|gr[uü]ner veltliner|gamay|nebbiolo|sangiovese|zinfandel|primitivo|carmen[eè]re|verdejo|vermentino|"
    r"gew[uü]rztraminer|assyrtiko|s[eé]millon|menc[ií]a|xinomavro|furmint|aglianico|blends?|red blends?|white blends?|"
    r"other|others|other reds|other whites|bordeaux blends?|rh[oô]ne blends?|interesting|varietals?|.*\bblends?)$")


BROAD = {_n(x) for x in (
    "campania", "abruzzo", "puglia", "lazio", "umbria", "marche", "le marche", "toscana", "tuscany", "piemonte",
    "piedmont", "veneto", "sicilia", "sicily", "sardegna", "sardinia", "calabria", "basilicata", "liguria", "lombardia",
    "lombardy", "friuli", "friuli-venezia giulia", "friuli venezia giulia", "trentino", "trentino-alto adige",
    "alto adige", "emilia-romagna", "emilia romagna", "valle d'aosta", "molise", "etna", "burgundy", "bourgogne",
    "bordeaux", "loire", "loire valley", "rhone", "rhône", "rhône valley", "rhone valley", "northern rhône",
    "southern rhône", "alsace", "jura", "savoie", "provence", "languedoc", "roussillon", "beaujolais", "corsica",
    "south west", "southwest", "galicia", "catalonia", "castilla y león", "castilla y leon", "andalucia", "canary islands",
    "mosel", "rheingau", "rheinhessen", "pfalz", "nahe", "baden", "wachau", "kamptal", "burgenland", "napa", "sonoma",
    "napa valley", "sonoma county", "central coast", "willamette valley", "finger lakes", "long island", "douro",
    "alentejo", "mendoza", "patagonia", "marlborough", "barossa", "santorini", "crete", "macedonia", "peloponnese",
    "côte de nuits", "cote de nuits", "côte de beaune", "cote de beaune", "côte chalonnaise", "mâconnais", "maconnais",
    "left bank", "right bank", "côte d'or", "cote d'or")}


def _appellation(sub: str) -> bool:
    """A header worth prefixing to the wine name (an appellation, not a country / region / grape / style)."""
    k = _n(sub)
    rest = re.sub(r"(?i)\b(?:wines?|whites?|reds?|ros[eé]s?|sparkling|orange|still|dry|and|&|-)\b", " ", sub).strip(" -&,")
    if not k or not rest or k in COUNTRIES or k in BROAD or GRAPE_WORDS.match(sub) or GRAPE_WORDS.match(rest):
        return False
    if re.search(r"(?i)contin|\baltri\b|\bvini\b|\bother\b|\bmisc", sub) or "," in sub or ":" in sub:
        return False
    if re.search(r"(?i)\b(?:valley|coast|county|region|wines?|france|italy|spain|usa|california|oregon|germany|"
                 r"austria|australia|new world|old world|others?|south|north|east|west|central|island|islands|"
                 r"classics?|light|medium|full|bodied|crisp|aromatic|rich|savory|earthy|bright|fruit|world|"
                 r"selection|list|cellar|reserve list|collection|producers?|growers?|houses?|vintage|"
                 r"burgundy|bordeaux|rh[oô]ne|loire|alsace|piedmont|piemonte|tuscany|toscana|veneto|sicily|sicilia|"
                 r"champagne|jura|savoie|beaujolais|provence|languedoc|douro|rioja|mosel|napa|sonoma|willamette)\b", sub):
        return False
    return True


def _glue(lines: list[str]) -> list[str]:
    """'… magnum900' / '… 3L5400' / '…non-alcoholic19': a price glued to the text."""
    return [re.sub(r"(?<=[A-Za-z])(\d{2,5})\s*$", r" \1", x) for x in lines]


def _hcap(s: str) -> str:
    return _cap(s.upper()) if s and s.lower() == s else _cap(s)


def _pw_sub(body: str, sub: str = "") -> tuple[str, str | None]:
    """'Producer, Label, (Appellation,) Region' -> (label, producer); a bare producer takes the header."""
    parts = _parts(body)
    if not parts:
        return "", None
    chain = sub or ""
    sub = re.sub(r"\s+[-–]\s+", " ", chain.rsplit(" > ", 1)[-1])
    if len(parts) == 1:
        p = parts[0]
        g = GRAPE_FIND.search(chain)
        if re.match(r"(?i)ch[aâ]teau |clos |castello ", p):
            return (f"{_hcap(sub)} {p}" if sub and _appellation(sub) else p), p
        return (_hcap(sub) if sub and _appellation(sub) else g.group(0).title() if g else p), p
    prod, rest = parts[0], parts[1:]
    rest2, geo = _drop_geo(rest, keep=0)
    if not rest2:
        g = GRAPE_FIND.search(chain)
        rest2 = [_hcap(sub)] if sub and _appellation(sub) else [g.group(0).title()] if g else [geo or prod]
    w = ", ".join(rest2)
    if sub and _appellation(sub) and _n(sub) not in _n(w) and not re.search(r"(?i)\bbrut\b|champagne", w):
        w = f"{_hcap(sub)} {w}"
    return w, prod


def _q2c(s: str) -> str:
    """'Producer ‘Label’ | Brut' / 'Producer – Label' -> 'Producer, ‘Label’, Brut'."""
    s = re.sub(r",(['’”])(?=\s|$)", r"\1,", s)                          # 'Label,' -> 'Label',
    s = re.sub(r"\s*\|\s*", ", ", s)
    s = re.sub(r"\s+[–—]\s+", ", ", s)
    s = re.sub(r"(?<=[\w.])\s+(?=[‘“\"])", ", ", s)
    s = re.sub(r"(?<=\w)\s+'(?=[A-ZÀ-Ý])", ", '", s)
    s = re.sub(r"(?<=\w)'\s+(?=[A-ZÀ-Ý])", "', ", s)
    return s


LEAD_VINT = re.compile(rf"^(?:(?P<y>{YEAR})|(?P<nv>(?i:n\.?v\.?)|MV))\s+")


def _mk_sub(split=_pw_sub, bins: bool = True, norm=None):
    def parse(body, sub, section):
        b = _clean_body(body, bins)
        if norm:
            b = norm(b)
        fmt = _fmt(b)
        b = _tidy(FMT_STRIP.sub(" ", b))
        m = LEAD_VINT.match(b)
        if m:
            v = int(m.group("y")) if m.group("y") else None
            b = b[m.end():]
        else:
            b, v = _vint(b)
        w, p = split(b, sub)
        return w, p, v, fmt
    return parse


# 1743 Crane Club ----------------------------------------------------------------------------------
def b27_craneclub_pdf(vid: str, raw: bytes) -> list[WineRow]:
    lines = _glue(_lines(raw, "raw"))
    return _scan(vid, lines, _mk_sub(), start=r"^BLANC DE BLANCS$", stop=r"^FORTIFI ?ED|^LARGE FORMAT")



def _merge2(lines: list[str], price_fn=None, ok=None) -> list[str]:
    """Two-line entries 'HEAD $price' + 'detail': -> 'HEAD || detail $price'."""
    pf = price_fn or _price_end
    out, i = [], 0
    lines = [clean_space(x) for x in lines if clean_space(x)]
    while i < len(lines):
        s = lines[i]
        body, price = pf(s)
        if price is not None and i + 1 < len(lines):
            nxt = lines[i + 1]
            if pf(nxt)[1] is None and (ok(nxt) if ok else nxt.upper() != nxt):
                m = (DOLLAR_END if pf is _price_dollar else PRICE_END).search(s)
                out.append(f"{body} || {nxt} {s[m.start():].strip()}")
                i += 2
                continue
        out.append(s)
        i += 1
    return out


QUOTED = re.compile(r"[‘'“\"](.+?)[’'”\"](?=[\s,.]|$)")


def _detail_label(detail: str, prod: str | None = None) -> str:
    """'‘Cuvée Colette’, Alsace, France' -> 'Cuvée Colette'; 'Rhône Valley, France' -> ''."""
    parts = [p for p in _parts(detail.replace(".", ",") if "," not in detail else detail)]
    rest, _ = _drop_geo(parts, keep=0)
    rest = [p for p in rest if not (prod and _n(p) == _n(prod)) and not re.search(r"(?i)\(\d|abv|%", p)]
    if not rest:
        return ""
    # an appellation-like last part ('Collio', 'Soave') stays: only clear regions were dropped
    return ", ".join(rest[:2])


def _head_detail(body: str, sub: str = "") -> tuple[str, str | None]:
    """'APPELLATION, Producer || label, region, country' or 'PRODUCER || label, region'."""
    head, _, detail = body.partition("||")
    head, detail = _tidy(head), _tidy(detail)
    if "," in head:
        app, prod = head.split(",", 1)
        label = _detail_label(detail, prod.strip())
        w = _cap(app.strip())
        if label and _n(label) not in _n(w):
            w = f"{w} {label}"
        return w, _tidy(prod)
    prod = _cap(head)
    label = _detail_label(detail, prod)
    return (label or prod), prod


def _mk2(split=_head_detail):
    def parse(body, sub, section):
        fmt = _fmt(body)
        b = _tidy(FMT_STRIP.sub(" ", body.replace("$", " ")))
        head, _, detail = b.partition("||")
        detail, v = _vint(detail)
        if v is None:
            head, v = _vint(head)
        w, p = split(f"{head} || {detail}", sub)
        return w, p, v, fmt
    return parse


# 1742 Buddakan --------------------------------------------------------------------------------------
def b27_buddakan_pdf(vid: str, raw: bytes) -> list[WineRow]:
    return _scan(vid, _merge2(_lines(raw, "raw"), _price_dollar), _mk2(), skip_extra=r"after dinner|\bdinner\b",
                 price_fn=_price_dollar)



from .region_b04 import _wineish  # noqa: E402

GRAPE_FIND = re.compile(
    r"(?i)\b(?:chardonnay|sauvignon blanc|pinot noir|pinot grigio|pinot gris|pinot blanc|riesling|merlot|"
    r"cabernet sauvignon|cabernet franc|syrah|shiraz|grenache|garnacha|tempranillo|malbec|chenin blanc|viognier|"
    r"albari[nñ]o|gr[uü]ner veltliner|gamay|nebbiolo|sangiovese|zinfandel|primitivo|carmen[eè]re|verdejo|vermentino|"
    r"gew[uü]rztraminer|assyrtiko|s[eé]millon|menc[ií]a|xinomavro|furmint|aglianico|blaufr[aä]nkisch|petite sirah|"
    r"barbera|dolcetto|mourv[eè]dre|cinsault|carignan|trousseau|poulsard|savagnin|melon|torront[eé]s|"
    r"bordeaux blend|red blend|white blend|proprietary red|meritage)\b")
APP_HEAD = re.compile(r"(?i)^(?:champagne|ros[eé] champagne|prosecco|cava|cr[eé]mant|franciacorta|sancerre|chablis|"
                      r"pouilly|vouvray|muscadet|bourgogne|meursault|puligny|chassagne|ch[aâ]teauneuf|c[oô]tes?|"
                      r"saint|st\.|gevrey|vosne|chambolle|nuits|pommard|volnay|beaune|savigny|morgon|fleurie|"
                      r"brouilly|barolo|barbaresco|brunello|chianti|amarone|valpolicella|soave|gavi|etna|bolgheri|"
                      r"toscana|rioja|ribera|priorat|rias|r[ií]as|txakoli|douro|vinho|sp[aä]tlese|kabinett|"
                      r"blanc de|sparkling|ros[eé]\b|tokaj|langhe|roero|vino nobile|rosso|montepulciano|super tuscan|"
                      r"marsannay|santenay|rully|mercurey|givry|macon|m[aâ]con|pouilly|ladoix|corton|aloxe|"
                      r"hermitage|crozes|cornas|c[oô]te|gigondas|vacqueyras|bandol|cahors|madiran|margaux|pauillac|"
                      r"pomerol|pessac|graves|bordeaux|haut|sauternes|alsace|vin de|vino|igt|doc|ribeira|bierzo|"
                      r"valdeorras|jumilla|toro|montsant|navarra|g[ée]n[ée]rique)")


def _is_head(p: str) -> bool:
    return bool(GRAPE_FIND.search(p) or APP_HEAD.search(p) or _wineish(p))


def _aw(body: str, sub: str = "") -> tuple[str, str | None]:
    """Mixed 'Appellation|Grape, Producer, label, region' / 'Producer, label, region' lines."""
    parts = _parts(body)
    if not parts:
        return "", None
    parts, geo = _drop_geo(parts, keep=1)
    if len(parts) == 1:
        p = parts[0]
        g = GRAPE_FIND.search(sub or "")
        sub = (sub or "").rsplit(" > ", 1)[-1]
        if _is_head(p):
            return p, None
        return (g.group(0).title() + (f" {geo}" if geo else "") if g else geo or p), p
    if _is_head(parts[0]) and not PRODUCER_RX.search(parts[0]) or \
            PRODUCER_RX.search(parts[1]) and not PRODUCER_RX.search(parts[0]) and not parts[0].startswith("'"):
        cand = [k for k in range(1, len(parts)) if not parts[k].startswith("'") and not _is_head(parts[k])]
        k = cand[0] if cand else 1
        w = ", ".join(parts[:k] + parts[k + 1:])
        return w, parts[k]
    prod, rest = parts[0], parts[1:]
    w = ", ".join(rest)
    last = re.sub(r"\s+[-–]\s+", " ", (sub or "").rsplit(" > ", 1)[-1])
    if last and _appellation(last) and _n(last) not in _n(w) and not _is_head(w) and section_ok(last):
        w = f"{_hcap(last)} {w}"
    return w, prod


def section_ok(sub: str) -> bool:
    """Headers that are not appellations although _appellation lets them through."""
    return not re.search(r"(?i)grandes? marques|growers?|special club|vintage|non[- ]vintage|single|"
                         r"varietals?|blends?|interesting|classic|under|over|coravin|reserve|selection|bottles?", sub)


# 1757 TAO Downtown ----------------------------------------------------------------------------------
def b27_tao_pdf(vid: str, raw: bytes) -> list[WineRow]:
    return _scan(vid, _lines(raw), _mk_sub(_aw), start=r"^Large Format Bottles", stop=r"^Sipping Spirits")



# 1765 The Clocktower --------------------------------------------------------------------------------
def b27_clocktower_pdf(vid: str, raw: bytes) -> list[WineRow]:
    return _scan(vid, _lines(raw), _mk_sub(norm=_q2c), start=r"^CHAM PAGNE AND SPARKLING WINES$", stop=r"^HALF BOTTLES|^SPIRITS",
                 skip_extra=r"late[- ]harvest")



def _simple(split=_pw_sub, *, norm=None, layout: bool | str = True, cols: int | None = None, cuts=None,
            bins: bool = True, prep=None, **kw):
    """An importer = PDF/HTML lines -> _scan with a splitter."""
    def fn(vid: str, raw: bytes) -> list[WineRow]:
        if raw[:4] == b"%PDF":
            lines = _cols(raw, cols, layout, cuts) if cols else _lines(raw, layout)
        else:
            lines = _html_lines(raw)
        lines = _glue(lines)
        if prep:
            lines = prep(lines)
        return _scan(vid, lines, _mk_sub(split, bins, norm), **kw)
    return fn


def _wp_last(body: str, sub: str = "") -> tuple[str, str | None]:
    """'Wine "Label", Producer (Region)' -> (wine, producer): the producer is the last comma part."""
    body = re.sub(r"\s*\([^)]*\)\s*$", "", body).strip()
    parts = _parts(body)
    if len(parts) < 2:
        return body, None
    return ", ".join(parts[:-1]), parts[-1]


def _pw_q(body: str, sub: str = "") -> tuple[str, str | None]:
    return _pw_sub(_q2c(body), sub)


b27_usc_pdf = _simple(_pw_q, start=r"^SPARKLING WINES$", stop=r"^SWEET & FORTIFIED$")
b27_riverpark_pdf = _simple(_aw, norm=_q2c, start=r"^BOTTLE$", stop=r"^HALF BOTTLES$|^SWEET AND FORTIFIED")
b27_coqodaq_pdf = _simple(_aw, start=r"100 Under 100", stop=r"^SPIRITS$", skip_extra=r"low abv|no abv|bubbles under",
                          sec_default="Sparkling")
b27_aifiori_pdf = _simple(_wp_last, sec_default="Sparkling", start=r"^LES GRANDES MARQUES$", stop=r"^FORTIFIED AND SWEET WINE|^SPIRITS")


def _dash2c(s: str) -> str:
    return _q2c(re.sub(r"\s+-\s+", ", ", s))


b27_upland_pdf = _simple(_aw, norm=_dash2c, rose_sparkling=True, stop=r"^(?:SWEET|DESSERT|FORTIFIED)")


def _pw_nosub(body: str, sub: str = "") -> tuple[str, str | None]:
    return _pw_sub(_q2c(body), "")


b27_hawksmoor_pdf = _simple(_pw_nosub, cols=2, start=r"^W ?O ?R ?L ?D S ?P ?A ?R ?K", skip_extra=r"wine club|halfs")


b27_dante_pdf = _simple(_aw, norm=_q2c, start=r"^By the Bottle$", stop=r"^(?:SWEET|DESSERT|FORTIFIED|SPIRITS)")


def _title(s: str) -> str:
    """lower-case list text -> title case ('bérêche et fils' -> 'Bérêche et Fils')."""
    return _cap(s.upper()) if s and s.lower() == s else s


def _barbuto_parse(body, sub, section):
    """'4600  nv  blanc de blancs 'cuis 1er cru' brut - pierre gimonnet - cuis - chardonnay'."""
    b = _clean_body(body)
    fmt = 3000 if re.search(r"(?i)\bdbl magnum", b) else 1500 if re.search(r"(?i)\bmagnum", b) else 750
    b = re.sub(r"(?i)\b(?:dbl )?magnum\b", " ", b).strip()
    m = LEAD_VINT.match(b)
    v = int(m.group("y")) if m and m.group("y") else None
    if m:
        b = b[m.end():]
    parts = [p.strip() for p in re.split(r"\s+-\s+", b) if p.strip()]
    if len(parts) < 2:
        return None
    grapes = parts[-1] if len(parts) >= 4 else None
    return _title(parts[0]), _title(parts[1]), v, fmt, grapes


def b27_barbuto_pdf(vid: str, raw: bytes) -> list[WineRow]:
    return _scan(vid, _lines(raw), _barbuto_parse, skip_extra=r"0\.0%|\bcider\b|dessert|dolce")


def _capq(b: str) -> str:
    """CAPS lines, optionally followed by the grapes in lower case ('… LANGUEDOC cabernet sauvignon, merlot')."""
    m = re.match(r"^(.*?[A-ZÀ-Ý0-9'’)])\s+([a-zà-ÿ][a-zà-ÿ ,\-/&'’.]+)$", b)
    if m and m.group(1).upper() == m.group(1):
        b = m.group(1)
    return _q2c(_cap(b) if b.upper() == b else b)


b27_pastis_pdf = _simple(_pw_sub, norm=_capq, stop=r"SMALL FORMAT|LARGE FORMAT", reset=r"L'[ÉE]T[ÉE] AU PASTIS")


def _zaffri_parse(body, sub, section):
    """'Producer ‘Label’ Region, Country 2023 Grape, Grape' (the grapes after the vintage)."""
    b = _clean_body(body, bins=False)
    fmt = _fmt(b)
    b = _tidy(FMT_STRIP.sub(" ", b))
    m = re.match(rf"^(?P<v>{YEAR}|NV)\s+(?P<pre>.+)$", b) or \
        re.match(rf"^(?P<pre>.*?)[\s,]+(?P<v>{YEAR}|NV)\b\s*(?P<g>.*)$", b)
    if not m:
        return None
    v = int(m.group("v")) if m.group("v").isdigit() else None
    grapes = (m.groupdict().get("g") or "").strip(" ,") or None
    w, p = _pw_sub(_q2c(m.group("pre")), "")
    if grapes and (not w or w == p or _n(w) in COUNTRIES or _n(w) in REGIONS):
        w = grapes
    return w, p, v, fmt, grapes


def b27_zaffri_pdf(vid: str, raw: bytes) -> list[WineRow]:
    return _scan(vid, _lines(raw, "raw"), _zaffri_parse, start=r"^SPARKLING WINE$", unskip=r"grandes marques|growers",
                 rose_sparkling=True)


b27_junoon_pdf = _simple(_aw, layout="raw", start=r"^CHAMPAGNE & SPARKLING$", stop=r"^SWEET WINES$",
                         rose_sparkling=True)




def _fix_q(lines: list[str]) -> list[str]:
    """Massara's PDF drops every 'q' glyph ('Cin ue uerce', 'Numerocin ue')."""
    out = []
    for x in lines:
        x = re.sub(r"(?<=[b-df-hj-np-tv-z]) (?=u[aeio])", "q", x)
        x = re.sub(r"(?<![\w])(?=u[ae][a-zà-ÿ])", "Q", x)
        out.append(x)
    return out


b27_massara_pdf = _simple(_pw_q, prep=_fix_q, start=r"^Spumante$", stop=r"^Bottiglie Grandi")



def _join_next(lines: list[str], ok, price_fn=None) -> list[str]:
    """'Producer, label   190' + continuation line '‘Cuvée’ Extra Brut NV' -> one line."""
    pf = price_fn or _price_end
    lines = [clean_space(x) for x in lines if clean_space(x)]
    out, i = [], 0
    while i < len(lines):
        s = lines[i]
        body, price = pf(s)
        if price is not None and i + 1 < len(lines) and pf(lines[i + 1])[1] is None and ok(lines[i + 1]):
            m = PRICE_END.search(s)
            out.append(f"{body} {lines[i + 1]} {s[m.start():].strip()}")
            i += 2
            continue
        out.append(s)
        i += 1
    return out


def _sohm_prep(lines: list[str]) -> list[str]:
    k = [i for i, x in enumerate(lines) if re.search(r"by t ?he\s*$", x)]
    lines = lines[k[1]:] if len(k) > 1 else lines
    lines = [re.sub(r"(?i)\s*\bcoravin\b", "", x) for x in lines]
    return _join_next(lines, lambda n: bool(re.search(r"^[‘'\"“]|[‘'’]\d\d$|\bNV$|\b(?:19|20)\d\d$", n)) and
                      not _colour(n) and len(n) < 70)


b27_sohm_pdf = _simple(_pw_q, cols=2, prep=_sohm_prep, stop=r"^MAGNUM/LARGE FORMAT|^SPIRITS", rose_sparkling=True, join=True,
                       colour_fn=lambda t: None if re.search(r"(?i)c[oô]te des blancs", t) else _colour(t),
                       block=r"^H A L F", block_end=r"^(?:[A-Z] ){3}")


b27_amphora_pdf = _simple(_pw_sub, start=r"^Amphora\s+Sparkling", stop=r"^DESSERT\s*$",
                          colour_fn=lambda t: _colour(t) if re.match(r"Amphora\s|(?:CHAMPAGNE )?(?:ROSÉ|WHITE|RED|ORANGE|SKIN)", t)
                          else None)


FI_FIX = [(r"\bnger lakes", "finger lakes"), (r"\ble aive\b", "leflaive"), (r"\bsinger- scher", "singer-fischer"),
          (r"\bne wines\b", "fine wines"), (r"\bstuf ng", "stuffing")]


def _noreetuh_prep(lines: list[str]) -> list[str]:
    """'producer   wine, appellation vintage   price' (layout columns): mark the producer column with ' | '."""
    k = next((i for i, x in enumerate(lines) if re.search(r"artisanal cocktails", x)), 0)
    out = []
    for x in lines[k:]:
        for a, b in FI_FIX:
            x = re.sub(a, b, x)
        if _price_end(x.strip())[1] is not None:
            m = re.match(r"^\s*(\S.*?)\s{2,}(\S.*)$", x)
            if m:
                x = f"{m.group(1)} | {m.group(2)}"
        out.append(x)
    return _join_next(out, lambda n: bool(re.search(rf"(?:{YEAR}|nv)(?:\s*\(\d+ ?ml\))?$", n)) and "|" not in n
                      and not _colour(n))


def _noreetuh_parse(body, sub, section):
    b = _clean_body(body, bins=False)
    if " | " not in b:
        return None
    prod, wine = b.split(" | ", 1)
    fmt = _fmt(wine)
    wine = _tidy(FMT_STRIP.sub(" ", wine))
    wine = re.sub(r"\((?:served|chilled)[^)]*\)", "", wine)
    wine, v = _vint(wine)
    return _title(wine), _title(prod), v, fmt


def b27_noreetuh_pdf(vid: str, raw: bytes) -> list[WineRow]:
    lines = _noreetuh_prep(_lines(raw))
    return _scan(vid, lines, _noreetuh_parse, stop=r"^magnums \(1500ml\)", noskip=r"off-dry|sweet & dry styles",
                 colour_fn=lambda t: "White" if re.search(r"(?i)riesling", t) else _colour(t), sub_len=60)


def _luthun_parse(body, sub, section):
    """'Producer | Wine | Vintage || Appellation | Region | Grapes (| 500 mL)'."""
    head, _, detail = body.partition("||")
    hp = [p.strip() for p in head.split("|") if p.strip()]
    dp = [p.strip() for p in detail.split("|") if p.strip()]
    if len(hp) < 2:
        return None
    fmt = _fmt(detail)
    v = None
    if re.fullmatch(rf"(?:base )?{YEAR}(?:/{YEAR})?|NV", hp[-1], re.I):
        v = int(YEAR_RX.search(hp[-1]).group(0)) if YEAR_RX.search(hp[-1]) and not hp[-1].lower().startswith("base") \
            else None
        hp = hp[:-1]
    prod = hp[0]
    wine = ", ".join(hp[1:]) or (dp[0] if dp else prod)
    dp = [p for p in dp if not re.search(r"(?i)\d+ ?ml|%", p)]
    grapes = dp[2] if len(dp) >= 3 else None
    return wine, prod, v, fmt, grapes


def b27_luthun_pdf(vid: str, raw: bytes) -> list[WineRow]:
    lines = _merge2(_lines(raw), ok=lambda n: "|" in n)
    return _scan(vid, lines, _luthun_parse, start=r"^SPARKLING & CHAMPAGNE$", stop=r"^SWEET$|^VERMOUTH$")


def b27_donangie_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """Three-line entries 'GRAPE  price' / 'Producer ‘label’' / 'Region, IT vintage'; a grape header without price
    is followed by the producer and by 'Region vintage price' / '‘label’ vintage price' lines (one wine each)."""
    lines = [clean_space(x) for x in _lines(raw)]
    lines = [x for x in lines if x and not re.fullmatch(r"ne,|\d{1,2}|\* try these", x)]
    k = [i for i, x in enumerate(lines) if re.fullmatch(r"(?i)sparkling wine", x)]
    lines = lines[k[1]:] if len(k) > 1 else lines
    rows: list[WineRow] = []
    section, grape, prod, label, i = "Sparkling", "", "", "", 0
    while i < len(lines):
        x = lines[i]
        i += 1
        if re.fullmatch(r"(?i)spirits", x):
            break
        if x.lower() == x and not re.search(r"\d", x):
            c = _colour(x)
            if c or "secret" in x:
                section = "Red" if "secret" in x else c
            continue
        body, price = _price_end(x)
        head = _despace(body)
        if head.upper() == head and re.search(r"[A-Z]{3}", head) and not YEAR_RX.search(head):
            grape, prod, label = _hcap(head), "", ""
            if price is not None and i + 1 < len(lines):
                p2, p3 = lines[i], lines[i + 1]
                i += 2
                m = re.match(r"^(.*?)\s*([‘'“\"].*)$", p2)
                prod, label = (m.group(1), m.group(2)) if m and m.group(1) else (p2, "")
                fmt = _fmt(p3)
                _, v = _vint(FMT_STRIP.sub(" ", p3))
                if fmt == 750:
                    rows.append(_row(vid, section, f"{grape} {_tidy(label)}".strip(), _tidy(prod), v, price,
                                     f"{x} | {p2} | {p3}"))
            continue
        if price is None:
            if grape and not prod:
                m = re.match(r"^(.*?)\s*([‘'“\"].*)$", x)
                prod, label = (m.group(1), m.group(2)) if m and m.group(1) else (x, "")
            continue
        if grape and prod and _fmt(x) == 750:
            rest, v = _vint(FMT_STRIP.sub(" ", body))
            lab = rest if rest.startswith(("‘", "'", "“")) else label
            rows.append(_row(vid, section, f"{grape} {_tidy(lab)}".strip(), _tidy(prod), v, price, f"{grape} | {prod} | {x}"))
    return _dedupe([r for r in rows if r.price_bottle and r.price_bottle >= 30])


LEON_BIN = re.compile(r"^[A-Q]\d{1,2}\s+")


def b27_leons_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """Booklet read with -raw: 'BIN Producer, wine appellation vintage price', wrapped onto a second line
    (vintage and/or price) when an entry is long; region headers in between."""
    seq: list[str] = []
    for page in range(4, 9):                           # pages 1-3: cocktails, glasses, spirits
        for x0 in (0, 504):                            # 1008 x 612 pt pages, one list per half
            half = [clean_space(x) for x in re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ",
                                                      _pdf_text(raw, "raw", page, page, (x0, 0, 504, 612))).splitlines()]
            heads = [x for x in half if re.fullmatch(r"[A-Z][A-Z &]+", x)]
            seq += heads[:1] + [re.sub(r"\s*\(b\.\s*\d+\)", "", x) for x in half if x and x not in heads]
    rows: list[WineRow] = []
    section, i = "", 0
    while i < len(seq):
        x = seq[i]
        i += 1
        if not LEON_BIN.match(x):
            if re.fullmatch(r"[A-Z][A-Z &]+", x):
                section = x.title()
            elif x == "Rosati":
                section = "Rosé"
            continue
        e = LEON_BIN.sub("", x)
        while i < len(seq) and not LEON_BIN.match(seq[i]) and not re.fullmatch(r"[A-Z][A-Z &]+|Rosati", seq[i]) \
                and not re.fullmatch(r"[a-zà-ÿ' ]+", seq[i]) and (
                not re.search(r"\d{2,4}$", e) or not re.search(rf"{YEAR}|\bNV\b|\(Magnum\)", e)):
            e += " " + seq[i]
            i += 1
        e = clean_space(e)
        m = re.search(r"\s(\d{2,4})(?=\s|$)(?!.*\s\d{2,4}(?:\s|$))", e)
        mp = re.search(r"\s(\d{2,4})(?:\s+(?:\S.*)?)?$", e)
        # price = last 2-4 digit number that is not a year in the entry; take it out of the text
        nums = [mm for mm in re.finditer(r"(?<![\w.])(\d{2,4})(?![\w.])", e)]
        price_m = None
        for mm in reversed(nums):
            if not re.fullmatch(YEAR, mm.group(1)) or len(nums) == 1:
                price_m = mm
                break
        if price_m is None:
            continue
        price = float(price_m.group(1))
        body = clean_space(e[:price_m.start()] + " " + e[price_m.end():])
        if re.search(r"(?i)magnum", body):
            continue
        body = re.sub(r"\(b\.\s*\d+\)", "", body)
        body, v = _vint(body)
        if "," in body:
            prod, wine = [clean_space(p) for p in body.split(",", 1)]
        else:
            prod, wine = body, body
        if not wine:
            wine = prod
        if price >= 30:
            rows.append(_row(vid, section, wine, prod, v, price, e))
    return _dedupe(rows)


def _amali_prep(lines: list[str]) -> list[str]:
    out = []
    for x in lines:
        x = re.sub(r"\bLe aive\b", "Leflaive", x)
        x = re.sub(r",\s*([’'”\"])", r"\1,", x)
        x = re.sub(r"^\s*(?:\d{2,4}[A-Z]?|BTG)\s{2,}", "", x)
        x = re.sub(r"(\S)\.(\s{2,}\d)", r"\1\2", x)
        out.append(x)
    return out


b27_amali_pdf = _simple(_pw_sub, prep=_amali_prep, start=r"^BUBBLES$", stop=r"^DESSERT WINES$", rose_sparkling=True,
                        noskip=r"(?i)^bubbles$")



def _wine30_prep(lines: list[str]) -> list[str]:
    """'2019 Producer, wine, region' / '$60.00' -> one line; grape headers get their colour ('Reds' / 'Whites')."""
    out, colour = [], ""
    for x in lines:
        if x in ("Reds", "Whites"):
            colour = x[:-1].upper()
            continue
        if re.fullmatch(r"\$\s*[\d,]+(?:\.\d\d)?", x) and out:
            out[-1] += "  " + x
            continue
        if x.endswith(":") and x.upper() == x and colour:
            if not re.search(r"(?i)sparkling|champagne|ros[eé]", x):
                x = f"{colour}: {x[:-1]}"
        out.append(x)
    return out


b27_wine30_html = _simple(_pw_sub, bins=False, prep=_wine30_prep, start=r"^RED: CABERNET", stop=r"^6 oz pour$", price_fn=_price_dollar)


def _blackbarn_prep(lines: list[str]) -> list[str]:
    out, colour = [], "SPARKLING"
    for x in lines:
        x = x.replace("✪", " ")
        x = re.sub(r"\s(N\.?V\.?|\d{4})\s*/\s*(\d[\d,]*)$", r" \1  \2", clean_space(x))
        x = re.sub(r",?\s*(?:1\.5l Magnum|Magnum 1\.5L)", " (1.5L)", x)
        x = re.sub(r",\s*(?:France|USA|Italy|Spain|Portugal|Germany|Austria|Argentina|Chile|New Zealand|Australia|"
                   r"South Africa|Greece|Lebanon)(?=\s+(?:N\.?V|\d{4})\s{2})", "", x)
        x = re.sub(r",\s*(?:California|Oregon|Washington)(?=,|\s+(?:N\.?V|\d{4})\s{2})", "", x)
        if re.fullmatch(r"\(Year ?/ ?Bottle\)", x):
            continue
        if re.fullmatch(r"(?i)sparkling|white|red|ros[eé]|dessert.*|orange.*", x):
            colour = x
        elif out and not re.search(r"\d", x) and "," not in x and len(x) < 60:
            out.append(colour)                            # grape headers are siblings: restart the sub chain
            if "/" in x:                                  # grape lists, not appellations: no wine-name prefix
                continue
        out.append(x)
    return out


b27_blackbarn_html = _simple(_pw_sub, prep=_blackbarn_prep, start=r"^by the bottle$", stop=r"^\*Prices are subject")


def _brass_prep(lines: list[str]) -> list[str]:
    out = []
    for x in lines:
        if x.startswith("Show More about"):
            continue
        if re.fullmatch(r"\$\s*\d[\d,]*", x) and out:
            out[-1] += "  " + x.replace("$ ", "$")
            continue
        if out and re.search(r"\((?:Sparkling|White|Red)\)$|^Orange & Rosé", out[-1]) and "$" not in x \
                and not (len(out) > 1 and out[-2] == "__tag__"):
            out.append("__tag__")                          # 'FEATHERWEIGHTS & FLIRTS' style taglines
            continue
        out.append(x)
    out = [x for x in out if x != "__tag__"]
    out = [re.sub(r"\s(?:MAG|HB)(?=\s+\$)", " (1.5L)", x) for x in out]   # half bottles / magnums -> skipped
    return out


def _brass_norm(s: str) -> str:
    s = re.sub(r"\s+MV$", "", s)
    s = re.sub(r",\s*(?:FR|IT|ES|PT|AT|DE|US|CA|NY|OR|WA|AR|CL|NZ|SA|AU|HU|GR|SI|HR|GE|LB|CH)(?=\s+(?:MV|NV|\d{4})?\s*$)", "", s)
    return _dash2c(_cap(s) if s.upper() == s else s)


def _brass_colour(t: str) -> str | None:
    if re.search(r"(?i)pink persuasion", t):
        return "Rosé"
    return _colour(t) if re.search(r"\((?:Sparkling|White|Red|ORANGE[^)]*)\)|^FROM CHAMPAGNE", t) else None


b27_brass_html = _simple(_pw_sub, bins=False, prep=_brass_prep, norm=_brass_norm, price_fn=_price_dollar,
                         start=r"^FROM CHAMPAGNE \(MONTAGNE", stop=r"^A note on navigating", colour_fn=_brass_colour)


def b27_amelie_html(vid: str, raw: bytes) -> list[WineRow]:
    """Triplets 'Producer “Cuvée”' / 'glass / bottle' or 'bottle' / 'Appellation, Region · grapes · vintage. note'."""
    L = _html_lines(raw)
    try:
        k = [i for i, x in enumerate(L) if x == "Sparkling & Champagne"][1]
    except IndexError:
        return []
    rows: list[WineRow] = []
    section, colour, i = "Sparkling & Champagne", "Sparkling & Champagne", k + 1
    while i + 2 < len(L) + 1 and i < len(L):
        x = L[i]
        if x.startswith("Our produce"):
            break
        if i + 1 < len(L) and re.fullmatch(r"\d{2,4}(?:\s*/\s*\d{2,4})?", L[i + 1]) and i + 2 < len(L):
            price = float(L[i + 1].split("/")[-1])
            det = [clean_space(p) for p in L[i + 2].split("·")]
            vint = re.match(rf"({YEAR}|NV)", det[-1]) if det else None
            v = int(vint.group(1)) if vint and vint.group(1) != "NV" else None
            app = det[0].split(",")[0] if det else ""
            grapes = det[1] if len(det) > 2 else None
            m = re.search(r"[“\"]([^”\"]+)[”\"]", x)
            label = m.group(1) if m else ""
            prod = clean_space(re.sub(r"[“\"][^”\"]+[”\"]", " ", x)) if m else x
            if prod.endswith(("Rosé pétillant", "Pet-Nat")):
                label = clean_space(f"{label} {prod.split()[-1]}") if prod.endswith("Pet-Nat") else label
                prod = re.sub(r"\s+(?:Rosé pétillant|Pet-Nat)$", "", prod)
            wine = clean_space(f"{app} {label}") if label else app
            if price >= 30:
                rows.append(_row(vid, section, wine or prod, prod, v, price, f"{x} | {L[i + 1]} | {L[i + 2]}",
                                 grapes=grapes))
            i += 3
            continue
        if x in ("Rosé", "Orange & Skin Contact", "White Wines", "Red Wines", "Sparkling & Champagne"):
            colour = x
            section = x
        elif colour in ("White Wines", "Red Wines"):
            section = f"{colour} — {x}"
        i += 1
    return _dedupe(rows)


LOLAS_HEADS = {"champagne&otherbubbles": "Champagne & Other Bubbles", "chardonnay": "White - Chardonnay",
               "riesling": "White - Riesling", "italianwhites": "Italian Whites", "otherwhitevarieties": "Other White Varieties",
               "rosé": "Rosé", "pinotnoir": "Red - Pinot Noir", "syrah&friends": "Red - Syrah & Friends",
               "italianreds": "Italian Reds", "boldreds": "Bold Reds"}


def _lolas_prep(lines: list[str]) -> list[str]:
    """Letter-spaced section titles ('C h a rd o n n ay') -> plain titles with their colour."""
    out = []
    for x in lines:
        key = re.sub(r"\s+", "", x).lower()
        out.append(LOLAS_HEADS.get(key, x))
    return out


b27_lolas_pdf = _simple(_pw_sub, prep=_lolas_prep, start=r"BEVERAGE DIRECTOR", keep_fmt=(750, 1500))

REGION_IMPORTERS = {
    "b27_lolas_pdf": b27_lolas_pdf,
    "b27_amelie_html": b27_amelie_html,
    "b27_brass_html": b27_brass_html,
    "b27_blackbarn_html": b27_blackbarn_html,
    "b27_wine30_html": b27_wine30_html,
    "b27_amali_pdf": b27_amali_pdf,
    "b27_leons_pdf": b27_leons_pdf,
    "b27_donangie_pdf": b27_donangie_pdf,
    "b27_luthun_pdf": b27_luthun_pdf,
    "b27_noreetuh_pdf": b27_noreetuh_pdf,
    "b27_amphora_pdf": b27_amphora_pdf,
    "b27_sohm_pdf": b27_sohm_pdf,
    "b27_massara_pdf": b27_massara_pdf,
    "b27_zaffri_pdf": b27_zaffri_pdf,
    "b27_junoon_pdf": b27_junoon_pdf,
    "b27_pastis_pdf": b27_pastis_pdf,
    "b27_barbuto_pdf": b27_barbuto_pdf,
    "b27_dante_pdf": b27_dante_pdf,
    "b27_hawksmoor_pdf": b27_hawksmoor_pdf,
    "b27_upland_pdf": b27_upland_pdf,
    "b27_usc_pdf": b27_usc_pdf,
    "b27_riverpark_pdf": b27_riverpark_pdf,
    "b27_coqodaq_pdf": b27_coqodaq_pdf,
    "b27_aifiori_pdf": b27_aifiori_pdf,
    "b27_clocktower_pdf": b27_clocktower_pdf,
    "b27_tao_pdf": b27_tao_pdf,
    "b27_buddakan_pdf": b27_buddakan_pdf,
    "b27_craneclub_pdf": b27_craneclub_pdf,
}
