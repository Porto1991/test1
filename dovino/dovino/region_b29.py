"""Importers for Paolo's list of New York venues, batch 29 (census 1830-1873, group newyork-4).

Sources are in sources_b29.json (ids ``n<census>_<slug>``). Prices are USD bottle prices as printed.

Most lists are PDFs or HTML pages with one wine per line and the bottle price at the end. ``_drive`` walks
the lines, follows the section headers (sparkling, white, rosé, orange, red...) and drops the sections Paolo
asked to skip (glasses, half bottles, magnums / large formats, sweet wines, beer, cider, spirits...); a
per-venue ``parse(line)`` turns a wine line into (wine, producer, vintage, price, grapes). Two-column PDFs are
read one column at a time (``_cols``: pdftotext on a cropped page). Every importer has the usual signature
``fn(venue_id, raw) -> list[WineRow]`` and is registered under a ``b29_`` name.
"""
from __future__ import annotations

import re

from .model import WineRow
from .region_b04 import _dedupe, _html_lines, _section_of, _soup
from .shops import _pdf_text
from .textutil import clean_space

REGION_IMPORTERS: dict = {}
REGION_FETCHERS: dict = {}

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<!\d){YEAR}(?!\d)")

SKIP_RX = re.compile(
    r"by the glass|\bglass(?:es)?\b|\bcoravin\b|carafe|half[- ]?bottles?|\bhalves\b|\b37\.?5 ?cl|\b375 ?ml|\b500 ?ml|"
    r"magnum|large format|big bottles|\bdessert|\bsweet|sticki|fortified|\bports?\b|sherr|madeira|"
    r"non[- ]?alc|alcohol[- ]free|zero proof|zer[oø] pr[oø]{2}f|\bbeers?\b|lager|\bciders?\b|perry|cocktail|spirit|\bgin\b|whisk|"
    r"vodka|tequila|mezcal|agave|\brum\b|\brums\b|brandy|brandies|cognac|armagnac|calvados|liqueur|digesti|aperiti|amari\b|amaro|"
    r"soft drink|mocktail|\bsak[eè]\b|on tap|draft|vermouth|bourbon|scotch|makgeolli|grappa|\bmead\b",
    re.I)
SEC_EXTRA = [
    ("Sparkling", re.compile(r"champagne|sparkl|bubbl|effervesc|fizz|frizzant|spumant|cr[eé]mant|p[eé]t[- ]?nat|bollicin|metodo classico|cava\b|sekt", re.I)),
    ("Orange", re.compile(r"\borange\b|skin[- ]contact|macerat|amber|ramato", re.I)),
    ("Rosé", re.compile(r"\bros[eé]s?\b|\brosato\b|\brosado\b|\bpink\b", re.I)),
    ("White", re.compile(r"\bwhites?\b|\bblancs?\b|\bbianc[oh]i?\b|\bblanco\b", re.I)),
    ("Red", re.compile(r"\breds?\b|\brouges?\b|\bross[oi]\b|\btinto\b", re.I)),
]


def sec_of(s: str) -> str | None:
    hits = [name for name, rx in SEC_EXTRA if rx.search(s)]
    if "Rosé" in hits and ("White" in hits or "Red" in hits) and not re.search(r"(?i)sparkl|champagne|bubbl", s):
        return "White" if "White" in hits else "Red"
    for name, rx in SEC_EXTRA:
        if rx.search(s):
            return name
    return _section_of(s)


def _tidy(s: str | None) -> str:
    s = re.sub(r"(?:\s*\.){2,}", " ", s or "")
    s = re.sub(r"\s+([,;:])", r"\1", s)
    s = s.replace("“", '"').replace("”", '"').replace("‘‘", '"').replace("’’", '"')
    if s.count('"') % 2:
        s = s.replace('"', "")
    s = re.sub(r'"\s*"', " ", s)
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*/]+|[\s,;:–—\-|·•*/]+$", "", s))


def vint(s: str) -> tuple[str, int | None]:
    """Remove the vintage (2019, '19, NV) from s: (rest, vintage)."""
    m = re.search(rf"(?<![\w/]){YEAR}(?:/(?:{YEAR}|\d{{2}}))?(?![\w/])", s)
    if m:
        return _tidy(s[:m.start()] + " " + s[m.end():]), int(m.group(0)[:4])
    m = re.search(r"(?<!\w)[‘'’]\s?(\d{2})(?!\w)", s)
    if m:
        y = int(m.group(1))
        return _tidy(s[:m.start()] + " " + s[m.end():]), (2000 + y if y < 40 else 1900 + y)
    m = re.search(r"(?<!\w)(?:N\.?V\.?|MV)(?!\w)", s, re.I)
    if m:
        return _tidy(s[:m.start()] + " " + s[m.end():]), None
    return _tidy(s), None


PRICE_END = re.compile(r"(?:\$\s?|…|\.{2,}\s?)?(\d{1,4}(?:,\d{3})?(?:\.\d{2})?)\s*$")


def tail_price(s: str) -> tuple[str, float | None]:
    """'Name ..... $85' -> ('Name', 85.0)."""
    s2 = s.rstrip(" .\t*")
    m = PRICE_END.search(s2)
    if not m:
        return s, None
    tok = m.group(1)
    if re.fullmatch(YEAR, tok) and "$" not in m.group(0):
        return s, None
    head = s2[:m.start()]
    if head and head[-1:].isalnum() and not re.match(r"[$….]", m.group(0)) and not re.search(r"\s$", head):
        return s, None
    return head.rstrip(" .\t·…-–|$"), float(tok.replace(",", ""))


def mkrow(vid: str, section: str, wine: str, producer: str | None, price: float | None, vintage: int | None,
          raw: str, grapes: str | None = None, fmt: int = 750, region: str | None = None) -> WineRow:
    wine, producer = _tidy(wine), (_tidy(producer) or None) if producer else None
    flags = [] if producer else ["producer_missing"]
    if price is None:
        flags.append("price_missing")
    return WineRow(venue_id=vid, section=section or "", wine=wine, producer=producer, vintage=vintage,
                   format_ml=fmt, price_bottle=price, region=region, grapes=(_tidy(grapes) or None) if grapes else None,
                   raw=clean_space(raw)[:400], flags=flags)


def _drive(vid: str, lines: list[str], parse, *, header=None, skip_extra: str | None = None, noskip: str | None = None,
           min_price: float = 20, start: str | None = None, stop: str | None = None, maxhdr: int = 45,
           section0: str = "?", keep_large: bool = False, nameskip: str | None = None) -> list[WineRow]:
    """Walk the lines: headers set the section (or a skipped section), other lines go to parse(line, section),
    which returns a dict (wine, producer, vintage, price, grapes, fmt) or None."""
    rows: list[WineRow] = []
    section, skip = section0, False
    started = start is None
    skx = re.compile(skip_extra, re.I) if skip_extra else None
    nsx = re.compile(noskip, re.I) if noskip else None
    nmx = re.compile(nameskip, re.I) if nameskip else None
    for raw_line in lines:
        s = clean_space(raw_line.replace("\t", " ").replace("\xa0", " "))
        if not s:
            continue
        if not started:
            started = bool(re.search(start, s, re.I))
            if not started:
                continue
        if stop and re.search(stop, s, re.I):
            break
        h = header(s) if header else _default_header(s, maxhdr)
        if h:
            packed = h.replace(" ", "") if re.search(r"\b\w \w \w\b", h) else h
            sk = bool(SKIP_RX.search(h) or SKIP_RX.search(packed) or skx and (skx.search(h) or skx.search(packed)))
            if keep_large and re.search(r"magnum|large format|big bottles", h, re.I) and not re.search(r"glass", h, re.I):
                sk = False
            if nsx and nsx.search(h):
                sk = False
            sec = sec_of(h) or sec_of(packed)
            if sk:
                skip = True
                if sec:
                    section = sec
            elif sec:
                section, skip = sec, False
            elif re.search(r"(?i)bottle|wine list|reserve|cellar", h):
                skip = False
            continue
        if skip:
            continue
        r = parse(raw_line.replace("\t", "   ").replace("\xa0", " ").rstrip(), section)
        if not r:
            continue
        if isinstance(r, dict):
            r = [r]
        for d in r:
            price = d.get("price")
            if price is not None and price < min_price:
                continue
            wine = _tidy(d.get("wine"))
            if not wine or len(wine) < 2:
                continue
            fmt = d.get("fmt") or 750
            if fmt != 750 and not (keep_large and fmt > 750):
                continue
            full = s + " " + wine
            if re.search(r"(?i)\b(?:magnum|1\.5\s?l(?:iter)?|1500\s?ml|jeroboam|double magnum|3\s?l)\b", full):
                if not keep_large:
                    continue
                fmt = 3000 if re.search(r"(?i)jeroboam|double magnum|\b3\s?l\b", full) else 1500
            if re.search(r"(?i)\b(?:375\s?ml|37\.5\s?cl|500\s?ml|50\s?cl|half[- ]bottle|1/2 bottle|halves)\b", full):
                continue
            if nmx and nmx.search(full):
                continue
            if re.search(r"(?i)\b(?:cider|cidre|sidra|perry|sake|makgeolli|kombucha|non[- ]?alc|alcohol[- ]free|beer|ale)\b", wine + " " + (d.get("grapes") or "")):
                continue
            sec = d.get("section") or section
            if sec in ("White", "Red", "?") and re.search(r"(?i)\bros[eé]\b|\brosado\b|\brosato\b", wine) and \
                    not re.search(r"(?i)champagne|brut|sparkling|cr[eé]mant|cava\b|p[eé]t", wine):
                sec = "Rosé"
            rows.append(mkrow(vid, sec, wine, d.get("producer"), price, d.get("vintage"), d.get("raw") or s,
                              d.get("grapes"), fmt, d.get("region")))
    return _dedupe(rows)


def _default_header(s: str, maxhdr: int = 45) -> str | None:
    if len(s) > maxhdr or re.search(r"\d{2,}", s) and not re.search(r"(?i)\b(?:375|500|1\.5)\s?(?:ml|l)\b", s):
        return None
    if sec_of(s) or SKIP_RX.search(s) or SKIP_RX.search(s.replace(" ", "")) or re.search(r"(?i)\bbottles?\b|wine list", s):
        return s
    return None


# --------------------------------------------------------------------------------------------------
# text sources
# --------------------------------------------------------------------------------------------------

def _lines(raw: bytes, layout="raw") -> list[str]:
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", _pdf_text(raw, layout)).splitlines()


def _cols(raw: bytes, splits=(0.5,), layout=True, pages=None, top: float = 0, bottom: float = 0) -> list[str]:
    """Two/three-column pages: pdftotext on each column (crop box) in reading order."""
    import io
    import pdfplumber
    out: list[str] = []
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        dims = [(p.width, p.height) for p in pdf.pages]
    for i, (w, h) in enumerate(dims, start=1):
        if pages and i not in pages:
            continue
        xs = [0.0] + [w * f for f in splits] + [w]
        for a, b in zip(xs, xs[1:]):
            t = _pdf_text(raw, layout, i, i, (a, top, b - a, h - top - bottom))
            out += re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", t).splitlines()
    return out


def _words_lines(raw: bytes, x0: float = 0, x1: float | None = None, ytol: float = 3) -> list[str]:
    """pdfplumber words grouped into lines (used when pdftotext breaks lines oddly)."""
    import io
    import pdfplumber
    out: list[str] = []
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        for p in pdf.pages:
            ws = [w for w in p.extract_words(keep_blank_chars=True, use_text_flow=False, x_tolerance=1.5)
                  if w["x0"] >= x0 and (x1 is None or w["x1"] <= x1)]
            ws.sort(key=lambda w: (round(w["top"]), w["x0"]))
            line, cur = [], None
            for w in ws:
                if cur is None or abs(w["top"] - cur) > ytol:
                    if line:
                        out.append(" ".join(x["text"] for x in sorted(line, key=lambda w: w["x0"])))
                    line, cur = [w], w["top"]
                else:
                    line.append(w)
            if line:
                out.append(" ".join(x["text"] for x in sorted(line, key=lambda w: w["x0"])))
    return out


def _q(s: str) -> str:
    """Uniform quotes: “x,” / ‘‘x’’ / ”x,” -> "x"."""
    s = re.sub(r"[“”]|‘‘|’’|''|``", '"', s)
    return re.sub(r',\s*"', '"', s.replace(',"', '"')) if False else s


def _quoted(s: str) -> tuple[str, str | None]:
    """Pull the first quoted cuvée out of s: (rest, cuvée)."""
    s = _q(s)
    m = re.search(r'"\s*([^"]+?)[\s,]*"', s)
    if not m:
        m = re.search(r"(?:(?<=\s)|^)[‘']([^‘’']{2,}?)[\s,]*[’'](?=[\s,]|$)", s)
    if not m:
        return s, None
    return (s[:m.start()] + ", " + s[m.end():]).strip(), m.group(1).strip(" ,")


def _commas(s: str) -> list[str]:
    return [p.strip(" ,.") for p in re.split(r",", s) if p.strip(" ,.")]


# ==================================================================================================
# 1839 Maison Premiere: 'BIN Appellation, Producer, “Cuvée,” 2023  $55' (bins give the colour)
# ==================================================================================================
def _mp_section(b: int) -> str:
    return ("White" if b < 280 else "Orange" if b < 300 else "Rosé" if b < 320 else "Sparkling" if b < 340 else
            "Sparkling Rosé" if b < 350 else "Champagne" if b < 400 else "Red")


def b29_1839_maison_premiere_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows = []
    for s in _lines(raw, True):
        m = re.match(r"^\s*(\d{3})\s+(.+?)\s+\$\s?(\d[\d,]*)\s*$", s)
        if not m:
            continue
        b, body, price = int(m.group(1)), m.group(2), float(m.group(3).replace(",", ""))
        body = re.sub(r"\(([^)]*)\)", " ", body)
        body, y = vint(body)
        rest, cuv = _quoted(body)
        parts = _commas(rest)
        sec = _mp_section(b)
        if not parts:
            continue
        if b >= 320 and b < 400 or len(parts) == 1:
            prod, wparts = parts[0], parts[1:]
        else:
            prod, wparts = parts[1], [parts[0]] + parts[2:]
        if b >= 320 and b < 400:
            wine = " ".join(([f'"{cuv}"'] if cuv else []) + wparts)
        else:
            wine = " ".join(wparts[:1] + ([f'"{cuv}"'] if cuv else []) + wparts[1:])
        if not wine:
            wine, prod = prod, (prod if re.match(r"(?i)ch[aâ]teau|clos|domaine", prod) else None)
        rows.append(mkrow(vid, sec, wine, prod, price, y, s))
    return _dedupe(rows)


REGION_IMPORTERS["b29_1839_maison_premiere_pdf"] = b29_1839_maison_premiere_pdf


import unicodedata  # noqa: E402


def _n(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower().replace("’", "'")


GRAPES = """
agiorgitiko aglianico albarino alvarinho albillo aleatico aligote altesse arinto arneis assyrtiko auxerrois baga
baladi barbera blaufrankisch blaufrankish blauburgunder bobal bonarda brachetto cab franc cabernet franc cabernet sauvignon
cabernet caladoc canaiolo cannonau carignan carignan noir carignane carinena carinyena carinyena blanc caranyena carricante
castelao catarratto cesanese chambourcin chardonnay chasselas chenin blanc chenin cinsault cinsaut clairette
coda di volpe colombard concord cortese corvina counoise croatina diamond dolcetto domina dornfelder fer servadou
falanghina fiano frappato freisa friulano furmint gamay garganega garnacha garnatxa garnacha blanca garnatxa negra grenache
grenache noir grenache blanc gewurztraminer gewurtztraminer glera godello graciano grechetto greco grignolino grillo
grolleau gringet gruner veltliner gruner jacquere kadarka kekfrankos kerner kyoho lagrein lambrusco listan malbec
malvasia mantonico marsanne marzemino mataro mauzac melon melon de bourgogne mencia merlot merwah molinara mondeuse
monastrell montepulciano moschofilero mourvedre muller-thurgau muller thurgau muscadet muscat muscatel muscat d'alexandrie
muscat d'alexandire nebbiolo negroamaro nerello mascalese nerello nero d'avola nero mascalese niagra niagara nosiola
palomino pansa blanca parellada pecorino petit manseng petit verdot petite sirah picpoul pigato pineau d'aunis pinot
pinot noir pinot gris pinot grigio pinot blanc pinot bianco pinot meunier meunier pinotage poulsard primitivo prie blanc
prokupac refosco rkatsiteli ribolla gialla ribolla riesling romorantin rotburger roussanne sagrantino sangiovese saperavi
sauvignon blanc sauvignon savagnin scheurebe schiava semillon steuben sumoll syrah shiraz sylvaner silvaner tannat
tempranillo teroldego timorasso tinta touriga nacional trebbiano trebbiano spoletino trollinger trousseau turbiana
valdiguie verdejo verdeca verdecca verdicchio vermentino vernaccia vernatxa vespaiolo vidal viognier viura vitovska
xarel-lo xarel.lo xarello xinomavro zibibbo zibbibo zinfandel zweigelt souvignier gris souvignier valvin muscat
spatburgunder hamdani-jandali hamdani mtsvane kisi chinuri tsolikouri aidani limniona mavrodaphne vidiano
indigenous varietals field blend red blend white blend blend plavac mali sciaccerellu nielluccio negrette duras
mollar mazuelo listan negro listan prieto baco noir marquette la crescent frontenac seyval cayuga
""".split("\n")
# the list above is space separated: rebuild multiword names from a curated set
_MULTI = ["cab franc", "cabernet franc", "cabernet sauvignon", "carignan noir", "carinyena blanc", "chenin blanc",
          "coda di volpe", "fer servadou", "garnacha blanca", "garnatxa negra", "garnacha negre", "grenache noir",
          "grenache blanc", "gruner veltliner", "melon de bourgogne", "muller thurgau", "muscat d'alexandrie",
          "muscat d'alexandire", "nerello mascalese", "nero d'avola", "nero mascalese", "pansa blanca", "petit manseng",
          "petit verdot", "petite sirah", "pineau d'aunis", "pinot noir", "pinot gris", "pinot grigio", "pinot blanc",
          "pinot bianco", "pinot meunier", "prie blanc", "ribolla gialla", "sauvignon blanc", "touriga nacional",
          "trebbiano spoletino", "souvignier gris", "valvin muscat", "indigenous varietals", "field blend", "red blend",
          "white blend", "plavac mali", "listan negro", "listan prieto", "baco noir", "la crescent", "muscatel graudo",
          "zibibbo secco", "muscat a petit grains", "blauer wildbacher", "blauer portugieser", "chenin blanc"]
_SINGLE = set(" ".join(GRAPES).split()) - {"di", "de", "d'avola", "blanc", "noir", "gris", "blanca", "negra", "nacional",
                                            "secco", "varietals", "blend", "field", "red", "white", "la", "mali"}
GRAPE_NAMES = sorted(set(_MULTI) | _SINGLE, key=lambda g: -len(g.split()))


def grape_at(words: list[str], i: int) -> int:
    """Number of words of a grape name starting at words[i] (0 if none)."""
    for g in GRAPE_NAMES:
        gw = g.split()
        seg = [_n(w).strip("+,()") for w in words[i:i + len(gw)]]
        if seg == gw:
            return len(gw)
    return 0


def split_prod_grape(text: str) -> tuple[str, str | None]:
    """'Agricola Kalma Nero d’Avola+' -> ('Agricola Kalma', 'Nero d’Avola+')."""
    words = text.split()
    for i in range(1, len(words)):
        if grape_at(words, i):
            return " ".join(words[:i]), " ".join(words[i:])
    return text, None


# ==================================================================================================
# 1840 Lise & Vito: 'Producer Grape+ ‘Cuvée’ Style - 2025 - Region, FR  $85'
# ==================================================================================================
def _pgc(head: str) -> tuple[str, str | None, str | None]:
    """'Producer Grape+ ‘Cuvée’ Style' -> (wine, producer, grapes)."""
    head = re.sub(r"\+(?=\w)", "+ ", head)
    m = re.search(r"\s[‘'’`]", " " + head)
    pre, post = (head[:m.start() - 1], head[m.start():]) if m else (head, "")
    prod, grape = split_prod_grape(pre.strip())
    post = _tidy(post)
    mq = re.match(r"^[‘'’`](.+?)(?:[’'`](?=\s|$)|$)(.*)$", post)
    if mq:
        post = _tidy(f'"{mq.group(1).strip()}" {mq.group(2)}')
    g = grape.replace("+", "").strip() if grape else None
    wine = _tidy(f"{g or ''} {post}") if post else (g or prod)
    return wine, prod if grape or post else None, grape


def b29_1840_lise_vito_pdf(vid: str, raw: bytes) -> list[WineRow]:
    def parse(s, sec):
        body, price = tail_price(s)
        if price is None:
            return None
        mag = bool(re.search(r"(?i)magnum", body))
        body = re.sub(r"(?i)\s*magnum!?", "", body)
        parts = [p.strip() for p in re.split(r"\s*-\s*(?=\d{4}\b|NV\b|[A-Z][\w .’'’]+,\s*[A-Z]{2,3}\b|Orange\b|Rouge\b)|(?<=\d{4})\s*-\s*|(?<=NV)\s*-\s*|-(?=\d{4}-)", body) if p.strip()]
        head = parts[0]
        _, y = vint(" ".join(parts[1:]))
        head, y2 = vint(head) if y is None else (head, y)
        wine, prod, grape = _pgc(head)
        return dict(wine=wine, producer=prod, vintage=y or y2, price=price, grapes=(grape or "").replace("+", " blend").strip() or None,
                    fmt=1500 if mag else 750, section="Magnums" if mag else None)
    return _drive(vid, _lines(raw, True), parse, keep_large=True, min_price=30)


REGION_IMPORTERS["b29_1840_lise_vito_pdf"] = b29_1840_lise_vito_pdf


GRAPE_TAIL = re.compile(r"(?:\s|^)((?:[a-zà-ÿ][\w’'.\-àâçéèêëîïôûùüÿñæœ]*|&|/|\d+%)(?:[\s,/&+]+(?:[a-zà-ÿ][\w’'.\-àâçéèêëîïôûùüÿñæœ]*|\d+%))*)\s*$")


def grape_tail(s: str) -> tuple[str, str | None]:
    """'Lieu-Dit "Im Schloss" riesling, pinot gris' -> ('Lieu-Dit "Im Schloss"', 'riesling, pinot gris')."""
    m = GRAPE_TAIL.search(s)
    if not m or m.start() == 0 and not s[:1].islower():
        return s, None
    g = m.group(1)
    toks = re.split(r"[\s,/&+]+", g)
    if not any(_n(t) in _SINGLE or _n(t) in {"blend", "sav.", "field", "indigenous"} for t in toks):
        return s, None
    return s[:m.start()].rstrip(" ,-–"), g.strip(" ,")


# ==================================================================================================
# 1837 Le Crocodile: 'A10 NV Producer, Wine 2022 - Region, FR grapes  $108'
# ==================================================================================================
def b29_1837_le_crocodile_pdf(vid: str, raw: bytes) -> list[WineRow]:
    def parse(s, sec):
        m = re.match(r"^\s*\\?[A-Z]{1,2}\d{1,2}\s+(.+?)\s*\$\s?(\d[\d,]*)\s*$", s)
        if not m:
            return None
        body, price = m.group(1), float(m.group(2).replace(",", ""))
        if re.search(r"(?i)half bottle|375", body):
            return None
        fmt = 3000 if re.search(r"(?i)jeroboam|\(3l\)", body) else 1500 if re.search(r"(?i)magnum", body) else 750
        body = re.sub(r"\s*\|\s*(?:Magnum|Jeroboam).*$", "", body, flags=re.I)
        y = None
        mh = re.match(rf"^(NV|{YEAR})\s+", body)
        if mh:
            y = int(mh.group(1)) if mh.group(1) != "NV" else None
            body = body[mh.end():]
        prod, _, rest = body.partition(",")
        my = re.search(rf"(?<!\w)(NV|{YEAR})(?!\w)", rest)
        grapes = None
        if my:
            y = y or (int(my.group(1)) if my.group(1) != "NV" else None)
            wine, tail = rest[:my.start()], rest[my.end():]
            tail = re.sub(r"^\s*-\s*[^,]+,\s*[A-Z]{2,3}\b", "", tail)
            _, grapes = grape_tail(tail) if tail.strip() else ("", None)
            grapes = grapes or (tail.strip(" -") if tail.strip(" -") and tail.strip()[:1].islower() else None)
        else:
            rest = re.sub(r"\s*-\s*[^,]+,\s*[A-Z]{2,3}\b", "", rest)
            wine, grapes = grape_tail(rest)
        wine = re.sub(r"\(still wine\)", "", wine)
        return dict(wine=wine, producer=prod, vintage=y, price=price, grapes=grapes, fmt=fmt)
    return _drive(vid, _lines(raw, True), parse, keep_large=True, maxhdr=60,
                  header=lambda s: s if not re.match(r"^\\?[A-Z]{1,2}\d", s) and len(s) < 80 and not re.search(r"\$|\d{2}/\d{2}/", s) else None)


REGION_IMPORTERS["b29_1837_le_crocodile_pdf"] = b29_1837_le_crocodile_pdf


from .region_b04 import COUNTRIES as _B04_COUNTRIES, REGIONS as _B04_REGIONS  # noqa: E402

GEO_EXTRA = {
    "new york", "ny", "finger lakes", "long island", "hudson valley", "virginia", "quebec", "canada", "california", "ca",
    "oregon", "or", "washington", "wa", "sierra foothills", "santa cruz", "santa lucia", "luxumbourg", "luxembourg",
    "tenerife", "canary islands", "lower austria", "styria", "eger", "tokaj", "catalunya", "penedes", "mosel", "rheingau",
    "tuscany", "umbria", "sicily", "liguria", "trentino", "abruzzo", "piedmont", "veneto", "campania", "puglia", "marche",
    "lazio", "sardinia", "friuli", "friuli venezia giulia", "fruili venezia", "emilia-romagna", "emilia romagna", "emilia - romagna",
    "lombardy", "alto adige", "valle d'aosta", "val d'aosta", "beaujolais", "burgundy", "loire", "loire valley",
    "rhone", "rhône", "savoie", "jura", "alsace", "champagne", "languedoc", "languedoc roussillon", "provence",
    "bordeaux", "south africa", "swartland", "australia", "yarra valley", "new zealand", "spain", "france", "italy",
    "germany", "austria", "portugal", "greece", "hungary", "slovenia", "georgia", "usa", "us", "fr", "it", "es", "de",
    "at", "pt", "gr", "petaluma gap", "sonoma coast", "sonoma", "napa", "napa valley", "eola amity hills", "columbia gorge",
    "willamette valley", "paso robles", "central coast", "santa barbara", "mendocino", "anderson valley", "chile", "argentina",
    "mendoza", "lebanon", "israel", "japan", "mexico", "uruguay", "slovakia", "czech republic", "croatia", "serbia",
    "corsica", "etna", "sicilia", "piemonte", "toscana", "galicia", "rioja", "basque country", "basque region",
    "côtes catalanes", "cotes catalanes", "southwest france", "south west france", "kamptal", "wachau", "burgenland",
    "pfalz", "rheinhessen", "nahe", "franken", "franconia", "baden", "wurttemberg", "württemberg", "santorini", "crete",
    "macedonia", "naoussa", "nemea", "peloponnese", "douro", "dao", "alentejo", "lisboa", "vinho verde", "madeira",
}
GEO = {_n(x) for x in GEO_EXTRA} | set(_B04_COUNTRIES) | set(_B04_REGIONS)


def drop_geo(parts: list[str], keep: int = 0) -> list[str]:
    parts = list(parts)
    while len(parts) > keep and _n(parts[-1]).strip(" .") in GEO:
        parts.pop()
    return parts


def title(s: str) -> str:
    """Lower/upper-case text from a list -> Title Case (keeps particles small)."""
    if not s:
        return s
    if s != s.lower() and s != s.upper():
        return s
    out = re.sub(r"(?<![\w’'])([a-zà-ÿ])", lambda m: m.group(1).upper(), s.lower())
    out = re.sub(r"\b(De|Du|Des|Di|Del|Della|Dei|Da|La|Le|Les|Et|En|Sur|Lès|Y|E|Von|Vom|Und|Of|The|And|Am|Im|Aux|D|L)\b",
                 lambda m: m.group(1).lower(), out)
    out = re.sub(r"\b([dl])['’](\w)", lambda m: m.group(1) + "’" + m.group(2).upper(), out)
    out = re.sub(r"\b(1Er|2Nd|1St)\b", lambda m: m.group(1).lower(), out)
    out = re.sub(r"(?<=\w)['’]S\b", "’s", out)
    return out[:1].upper() + out[1:]


# ==================================================================================================
# 1846 Rolo's: 'GRAPE, producer, “cuvée”, appellation, region, country, '23 ..... 85'
# ==================================================================================================
def _unkern_l(s: str) -> str:
    s = re.sub(r"(?<=[A-ZÀ-Ý]L) (?=A[A-ZÀ-Ý]*\b)", "", s)
    return re.sub(r"\bf (?=[a-z])", "f", s)


def b29_1846_rolos_pdf(vid: str, raw: bytes) -> list[WineRow]:
    def parse(s, sec):
        s = _unkern_l(s)
        body, price = tail_price(s)
        if price is None:
            return None
        body, y = vint(body)
        rest, cuv = _quoted(body)
        parts = _commas(rest)
        if len(parts) < 2:
            return None
        grape, prod = parts[0], parts[1]
        mid = drop_geo(parts[2:])
        wine = " ".join([title(grape)] + [title(p) for p in mid] + ([f'"{title(cuv)}"'] if cuv else []))
        g = title(grape) if any(_n(t) in _SINGLE for t in re.split(r"[\s/]+", grape)) else None
        return dict(wine=wine, producer=title(prod), vintage=y, price=price, grapes=g)
    return _drive(vid, _lines(raw, True), parse)


REGION_IMPORTERS["b29_1846_rolos_pdf"] = b29_1846_rolos_pdf


# ==================================================================================================
# 1847 RW Prime: 'PRODUCER, WINE | Region, Country | 2014    $glass   $bottle'
# ==================================================================================================
def b29_1847_rw_prime_pdf(vid: str, raw: bytes) -> list[WineRow]:
    def parse(s, sec):
        m = re.match(r"^(.+?)\s+(?:\$\d+\s+)?\$(\d[\d,]*)\s*$", s)
        if not m or "|" not in m.group(1):
            return None
        body, price = m.group(1), float(m.group(2).replace(",", ""))
        if re.search(r"1/2 bottle|half", body, re.I):
            return None
        fmt = 1500 if re.search(r"(?i)magnum", body) else 750
        body = re.sub(r"\*?\s*magnum\s*\*?", " ", body, flags=re.I)
        segs = [x.strip() for x in body.split("|")]
        name, y = vint(" ".join(segs[:1] + [x for x in segs[2:]]))
        y = y if y else vint(segs[1])[1] if len(segs) > 1 else None
        prod, sep, wine = name.partition(",")
        if not sep:
            return dict(wine=title(name), producer=None, vintage=y, price=price, fmt=fmt)
        prod, q = _quoted(prod)
        wine = (f'"{title(q)}" ' if q else "") + title(_q(wine).strip(" ,"))
        return dict(wine=wine, producer=title(prod.strip(" ,")), vintage=y, price=price, fmt=fmt)
    def header(s):
        if "|" in s or "$" in s or len(s) > 60:
            return None
        s = re.sub(r"(?i)\s+glass\s+bottle\s*$", "", s)
        return s.replace(" ", "") if re.search(r"\b\w \w \w\b", s) else s
    return _drive(vid, _lines(raw, True), parse, keep_large=True, header=header)


REGION_IMPORTERS["b29_1847_rw_prime_pdf"] = b29_1847_rw_prime_pdf


# ==================================================================================================
# 1848 Traif: two columns of 'grape*   producer, 'cuvée,' region, '22   …56' (.15/gl = glass only)
# ==================================================================================================
def b29_1848_traif_pdf(vid: str, raw: bytes) -> list[WineRow]:
    def parse(s, sec):
        f = re.split(r"\s{2,}", s.strip())
        if len(f) < 3 or not re.match(r"^(?:…|\.\.\.)\d+$", f[-1]):
            return None
        price = float(f[-1].strip("….").strip())
        grape, desc = f[0].strip(" *"), " ".join(f[1:-1])
        desc, y = vint(desc)
        m = re.search(r"(?:(?<=\s)|^)'(.+?),?'(?=[\s,]|$)", desc)
        cuv = m.group(1).strip(" ,") if m else None
        rest = desc[:m.start()] + desc[m.end():] if m else desc
        parts = _commas(rest)
        prod = parts[0] if parts else None
        mid = drop_geo(parts[1:])
        wine = " ".join([title(grape)] + ([f'"{title(cuv)}"'] if cuv else [title(p) for p in mid if not re.search(r"(?i)\bvyd\b", p)]))
        return dict(wine=wine, producer=title(prod) if prod else None, vintage=y, price=price, grapes=title(grape))
    lines = _cols(raw, (0.512,))
    return _drive(vid, lines, parse, header=lambda s: s if s.isupper() and len(s) < 30 else None,
                  skip_extra=r"aperitif")


REGION_IMPORTERS["b29_1848_traif_pdf"] = b29_1848_traif_pdf


DASHES = re.compile(r"\s*[-–]\s+|\s+[-–]\s*|(?<=[’'”\"])\s*[-–]|[-–](?=\s*[‘'“\"])")
HOUSE_RX = re.compile(r"(?i)^(?:ch[aâ]teau|chateau|clos|domaine|dom\.|vieux|ch\.|tenuta|bodegas?|weingut|cantina|maison)\b")


def _dash_parts(s: str) -> list[str]:
    return [p.strip(" ,") for p in DASHES.split(s) if p.strip(" ,")]


def _bin_dash(body: str, champ: bool = False) -> tuple[str, str | None]:
    """'Producer - Wine - Region - Country' (appellation first when the second part is a Château)."""
    parts = drop_geo(_dash_parts(body), keep=2)
    if len(parts) >= 2 and HOUSE_RX.match(parts[1]) and not HOUSE_RX.match(parts[0]):
        parts = [parts[1], parts[0]] + parts[2:]
    if len(parts) == 1:
        return parts[0], parts[0] if HOUSE_RX.match(parts[0]) else None
    return " ".join(parts[1:]), parts[0]


# ==================================================================================================
# 1854 The River Café: 'BIN  Producer - Wine - Region - Country   2022   135'
# ==================================================================================================
def b29_1854_river_cafe_pdf(vid: str, raw: bytes) -> list[WineRow]:
    def header(s):
        if re.match(r"^\s*\d{3,4}\s", s):
            return None
        if re.search(r"\b\w \w \w\b|^R E D|^S A K E", s) and len(s) < 90:
            return re.sub(r"(WINES?|AND)", r" \1 ", s.replace(" ", ""))
        if re.search(r"(?i)^large format|^\.?375 ?ml|^half bottle|massandra|^port\b|^madeira\b|by the glass", s):
            return s
        return None

    house = [None]

    def parse(s, sec):
        if not re.search(r"\d", s) and re.match(r"^\s{10,}\S", s) and (HOUSE_RX.match(s.strip()) or re.search(r"(?i)opus one|dominus|estate", s)):
            house[0] = s.strip()
            return None
        if re.match(r"^\s*(?:\d{4}\s+)?[A-Z]", s) and not re.match(r"^\s{4,}\d{4}", s) and re.match(r"^\s*\d{4}", s):
            house[0] = None
        m = re.match(r"^\s*(\d{4})\s+(.+?)\s{2,}(?:(NV|{Y})\s+)?(\d{1,3}(?:,\d{3})*)\s*$".replace("{Y}", YEAR), s)
        if not m:
            return None
        body, price = m.group(2).strip(), float(m.group(4).replace(",", ""))
        y = int(m.group(3)) if m.group(3) and m.group(3) != "NV" else None
        fmt = 1500 if re.search(r"(?i)\b1\.5 ?l\b|magnum", body) else 3000 if re.search(r"(?i)\b3 ?l\b", body) else 750
        if fmt != 750:
            return None
        body = _q(body)
        if house[0] and re.match(r"^\s{4,}\d{4}", s):
            return dict(wine=" ".join(drop_geo(_dash_parts(body), keep=1)), producer=house[0], vintage=y, price=price)
        wine, prod = _bin_dash(body)
        if not prod and re.search(r"\s[‘'\"]", wine):
            prod, wine = re.split(r"\s(?=[‘'\"])", wine, maxsplit=1)
        return dict(wine=wine.replace("'", "’") if wine.count("'") % 2 else wine, producer=prod, vintage=y, price=price)
    return _drive(vid, _lines(raw, True), parse, header=header, start=r"H A L F", skip_extra=r"half|halfbottle|large ?format|^\.?375")


REGION_IMPORTERS["b29_1854_river_cafe_pdf"] = b29_1854_river_cafe_pdf


# ==================================================================================================
# two-line entries: 'Producer, Wine   [price]' + 'Region, 2022 Grapes   [price]' (Gage & Tollner)
# ==================================================================================================
DETAIL_RX = re.compile(rf"^(?P<reg>.*?)[,\s]*(?<![\w])(?P<y>NV|{YEAR})(?![\w])[,\s]*(?P<gr>.*)$")


def _pairs(vid: str, lines: list[str], *, colour, start: str | None = None, stop: str | None = None,
           min_price: float = 30) -> list[WineRow]:
    rows, pending, section, skip = [], None, "?", False
    started = start is None
    for raw_line in lines:
        s = clean_space(raw_line)
        if not s:
            continue
        if not started:
            started = bool(re.search(start, s))
            continue
        if stop and re.search(stop, s):
            break
        c = colour(s)
        if c is not None:
            section, skip = c
            pending = None
            continue
        body, price = tail_price(s)
        body = body.strip()
        if price is not None and price < min_price:
            price = None
        d = DETAIL_RX.match(body)
        if pending and d and not re.search(r"(?i)^[^,]*,\s*(?:brut|extra)", body):
            name, p1 = pending
            pending = None
            pr = p1 or price
            if skip or not pr:
                continue
            reg, y, gr = d.group("reg").strip(" ,"), d.group("y"), d.group("gr").strip(" ,")
            gr = re.sub(r"\s*\((?:orange|ros[eé]|red|white)\)\s*$", "", gr, flags=re.I)
            fmt = 1000 if re.search(r"\b1L\b", gr) else 750
            gr = re.sub(r"\s*\b1L\b", "", gr)
            name, cuv = _quoted(name)
            prod, sep, wine = name.partition(",")
            if not sep:
                r0 = reg.split(",")[0].strip()
                prod, wine = name, (r0 if r0 and _n(r0) not in GEO and len(reg.split(",")) == 1 else gr or r0)
            if cuv:
                wine = f'{wine.strip(" ,")} "{cuv}"'.strip()
            if re.search(r"(?i)magnum|1\.5l|half bottle|375", name + gr):
                continue
            rows.append(mkrow(vid, section, wine, prod.strip(" ,"), pr, int(y) if y != "NV" else None,
                              f"{name} | {s}", gr or None, fmt, reg or None))
            continue
        pending = (body, price)
    return _dedupe(rows)


def _gage_colour(s: str):
    if re.search(r"\d", s) or len(s) > 30 or s != s.upper():
        return None
    if re.fullmatch(r"CHAMPAGNE|SPARKLING(?: WHITE)?", s):
        return ("Sparkling", False)
    if re.fullmatch(r"SPARKLING ROS[EÉ]", s):
        return ("Sparkling Rosé", False)
    if re.fullmatch(r"WHITES?", s):
        return ("White", False)
    if re.fullmatch(r"REDS?", s):
        return ("Red", False)
    if re.fullmatch(r"ROS[EÉ]", s):
        return ("Rosé", False)
    if re.fullmatch(r"SKIN CONTACT|ORANGE", s):
        return ("Orange", False)
    return None


def b29_1855_gage_tollner_pdf(vid: str, raw: bytes) -> list[WineRow]:
    return _pairs(vid, _lines(raw, True), colour=_gage_colour, start=r"^BY THE BOTTLE$", stop=r"^SPIRITS$")


REGION_IMPORTERS["b29_1855_gage_tollner_pdf"] = b29_1855_gage_tollner_pdf


# ==================================================================================================
# 1856 Fausto: 'WINE NAME "CUVÉE"' + 'Producer 2023, Region IT .  .  . 86'
# ==================================================================================================
def b29_1856_fausto_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows, name, section, skip, started = [], None, "?", False, False
    for raw_line in _lines(raw, True):
        s = clean_space(raw_line)
        if not s:
            continue
        if not started:
            started = s.startswith("Wine by the Bottle")
            continue
        if re.match(r"(?i)^(?:sparkling|white|orange|ros[eé]|rosato|red)$", s):
            section, skip, name = sec_of(s) or s, False, None
            continue
        if re.match(r"(?i)^dessert|^amari|^grappa|^vermouth", s):
            break
        m = re.match(rf"^(.+?)\s+(NV|{YEAR})\s*,\s*(.+?)\s+[A-Z]{{2,3}}\b[\s.`]*(\d+)?\s*$", s)
        if m and name:
            prod, y, reg, price = m.group(1), m.group(2), m.group(3), m.group(4)
            nm = name
            name = None
            if re.search(r"(?i)\(1\.5l\)|magnum|375|half", nm):
                continue
            nm = re.sub(r"\((?:frizzante|lightly chilled)\)", "", nm, flags=re.I)
            rows.append(mkrow(vid, section, title(_q(nm)), prod, float(price) if price else None,
                              int(y) if y != "NV" else None, f"{nm} | {s}", region=reg.strip(" `")))
            continue
        if s.upper() == s or re.match(r"^[A-ZÀ-Ý]", s) and re.search(r"[\"“]", s):
            name = s
    return _dedupe(rows)


REGION_IMPORTERS["b29_1856_fausto_pdf"] = b29_1856_fausto_pdf


APPELL = set("""
saumur muscadet cassis corbieres bourgogne cotes cote savennieres arbois saint-aubin pouilly-fuisse pouilly-fume vdf vin
hautes-cotes chablis montagny chassagne-montrachet meursault puligny-montrachet hermitage crozes-hermitage morey-saint-denis
corton-charlemagne corton batard-montrachet castilla rioja cerasuolo bandol sancerre terre umbria ruche rosso bianco
valpolicella toscana chianti langhe barolo barbaresco montefalco carema etna soave sicilia biancolella montepulciano
gevrey-chambertin chambolle-musigny vosne-romanee nuits-saint-georges volnay pommard beaune savigny-les-beaune
santenay marsannay fixin givry mercurey rully morgon fleurie chiroubles julienas brouilly moulin-a-vent regnie chenas
beaujolais beaujolais-villages cornas saint-joseph cote-rotie condrieu gigondas vacqueyras chateauneuf-du-pape lirac
tavel cahors madiran irouleguy jurancon minervois faugeres fitou collioure banyuls pic bergerac bordeaux pauillac margaux
pomerol saint-emilion pessac-leognan graves sauternes haut-medoc medoc vouvray montlouis chinon bourgueil anjou
touraine cheverny jasnieres menetou-salon quincy reuilly alsace cremant champagne coteaux vin de france igp aoc doc
docg igt brunello vino nobile bolgheri morellino franciacorta trento alto lambrusco gattinara ghemme roero gavi
dogliani taurasi irpinia cirò faro cerasuolo aglianico colli friuli collio carso vitovska ribolla oltrepo valtellina
sforzato lessona bramaterra boca fara priorat montsant ribeira rias bierzo ribera toro jumilla jerez txakoli
getariako mosel rheingau nahe pfalz wachau kamptal kremstal burgenland douro dao bairrada alentejo vinho
patagonia mendoza sonoma napa willamette finger anderson santa central paso russian etichetta
blanc blanco branco rouge tinto rose rosato rosado brut extra nature 1er grand premier cuvee cuvée vieilles reserve
riserva ris. secco frizzante pet-nat petnat ancestral metodo spumante
""".split())


def split_lower(text: str) -> tuple[str, str | None]:
    """'bartoli grillo vignaverde' -> ('grillo vignaverde', 'bartoli'): the producer is what comes before the first
    grape / appellation / style word (or a producer known from other lists)."""
    from .producers import _n as _pn, _table
    words = text.split()
    if len(words) < 2:
        return text, None
    nt = " " + _pn(text) + " "
    best = None
    for k, printed in _table().items():
        if nt.startswith(" " + k + " ") and (best is None or len(k) > len(best)):
            best = k
    if best:
        nk = len(best.split())
        # match the printed words one by one
        i, acc = 0, ""
        while i < len(words) and _pn(acc).split() != best.split():
            acc = (acc + " " + words[i]).strip()
            i += 1
        if 0 < i < len(words):
            return " ".join(words[i:]), " ".join(words[:i])
    for i in range(1, len(words)):
        w = _n(words[i]).strip(",.()’'")
        if grape_at(words, i) or w in APPELL or re.fullmatch(r"(?:saint|st|ste)-.+|.+-(?:montrachet|chambertin|musigny)", w):
            if _n(words[i - 1]) in {"de", "du", "des", "la", "le", "les", "di", "del", "della", "delle", "dei", "degli", "dom.", "domaine", "clos", "chateau", "château", "mas"}:
                continue
            return " ".join(words[i:]), " ".join(words[:i])
    for j, w in enumerate(words[:-1]):
        if _n(w) in {"freres", "frères", "fils", "pere", "père", "family", "estate", "winery", "wines"}:
            return " ".join(words[j + 1:]), " ".join(words[:j + 1])
    k = 2 if _n(words[0]) in {"dom.", "domaine", "chateau", "château", "clos", "maison", "la", "le", "les", "i", "il", "mas",
                             "tenuta", "tenute", "vini", "cascina", "bodegas", "casa", "quinta", "weingut", "cantina", "podere", "cave"} else 1
    parts_ = {"de", "des", "du", "di", "del", "della", "dei", "dell'", "d'", "of", "la", "le", "les"}
    if _n(words[k - 1]) in parts_ and k < len(words):
        k += 1
    while k + 1 < len(words) and _n(words[k]) in parts_:
        k += 2
    return " ".join(words[k:]) or text, " ".join(words[:k])


# ==================================================================================================
# 1857 Popina: lower-case 'producer wine 2023 165' (sections: sparkling, white, rosé, orange, red...)
# ==================================================================================================
def b29_1857_popina_pdf(vid: str, raw: bytes) -> list[WineRow]:
    def parse(s, sec):
        s = re.sub(r"\s*served chilled\s*$|\u200b", "", s.strip())
        if re.search(r"\(3 liters\)|\(1\.5", s):
            return None
        body, price = tail_price(s)
        if price is None:
            return None
        body, y = vint(body)
        wine, prod = split_lower(body)
        return dict(wine=title(wine), producer=title(prod) if prod else None, vintage=y, price=price)
    hdr = lambda s: s if s == s.lower() and not re.search(r"\d", s) and len(s) < 45 else None
    lines = _lines(raw, True)
    i = next(k for k, x in enumerate(lines) if "wine by the glass" in x)
    i = next(k for k in range(i, len(lines)) if lines[k].strip() == "red")
    i = next(k for k in range(i, len(lines)) if lines[k].strip() == "sparkling")
    return _drive(vid, lines[i:], parse, header=hdr, stop=r"^spirits$", skip_extra=r"^magnums")


REGION_IMPORTERS["b29_1857_popina_pdf"] = b29_1857_popina_pdf


# ==================================================================================================
# 1859 Frankies 457: 'Grape–Producer Wine 2021 Region, Country . . . 120'
# ==================================================================================================
def b29_1859_frankies_pdf(vid: str, raw: bytes) -> list[WineRow]:
    def parse(s, sec):
        body, price = tail_price(s)
        if price is None or "–" not in body:
            return None
        grape, _, rest = body.partition("–")
        if re.search(r"(?i)\b1500 ?ml|magnum", rest):
            return None
        m = re.search(rf"(?<!\w)({YEAR}|NV)(?!\w)", rest)
        y = None
        if m:
            y = int(m.group(1)) if m.group(1) != "NV" else None
            rest = rest[:m.start()]
        else:
            rest = re.sub(r"\s+(?:[A-Z][\w'’]+(?: [A-Z][\w'’]+)?),\s*[A-Z][a-z]+\.?\s*$", "", rest.strip())
            rest = re.sub(r"\s+(?:Champagne|Loire Valley|Burgundy|Jura|Alsace)\s*$", "", rest)
        rest = re.sub(r"\s+(?:Champagne)\s*$", "", rest.strip())
        wine, prod = split_lower(rest.strip())
        return dict(wine=wine, producer=prod, vintage=y, price=price, grapes=grape.strip())
    return _drive(vid, _lines(raw, True), parse, header=lambda s: s if len(s) < 45 and not re.search(r"\d|–", s) else None)


REGION_IMPORTERS["b29_1859_frankies_pdf"] = b29_1859_frankies_pdf


def _apq(desc: str, swap_sparkling: bool = False) -> tuple[str, str | None, int | None, str | None]:
    """'Appellation, Producer, “Cuvée,” 2020 (grapes) style' -> (wine, producer, vintage, grapes)."""
    m = re.search(r"\(([^)]*)\)", desc)
    grapes = m.group(1) if m and not re.search(r"\d", m.group(1)) else None
    desc = re.sub(r"\([^)]*\)", " ", desc)
    desc, y = vint(desc)
    rest, cuv = _quoted(desc)
    parts = _commas(rest)
    if not parts:
        return "", None, y, grapes
    if len(parts) == 1:
        return (f'"{cuv}"' if cuv else parts[0]), (parts[0] if cuv else None), y, grapes
    wine = " ".join([parts[0]] + ([f'"{cuv}"'] if cuv else []) + parts[2:])
    return wine, parts[1], y, grapes


# ==================================================================================================
# 1860 Vinegar Hill House: 'Appellation, Producer, "Cuvée," 2020 (grapes)    Region, Country    92'
# ==================================================================================================
def b29_1860_vinegar_hill_pdf(vid: str, raw: bytes) -> list[WineRow]:
    def parse(s, sec):
        f = re.split(r"\s{2,}", s.strip())
        if len(f) < 3 or not re.fullmatch(r"\d{2,4}", f[-1]):
            return None
        desc = " ".join(f[:-2])
        if re.search(r"(?i)makgeolli|cidrerie|\bcider|\(pear\)|\(apple", desc):
            return None
        wine, prod, y, gr = _apq(desc)
        return dict(wine=wine, producer=prod, vintage=y, price=float(f[-1]), grapes=gr, region=f[-2])
    return _drive(vid, _lines(raw, True), parse, header=lambda s: s if re.fullmatch(r"(?i)effervescent|whites?|ros[eé]s?|reds?|orange|skin contact|macerated|sweet|dessert", s) else None)


REGION_IMPORTERS["b29_1860_vinegar_hill_pdf"] = b29_1860_vinegar_hill_pdf


def _is_grapes(seg: str) -> bool:
    toks = [t for t in re.split(r"[\s,/]+", _n(seg).replace(".", " ")) if t and t not in {"etc", "&"}]
    return bool(toks) and sum(1 for t in toks if t in _SINGLE or t in {"blend", "field", "noir", "blanc", "gris", "sardo",
                                                                        "gialla", "mascalese", "cappuccio", "d'avola",
                                                                        "spoletino", "di", "volpe", "coda"}) >= max(1, len(toks) - 1)


# ==================================================================================================
# 1861 Roman's: 'PRODUCER ‘CUVÉE’ | GRAPE | APPELLATION | REGION 2022   95' (two columns, * = skin contact)
# ==================================================================================================
def b29_1861_romans_pdf(vid: str, raw: bytes) -> list[WineRow]:
    def parse(s, sec):
        body, price = tail_price(s.rstrip())
        if price is None or "|" not in body and not re.search(r"\s{3,}", body.strip()):
            return None
        if re.search(r"(?i)375 ?ml|half", body):
            return None
        orange = body.lstrip().startswith("*")
        body = re.sub(r"\(d\.\s*[‘'’]?\d+\)", " ", body.strip(" *"))
        segs = [x.strip() for x in body.split("|")]
        last, y = vint(segs[-1])
        segs[-1] = last
        first = segs[0]
        m = re.search(r"\s[‘’']", " " + first)
        if m:
            prod, wine = first[:m.start() - 1], first[m.start() - 1:]
        elif re.search(r"\s{2,}", first):
            prod, wine = re.split(r"\s{2,}", first, maxsplit=1)
        else:
            wine, prod = split_lower(first)
        wine = re.sub(r"^\s*[‘’']\s*(.+?)\s*[’']", r'"\1"', wine.strip())
        rest = [x for x in segs[1:] if x]
        rest = drop_geo(rest) if rest else rest
        rest = [x for x in rest if _n(x) not in GEO and not re.fullmatch(r"(?i)[a-z\s'’-]+", "") ]
        grapes = [x for x in rest if _is_grapes(x)]
        apps = [x for x in rest if x not in grapes and _n(re.sub(r"\s+\d{4}$", "", x)) not in GEO]
        w = " ".join([title(clean_space(wine))] + [title(a) for a in apps if a]) if wine.strip() else " ".join(title(a) for a in apps) or title(", ".join(grapes))
        return dict(wine=w, producer=title(clean_space(prod)), vintage=y, price=price,
                    grapes=title(", ".join(grapes)) or None, section="Orange" if orange else None)
    lines = _cols(raw, (0.5,))
    def header(s):
        s = re.sub(r"\s*pg\.\s*\d+\s*$", "", s)
        return s if s.isupper() and "|" not in s and len(s) < 40 and not re.search(r"\d{2}", s) else None
    return _drive(vid, lines, parse, stop=r"^SPIRITS", header=header)


REGION_IMPORTERS["b29_1861_romans_pdf"] = b29_1861_romans_pdf


def _join_next(lines: list[str], is_header) -> list[str]:
    """Glue a line ending with a price to the next line when that one has no price (region / vintage line)."""
    out, i = [], 0
    L = [x.rstrip() for x in lines]
    while i < len(L):
        s = L[i]
        if tail_price(s)[1] is not None and i + 1 < len(L) and L[i + 1].strip() and tail_price(L[i + 1])[1] is None \
                and not is_header(clean_space(L[i + 1])):
            out.append(s + " || " + L[i + 1].strip())
            i += 2
            continue
        out.append(s)
        i += 1
    return out


# ==================================================================================================
# 1862 Sailor: 'Producer, ‘Cuvée’, Style, Grape | Grape (disg.)   116' + 'Region, Country 2019'
# ==================================================================================================
def b29_1862_sailor_pdf(vid: str, raw: bytes) -> list[WineRow]:
    hdr = lambda s: s if s.isupper() and len(s) < 40 and not re.search(r"\d", s) else None

    def parse(s, sec):
        a, _, b = s.partition(" || ")
        body, price = tail_price(a)
        if price is None or not b:
            return None
        if re.search(r"(?i)375 ?ml|magnum|1\.5 ?l", body):
            return None
        body = re.sub(r"\(\d{1,2}\.\d{2}\)", "", body)
        _, y = vint(b)
        if y is None:
            body, y = vint(body)
        body = re.sub(r"(?<=\w)’(?=\w)", "\x01", body)
        parts = [p.strip().replace("\x01", "’") for p in re.split(r",\s*(?![^‘’]*’)", body) if p.strip()]
        prod = parts[0]
        rest = parts[1:]
        grapes = [p for p in rest if "|" in p or _is_grapes(p)]
        wparts = [p for p in rest if p not in grapes]
        wine = " ".join(re.sub(r"^[‘']\s*(.+?)\s*[’']$", r'"\1"', p) for p in wparts) or (grapes[-1].replace(" | ", ", ") if grapes else "")
        return dict(wine=wine, producer=prod, vintage=y, price=price, grapes=", ".join(grapes).replace(" | ", ", ") or None,
                    region=b.strip())
    return _drive(vid, _join_next(_lines(raw, True), hdr), parse, header=hdr, start=r"^SPARKLING$")


REGION_IMPORTERS["b29_1862_sailor_pdf"] = b29_1862_sailor_pdf


# ==================================================================================================
# 1863 Theodora: 'Wine, Producer, Region, Country 2023 ....... $98' (wrapped lines end with a comma)
# ==================================================================================================
def b29_1863_theodora_pdf(vid: str, raw: bytes) -> list[WineRow]:
    lines = _lines(raw, True)
    i = next(k for k, x in enumerate(lines) if x.strip() == "Magnums")
    rows, pending, section, skip, fizz = [], "", "?", True, False
    for raw_line in lines[i + 1:]:
        s = clean_space(raw_line.replace("\ufffd", " "))
        if not s:
            continue
        if re.fullmatch(r"Mezcal.*|Amari|Gin|Tequila|Soju", s):
            break
        if s == "Are We Still Drinking Champagne?" or s == "Equal Opportunity Fizz":
            section, skip, fizz, pending = "Sparkling", False, s.startswith("Equal"), ""
            continue
        if re.fullmatch(r"(?i)white|orange|pink(?: & red)?|red", s):
            if s.isupper():
                fizz = False
            section = ("Sparkling " if fizz else "") + {"white": "White", "orange": "Orange", "pink": "Rosé",
                                                        "pink & red": "Rosé", "red": "Red"}[s.lower()]
            skip, pending = False, ""
            continue
        body, price = tail_price(s)
        if price is None:
            pending = (pending + " " + s).strip() if s.endswith(",") else ""
            continue
        body = (pending + " " + body).strip()
        pending = ""
        if skip or re.search(r"(?i)cider|\bsake\b|magnum", body):
            continue
        body, y = vint(body)
        parts = drop_geo(_commas(body), keep=2)
        if len(parts) < 2:
            continue
        wine, prod = parts[0], parts[1]
        sec = section.replace("Sparkling ", "") if False else section
        rows.append(mkrow(vid, sec, wine, prod, price, y, s))
    return _dedupe(rows)


REGION_IMPORTERS["b29_1863_theodora_pdf"] = b29_1863_theodora_pdf


# ==================================================================================================
# 1864 Red Hook Tavern: 'Producer Wine 2022     125' under Bubbles / White Wine / Orange / Rosé / Red Wine
# ==================================================================================================
def b29_1864_red_hook_tavern_pdf(vid: str, raw: bytes) -> list[WineRow]:
    def header(s):
        return s if re.fullmatch(r"(?i)bubbles|white wine|orange|ros[eé]|red wine|sake|sweet wine|spirits", s) else None

    def parse(s, sec):
        body, price = tail_price(s)
        if price is None or re.search(r"(?i)half bottle|magnum|375|1\.5 ?l", body):
            return None
        body = re.sub(r"\(\d{4} base\)", "", body)
        body, y = vint(body)
        wine, prod = split_lower(body.strip())
        return dict(wine=wine, producer=prod, vintage=y, price=price)
    return _drive(vid, _lines(raw, True), parse, header=header, stop=r"^Spirits$")


REGION_IMPORTERS["b29_1864_red_hook_tavern_pdf"] = b29_1864_red_hook_tavern_pdf


# ==================================================================================================
# 1865 Rhodora: 'Grape- Producer, “Cuvée” 2023     118   Region'
# ==================================================================================================
def b29_1865_rhodora_pdf(vid: str, raw: bytes) -> list[WineRow]:
    def header(s):
        t = s.strip(" -")
        return t if len(t) < 30 and not re.search(r"\d", t) and "," not in t and "“" not in t else None

    def parse(s, sec):
        m = re.match(r"^(.*?\S)\s{2,}(\d{2,4})(?:\s{2,}(.*))?$", s.replace("\t", "   ").strip())
        if not m:
            return None
        body, price, reg = m.group(1), float(m.group(2)), (m.group(3) or "").strip()
        if not re.search(r"\S-\s|\s-\s|\s-\S", body):
            return None
        grape, _, rest = re.split(r"\s*-\s*", body, maxsplit=1)[0], None, re.split(r"\s*-\s*", body, maxsplit=1)[1]
        rest, y = vint(rest)
        mq = re.search(r"(?:^|[\s,])[“‘\"](.+)[”’\"]\s*$", rest) or re.search(r"(?:^|[\s,])[“‘](.+?)[”’](?=\s|$)", rest)
        if mq:
            prod = rest[:mq.start()].strip(" ,")
            cuv = mq.group(1).replace("‘", "").replace("`", "’").strip()
            after = rest[mq.end():].strip(" ,")
            wine = f'"{cuv}"' + (f" {after}" if after else "")
            parts = [prod]
        else:
            parts = _commas(rest)
            prod = parts[0] if parts else None
            wine = " ".join(parts[1:]) if len(parts) > 1 else ""
        if not wine.strip():
            wine = grape
        return dict(wine=wine.strip(), producer=prod, vintage=y, price=price, grapes=grape, region=reg or None)
    return _drive(vid, _lines(raw, True), parse, header=header)


REGION_IMPORTERS["b29_1865_rhodora_pdf"] = b29_1865_rhodora_pdf


# ==================================================================================================
# 1866 Rucola: 'Producer, Wine 2023 | grapes     $115     Region'
# ==================================================================================================
def b29_1866_rucola_pdf(vid: str, raw: bytes) -> list[WineRow]:
    lines = _lines(raw, True)
    joined = []
    for x in lines:                                   # 'Rarefratte, Vespaiolo 2021' + '| vespaiolo  $72  Veneto'
        if joined and x.strip().startswith("|") and "$" not in joined[-1]:
            joined[-1] = joined[-1].rstrip() + " " + x.strip()
        else:
            joined.append(x)

    def parse(s, sec):
        m = re.match(r"^(.*?)\s*\$\s?(\d+)\s*(.*)$", s.strip())
        if not m:
            return None
        body, price, reg = m.group(1).rstrip(" ."), float(m.group(2)), m.group(3).strip()
        body, _, grapes = body.partition("|")
        grapes = grapes.strip(" .")
        body, y = vint(body)
        body, cuv = _quoted(re.sub(r"(?:(?<=\s)|^)'([^']+?)'(?=[\s,]|$)", r'"\1"', body))
        prod, _, wine = body.partition(",")
        wine = _tidy(wine)
        wine = " ".join(x for x in [wine, f'"{cuv}"' if cuv else ""] if x) or grapes.title()
        return dict(wine=wine, producer=prod.strip(), vintage=y, price=price, grapes=grapes or None, region=reg or None)
    return _drive(vid, joined, parse)


REGION_IMPORTERS["b29_1866_rucola_pdf"] = b29_1866_rucola_pdf


# ==================================================================================================
# 1867 French Louie (two columns): 'appellation 70' + 'producer, region “cuvée” 2023 (grapes)'
# ==================================================================================================
def b29_1867_french_louie_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows, pend, section = [], None, "?"
    for raw_line in _cols(raw, (0.5,)):
        s = clean_space(raw_line)
        if not s:
            continue
        if re.fullmatch(r"(?i)white|red|sparkling|rosé & skin macerated whites|ros[eé]|orange", s):
            section, pend = ("Rosé" if s.lower().startswith("ros") else sec_of(s) or s), None
            continue
        body, price = tail_price(s)
        if price is not None and not re.search(rf"{YEAR}|\bnv\b|\(", body, re.I):
            pend = (body, price)
            continue
        if pend:
            name, pr = pend
            pend = None
            if re.search(r"(?i)half bottle|375", s) or re.search(r"(?i)glass", name):
                continue
            m = re.search(r"\(([^)]*)\)", s)
            gr = m.group(1) if m else None
            sec = "Orange" if gr and gr.lower() == "orange" else section
            if gr and gr.lower() in ("orange", "red", "white"):
                gr = None
            d = re.sub(r"\([^)]*\)", " ", s)
            d, y = vint(d)
            d, cuv = _quoted(d)
            prod = re.split(r",|\s(?=\")", d)[0].strip()
            wine = title(name) + (f' "{title(cuv)}"' if cuv else "")
            rows.append(mkrow(vid, sec, wine, title(prod), pr, y, f"{name} {pr} | {s}", gr))
    return _dedupe(rows)


REGION_IMPORTERS["b29_1867_french_louie_pdf"] = b29_1867_french_louie_pdf


def strip_geo_tail(s: str) -> tuple[str, str | None]:
    """'CAMONTINI TRENTINO' -> ('CAMONTINI', 'TRENTINO') (longest known region at the end)."""
    w = s.split()
    for k in (3, 2, 1):
        if len(w) > k and _n(" ".join(w[-k:])) in GEO | {"napa", "lodi", "central coast", "columbia valley", "alexander valley",
                                                         "multi ava sonoma", "cotes de provence", "côtes de provence",
                                                         "paso robles", "oak ridge lodi", "veneto", "piemonte", "trentino",
                                                         "puglia", "tuscany", "mendoza", "alto adige", "abruzzo", "sicilia",
                                                         "friuli", "marche", "lombardia", "campania", "sardegna", "monterey",
                                                         "willamette valley", "russian river", "carneros", "santa barbara"}:
            return " ".join(w[:-k]), " ".join(w[-k:])
    return s, None


# ==================================================================================================
# 1868 Gargiulo's: 'WINE, PRODUCER REGION      glass   bottle'
# ==================================================================================================
def b29_1868_gargiulos_pdf(vid: str, raw: bytes) -> list[WineRow]:
    def parse(s, sec):
        m = re.match(r"^(.*?[A-Z”\"].*?)\s{2,}(?:\$?\s?\d+\s?\.\d{2}\s+)?\$?\s?(\d+)\s?\.\d{2}\s*$", s.strip())
        if not m:
            return None
        body, price = m.group(1), float(m.group(2))
        wine, sep, rest = body.partition(",")
        if sep:
            prod, reg = strip_geo_tail(rest.strip())
            prod, q = _quoted(prod)
            wine = wine + (f' "{q}"' if q else "")
        else:
            w = body.split()
            prod, wine, reg = " ".join(w[:2]), " ".join(w[2:]) or "Champagne", None
        return dict(wine=title(_tidy(wine)), producer=title(_tidy(prod)) if prod else None, price=price, region=reg)
    hdr = lambda s: s if s.isupper() and not re.search(r"\d|,", s) and len(s) < 40 and s != "GLASS BOTTLE" else None
    return _drive(vid, _lines(raw, True), parse, header=hdr, noskip=r"^ROS")


REGION_IMPORTERS["b29_1868_gargiulos_pdf"] = b29_1868_gargiulos_pdf


# ==================================================================================================
# 1869 Anaïs: 'Producer, “Cuvée” 2021 | grapes . . . . $84 Region' (the right edge is cut off on many lines:
# a price is kept only when it is complete)
# ==================================================================================================
def b29_1869_anais_pdf(vid: str, raw: bytes) -> list[WineRow]:
    def header(s):
        t = s.replace(" ", "")
        return t if re.fullmatch(r"SPARKLING|WHITE|ORANGE/ROSE|RED|ROSE|ORANGE", t) else None

    def parse(s, sec):
        if "|" not in s:
            return None
        body, _, tail = s.partition("|")
        m = re.search(r"\$(\d+)(\s+\S.*)?$", tail)
        price = None
        if m and (m.group(2) or (len(m.group(1)) >= 2 and int(m.group(1)) >= 40)):
            price = float(m.group(1))
        grapes = re.sub(r"[\s.]+\$.*$|[\s.]+$", "", tail).strip(" .")
        body, y = vint(body)
        rest, cuv = _quoted(re.sub(r"‘(.+?)[’”](?=\s|$)", r"“\1”", body))
        prod, _, w = rest.partition(",")
        wine = " ".join(x for x in [_tidy(w), f'"{cuv}"' if cuv else ""] if x) or grapes.title()
        return dict(wine=wine, producer=prod.strip(), vintage=y, price=price, grapes=grapes or None)
    return _drive(vid, _lines(raw, "raw"), parse, header=header)


REGION_IMPORTERS["b29_1869_anais_pdf"] = b29_1869_anais_pdf


# ==================================================================================================
# 1870 Stone Park Cafe: 'Wine, ‘Cuvée,’ Producer, Region, Country 2017     49'
# ==================================================================================================
def b29_1870_stone_park_pdf(vid: str, raw: bytes) -> list[WineRow]:
    def header(s):
        if re.search(r"\d", s) or len(s) > 50:
            return None
        t = s.replace(" ", "") if re.search(r"\b\w \w", s) else s
        return t if t.isupper() else None

    def parse(s, sec):
        body, price = tail_price(s)
        if price is None or "," not in body:
            return None
        body = re.sub(r"N\.V\.\.?", "NV", body)
        body, y = vint(body)
        rest, cuv = _quoted(re.sub(r"‘(.+?),?[’'](?=[\s,]|$)", r"“\1”", body))
        parts = drop_geo(_commas(rest), keep=2)
        if len(parts) < 2:
            return None
        wine = parts[0] + (f' "{cuv}"' if cuv else "")
        prod = parts[1]
        extra = parts[2:]
        if extra and not HOUSE_RX.match(prod) and re.search(r"(?i)brut|reserva|cru|riserva", prod):
            wine, prod = f"{wine} {prod}", extra[0]
        return dict(wine=wine, producer=prod, vintage=y, price=price)
    return _drive(vid, _lines(raw, True), parse, header=header, start=r"^\d+ HALF BOTTLES$",
                  stop=r"^DESSERT|^GINS? ?(?:&|$)")


REGION_IMPORTERS["b29_1870_stone_park_pdf"] = b29_1870_stone_park_pdf


# ==================================================================================================
# 1872 Café Spaghetti: 'Producer, WINE 2024, Region 15 / 61' (glass / bottle)
# ==================================================================================================
def b29_1872_cafe_spaghetti_pdf(vid: str, raw: bytes) -> list[WineRow]:
    def parse(s, sec):
        s = re.sub(r"\s{3,}WINES\s*$", "", s.strip())
        if re.search(r"(?i)magnum|^house", s):
            return None
        m = re.match(r"^(.+?),\s*(.+?)\s+(?:\d+\s*/\s*)*(\d+)\s*$", s)
        if not m:
            return None
        prod, rest, price = m.group(1), m.group(2), float(m.group(3))
        rest, y = vint(rest)
        parts = _commas(rest)
        wine = parts[0] if len(parts) > 1 else re.sub(r"\s+[A-Z][a-z]+(?:[- ][A-Za-z’']+)?$", "", rest)
        wine = " ".join(title(w) if w.isupper() and len(w) > 1 else w for w in wine.split())
        return dict(wine=wine, producer=prod, vintage=y, price=price, region=parts[-1] if len(parts) > 1 else None)
    hdr = lambda s: s if s.isupper() and len(s) < 25 and not re.search(r"\d|,", s) else None
    return _drive(vid, _lines(raw, True), parse, header=hdr, min_price=30)


REGION_IMPORTERS["b29_1872_cafe_spaghetti_pdf"] = b29_1872_cafe_spaghetti_pdf


FIRST_NAMES = set("""
andre andré adrien remi rémi phillipe mattia jean jean-pierre jean-marc jean-yves jean-francois jean-michel jean-baptiste jean-louis jean-paul jean-christophe pierre paul
simon thomas romain elodie baptiste alicia didier francois françois jérôme jerome patrick bruno christian arnaud michel yann renaud
julien gilles philippe alexandre anders samuel rita jakob lucie yannick catherine marc marie mai lé le corentin nicolas
olivier sebastien sébastien vincent stephane stéphane laurent hervé herve david daniel giovanni giuseppe paolo marco luca andrea
stefano matteo alessandro francesco antonio mario carlo luigi angiolino frank franz martin milan peter josef sepp maria anna
eric emmanuel etienne étienne guillaume hugo louis mathieu matthieu maxime pascal raphael raphaël sylvain thierry xavier
benoit benoît benjamin cyril fabien florian fabrice frederic frédéric gerard gérard henri jacques joel joël jordi nuria
raul raúl rené rene sandro walter elisa elena giulia chiara sara noella noëlla agnès agnes clement clément tony ludovic
damien gaspard jules lionel pascaline isabelle anne sophie claire alice camille charlotte clementine léon leon
eduardo goyo victoria laura emilio nathalie richard ross bee martha jaimee kelley ryan joseph mike michael john james
""".split())


def ops_split(body: str) -> tuple[str, str | None]:
    """Mixed-case 'Producer Wine' without a separator: a known producer, a first name + surname, else split_lower."""
    words = body.split()
    if len(words) == 2 and _n(words[0]) in FIRST_NAMES:
        return "", body
    if len(words) >= 3 and _n(words[0]) in FIRST_NAMES:
        k = 2
        if words[1] in ("&", "et", "and", "e") and len(words) > 4:
            k = 4
        elif _n(words[1]) in {"de", "du", "des", "di", "da", "le", "la"} and len(words) > 3:
            k = 3
        return " ".join(words[k:]), " ".join(words[:k])
    return split_lower(body)


# ==================================================================================================
# 1836 / 1853 Ops (two columns): 'Producer Wine ‘22 grapes (colour)   64'; a wrapped producer stands alone
# ==================================================================================================
def _ops(vid: str, raw: bytes, split: float = 0.495) -> list[WineRow]:
    lines = [re.sub(r"^\d{1,2}\s{2,}", "", x.strip()) for x in _cols(raw, (split,)) if x.strip()]
    rows, section, skip, pend, fmt = [], "?", False, None, 750
    for s in lines:
        s = clean_space(s)
        if s.lower() in ("magnum", "magnums"):
            fmt, pend = 1500, None
            continue
        if _n(s) in GEO or re.fullmatch(r"(?i)south west|central coast|catalunya|auvergne|canary islands", s):
            pend = None
            continue
        if re.fullmatch(r"(?i)sparkling(?: & cider)?|white|orange|ros[eé]|red|chilled red|beer|cider|sweet|dessert|large format|"
                        r"magnums?|half bottles?|spirits|vermouth|amaro|sake", s):
            section = sec_of(s) or s.title()
            skip = bool(re.search(r"(?i)beer|^cider|sweet|dessert|large|magnum|half|spirit|vermouth|amaro|sake", s))
            pend = None
            continue
        body, price = tail_price(s)
        if price is None:
            pend = s if re.match(r"^[A-ZÀ-Ý]", s) and len(s.split()) >= 2 and not re.search(r"\d", s) else None
            continue
        if skip:
            pend = None
            continue
        if re.search(r"(?i)\b(?:375|500)\s?ml|magnum|1\.5 ?l\b", body):
            pend = None
            continue
        colour = None
        mc = re.search(r"\((rose|rosé|orange|red|white|oxi)\)", body, re.I)
        if mc:
            colour = {"rose": "Rosé", "rosé": "Rosé", "orange": "Orange", "red": "Red", "white": "White"}.get(mc.group(1).lower())
            body = body[:mc.start()] + body[mc.end():]
        body = body.replace("...", " ").strip()
        mv = re.search(rf"(?:[‘'’]\s?\d{{2}}(?:/\d{{2}})*|\bNV\b|\b{YEAR}\b|\blot \d+)", body)
        y, grapes = None, None
        if mv:
            yy = re.search(r"\d{2,4}", mv.group(0)) if "lot" not in mv.group(0) else None
            if yy:
                v = int(yy.group(0))
                y = v if v > 1900 else (2000 + v if v < 40 else 1900 + v)
            grapes = body[mv.end():].strip(" ,") or None
            body = body[:mv.start()].strip()
        else:
            body, grapes = grape_tail(body)
        if re.search(r"(?i)\bapples?\b|\bpears?\b|\bquince|\bale\b|lambik|cider|gueuze", (grapes or "") + " " + body):
            pend = None
            continue
        if pend:
            prod, wine = re.sub(r"^Champagne\s+", "", pend), body
            pend = None
        else:
            b = re.sub(r"^Champagne\s+", "", body) if section == "Sparkling" else body
            wine, prod = ops_split(b)
        if not wine:
            wine = title(grapes) if grapes else body
        rows.append(mkrow(vid, colour if colour and section not in ("Sparkling",) else section, wine, prod, price, y,
                          s, grapes, fmt))
    return _dedupe(rows)


def b29_1836_ops_pdf(vid: str, raw: bytes) -> list[WineRow]:
    return _ops(vid, raw)


REGION_IMPORTERS["b29_1836_ops_pdf"] = b29_1836_ops_pdf



# ==================================================================================================
# 1831 Carmine's (JSON-LD MenuItem: name 'Grape, Producer', description 'Category / Region / Glass / Bottle N')
# ==================================================================================================
def b29_1831_carmines_html(vid: str, raw: bytes) -> list[WineRow]:
    """Bottle lists only (BUBBLY / WHITE WINE / RED WINE BOTTLES): 'Grape, Producer' / style / 'Region 2023' / price."""
    lines = _html_lines(raw)
    rows, buf, section, on = [], [], None, False
    for s in lines:
        m = re.match(r"(?i)^(bubbly|white wine|ros[eé] wine|red wine) bottles$", s)
        if m:
            section, on, buf = {"bubbly": "Sparkling", "white wine": "White", "red wine": "Red"}.get(m.group(1).lower(), "Rosé"), True, []
            continue
        if not on:
            continue
        if s.startswith("Join our list"):
            break
        if s in ("Favorite", "Photo", "Glass", "Quartino", "Bottle"):
            continue
        if re.fullmatch(r"\d+\.\d\d", s):
            entry, buf = buf, []
            if not entry:
                continue
            text = " | ".join(entry)
            if re.search(r"(?i)1\.5 ?liter|magnum|sweet", text):
                continue
            name = entry[0]
            info = entry[-1]
            info, y = vint(info.replace(",", " "))
            name, q = _quoted(name)
            parts = _commas(name)
            wine, prod = parts[0], (parts[1] if len(parts) > 1 else None)
            if len(parts) > 2:
                wine += " " + " ".join(parts[2:])
            if q:
                wine += f' "{q}"'
            if prod and re.match(r"(?i)brut|secco|extra|dry", prod):
                wine, prod = prod, re.sub(r"(?i)^champagne(?: ros[eé])?\s+", "", parts[0])
            if prod and re.match(r"(?i)carmine[’']?s[- ]", prod):
                prod = re.sub(r"(?i)^carmine[’']?s[- ]", "", prod)
            rows.append(mkrow(vid, section, wine, prod, float(s), y, text))
            continue
        buf.append(s)
    return _dedupe(rows)


REGION_IMPORTERS["b29_1831_carmines_html"] = b29_1831_carmines_html


# ==================================================================================================
# 1832 Le Monde: 'Name' / '$' / price / ['Producer-or-Region Year'] (bottle list after the beers)
# ==================================================================================================
LM_HDR = re.compile(r"(?i)^(champagne & sparkling|ros[eé]|vin blanc|vin rouge|half bottles \w+|loire valley|burgundy|alsace|"
                    r"southern france|spain|united states|new zealand|rh[oô]ne|bordeaux|italy & spain|375ml|beer)$")


LM_GEO = re.compile(r"(?i)arroyo grande|santa barbara|california|napa|paso robles|finger lakes|new york|russian river|"
                    r"anderson valley|martinborough|reims|tours-sur|emilion|m[ée]doc|pomerol|margaux|pessac|estephe|"
                    r"castilla|tuscany|italy|bordeaux|sardegna|emiglia|santa ynez|steiermark|alsace|burgundy|languedoc|provence|contra costa|\bca\.")


def _geo_only(s: str) -> bool:
    words = [w for w in re.split(r"[\s,]+", s) if w]
    return bool(LM_GEO.search(s)) or (bool(words) and all(_n(w) in GEO or _n(w) in APPELL for w in words))


def b29_1832_le_monde_html(vid: str, raw: bytes) -> list[WineRow]:
    L = _html_lines(raw)
    i = max(k for k, s in enumerate(L) if s == "Champagne & Sparkling")
    L = L[i:]
    end = next((k for k, s in enumerate(L) if s in ("Reservations",)), len(L))
    L = L[:end]
    rows, section, skip, k = [], "Sparkling", False, 0
    while k < len(L):
        s = L[k]
        if LM_HDR.match(s):
            h = s.lower()
            if h.startswith("half") or h == "375ml" or h == "beer":
                skip = True
            elif h in ("champagne & sparkling", "rosé", "rose", "vin blanc", "vin rouge"):
                skip = False
                section = {"champagne & sparkling": "Sparkling", "vin blanc": "White", "vin rouge": "Red"}.get(h, "Rosé")
            k += 1
            continue
        if k + 2 < len(L) and L[k + 1] == "$" and re.fullmatch(r"\d+", L[k + 2]):
            name, price = s, float(L[k + 2])
            det = ""
            if k + 3 < len(L) and L[k + 3] != "$" and not LM_HDR.match(L[k + 3]) and not (k + 4 < len(L) and L[k + 4] == "$"):
                det = L[k + 3]
                k += 4
            else:
                k += 3
            if skip:
                continue
            text = f"{name} | {det}" if det else name
            if re.search(r"1\.5 ?L\b|375", text):
                continue
            name, y1 = vint(name.strip(" ,"))
            det, y2 = vint(det.replace("MV", "").strip(" ,"))
            y = y1 or y2
            name, q = _quoted(name)
            det, q2 = _quoted(det)
            q = q or q2
            det = re.sub(r"^(Domaine|Dom\.),", r"\1", det.strip(" ,"))
            parts = [p for p in _commas(name) if p]
            dparts = [p for p in _commas(det) if p]
            while len(dparts) > 1 and _geo_only(dparts[-1]):
                dparts.pop()
            style = [p for p in dparts if re.match(r"(?i)brut|extra|nature|blanc de", p)]
            dparts = [p for p in dparts if p not in style]
            while len(parts) > 1 and _geo_only(parts[-1]):
                parts.pop()
            prod = None
            if section == "Sparkling":
                prod = parts[0]
                wine = " ".join(parts[1:] + style) or "Champagne"
            else:
                if len(dparts) == 1 and not _geo_only(dparts[0]) and not re.match(r"(?i)cuv[ée]e", dparts[0]):
                    prod, rest = dparts[0], parts
                elif len(parts) > 1:
                    prod, rest = parts[-1], parts[:-1]
                else:
                    rest = parts
                wine = ", ".join(rest)
                if not prod:
                    if re.match(r"(?i)ch[aâ]teau|pagodes", wine):
                        prod = re.sub(r"\s+(?:\d.*|grand cru.*)$", "", wine, flags=re.I)
                    else:
                        wine, prod = split_lower(wine)
                        if not wine:
                            wine, prod = prod, None
            if dparts and re.match(r"(?i)cuv[ée]e", dparts[0]):
                wine += f' "{dparts[0]}"'
            if q:
                wine = f'{wine} "{q}"'.strip()
            rows.append(mkrow(vid, section, wine, prod, price, y, text))
            continue
        k += 1
    return _dedupe(rows)


REGION_IMPORTERS["b29_1832_le_monde_html"] = b29_1832_le_monde_html


# ==================================================================================================
# 1833 Clay: 'Producer, Wine, 2021, Region' / '$72.00' / grapes   (bottle list after the cocktails)
# ==================================================================================================
def b29_1833_clay_html(vid: str, raw: bytes) -> list[WineRow]:
    L = _html_lines(raw)
    start = max(k for k, s in enumerate(L) if s == "Sparkling")
    rows, section = [], "Sparkling"
    for k in range(start, len(L)):
        s = L[k]
        if re.fullmatch(r"Sparkling|White|Orange|Rose & Clarete|Ros[eé]|Red", s):
            section = sec_of(s) or s
            continue
        m = re.fullmatch(r"\$(\d+)(?:\.\d\d)?", s)
        if not m or k == 0:
            continue
        line = L[k - 1]
        grapes = L[k + 1] if k + 1 < len(L) and not L[k + 1].startswith("$") and "," not in L[k + 1][:0] else None
        if grapes and (re.search(r"\d{4}|NV", grapes) or grapes.count(",") > 4):
            grapes = None
        if re.search(r"(?i)magnum|1\.5 ?l|375|500 ?ml", line):
            continue
        parts = [p.strip() for p in re.split(r",\s*|\.\s+(?=[A-Z])", line) if p.strip()]
        yi = next((i for i, p in enumerate(parts) if re.fullmatch(r"(?:19|20)\d\d|NV|N\.V\.", p)), None)
        y = int(parts[yi]) if yi is not None and parts[yi].isdigit() else None
        if yi is not None:
            head, region = parts[:yi], ", ".join(parts[yi + 1:])
        else:
            head, region = parts, None
        if not head:
            continue
        prod = head[0]
        wine = ", ".join(head[1:])
        if " " in prod and not wine:
            w2, p2 = split_lower(prod)
            if w2:
                prod, wine = p2, w2
        if not wine:
            wine = region or (grapes or "")
        rows.append(mkrow(vid, section, wine, prod, float(m.group(1)), y, f"{line} | {s} | {grapes or ''}",
                          grapes, region=region))
    return _dedupe(rows)


REGION_IMPORTERS["b29_1833_clay_html"] = b29_1833_clay_html


CLASS_RX = re.compile(r"(?i)\b(?:DOCG|DOC|IGT|IGP|DocGi|DoG|DOCa|DO|AOC|AVA)\b")
US_GEO = re.compile(r"(?i)^(?:napa(?: valley)?|sonoma(?: county| coast)?|carneros|central coast|north coast|paso robles|"
                    r"california|oregon|washington|willamette(?: valley)?|mendoza|argentina|chile|[A-Z]{2}|.* (?:CA|WA|OR))$")


def _is_geo_part(p: str) -> bool:
    q = CLASS_RX.sub("", p).strip(" ,")
    if not q:
        return True
    if re.fullmatch(r"[A-Z]{2}", q) or US_GEO.match(q):
        return True
    words = [w for w in re.split(r"[\s,]+", q) if w]
    return bool(words) and all(_n(w) in GEO or w.lower() in ("di", "d'", "del", "della", "provincia", "alto", "adige")
                               for w in words)


def _ita_parts(line: str) -> tuple[str, str | None, str | None]:
    """'Wine CLASS, "Cuvée" Producer, Region' -> (wine, producer, region)."""
    line, q = _quoted(line)
    parts = [p.strip() for p in line.split(",") if p.strip()]
    geo = [p for p in parts[1:] if _is_geo_part(p)]
    keep = [CLASS_RX.sub("", p).strip() for p in parts if p not in geo or p is parts[0]]
    keep = [k for k in keep if k]
    wine = keep[0] if keep else ""
    prod = keep[1] if len(keep) > 1 else None
    extra = keep[2:]
    if extra:
        wine += " " + " ".join(extra)
    w = wine.split()
    n = grape_at(w, 0) if w else 0
    if prod and grape_at(prod.split(), 0) == len(prod.split()) and not n:
        wine, prod = prod, wine                                  # 'William Hill, Merlot'
    elif n and n < len(w) and w[n][:1].isupper() and not _is_geo_part(" ".join(w[n:])) \
            and not re.match(r"(?i)blend|rosato|riserva|di |del |d'|valdadige|alto adige", " ".join(w[n:])):
        if prod:
            extra_w = prod
            prod = " ".join(w[n:])
            wine = " ".join(w[:n]) + " " + extra_w
        else:
            wine, prod = " ".join(w[:n]), " ".join(w[n:])
    elif not prod and wine and len(w) > 1:
        gp, gg = split_prod_grape(wine)
        if gg:
            wine, prod = gg, gp
        elif re.match(r"(?i)tenuta|castello|fattoria", wine) and q:
            prod, wine = wine, ""
    if prod and re.fullmatch(r"(?i)brut|extra dry|ros[eé]", prod):
        if re.search(r"\S\s+Champagne$", wine):
            wine, prod = f"Champagne {prod}", wine[:-10].strip()
        else:
            wine, prod = f"{wine} {prod}", None
    if q:
        wine = f'{wine} "{q}"'.strip()
    return wine, prod, (", ".join(geo) or None)


# ==================================================================================================
# 1835 Enzo's: 'Wine, CLASS, Producer, Region' / '$47'
# ==================================================================================================
def b29_1835_enzos_html(vid: str, raw: bytes) -> list[WineRow]:
    L = _html_lines(raw)
    rows, section = [], "?"
    for k, s in enumerate(L):
        if re.search(r"(?i)^(prosecco & sparking|white wines|new world white|ros[eé] wine|red wine|new world wines)", s):
            section = "Sparkling" if "spark" in s.lower() else (sec_of(s) or "Red")
            continue
        m = re.fullmatch(r"\$(\d+)", s)
        if not m or k == 0 or int(m.group(1)) < 25:   # the $19 Mionetto is a small bottle
            continue
        line = L[k - 1]
        line, y = vint(line)
        wine, prod, region = _ita_parts(line)
        rows.append(mkrow(vid, section, wine, prod, float(m.group(1)), y, f"{L[k - 1]} | {s}", region=region))
    return _dedupe(rows)


REGION_IMPORTERS["b29_1835_enzos_html"] = b29_1835_enzos_html


# ==================================================================================================
# 1838 L'Antagoniste: '$ N' / 'Producer [Wine]' / 'Appellation, Region, Country, 2023' / '$ N'
# ==================================================================================================
def b29_1838_antagoniste_html(vid: str, raw: bytes) -> list[WineRow]:
    L = [re.sub(r"(\w)- (\w)", r"\1-\2", x) for x in _html_lines(raw)]
    rows, section, k = [], "?", 0
    while k < len(L):
        s = L[k]
        if re.fullmatch(r"ROSÉ|SPARKLING & CHAMPAGNE|WHITE WINE|RED WINE|POUR S’ECLATER", s):
            section = {"POUR S’ECLATER": "Pour s'éclater"}.get(s) or sec_of(s) or s.title()
            k += 1
            continue
        if s == "$" and k + 1 < len(L) and re.fullmatch(r"\d+", L[k + 1]):
            price = L[k + 1]
            j = k + 2
            body = []
            while j < len(L) and j < k + 6 and not (L[j] == "$" and j + 1 < len(L) and L[j + 1] == price):
                body.append(L[j])
                j += 1
            if j < len(L) and L[j] == "$" and body and len(body) <= 3:
                k = j + 2
                text = " | ".join(body)
                if re.search(r"(?i)magnum|1\.5 ?l|375|half", text):
                    continue
                if len(body) == 1:
                    head = body[0]
                    head, y = vint(head.strip(" ,"))
                    head, q = _quoted(head)
                    parts = [p for p in _commas(head) if p]
                    name, details = parts[0], parts[1:]
                else:
                    name, det = body[0], " ".join(body[1:])
                    det, y = vint(det.strip(" ,"))
                    name, q = _quoted(name)
                    det, q2 = _quoted(det)
                    q = q or q2
                    details = [p for p in _commas(det) if p]
                details = [p for p in details if not _geo_only(p) and not _is_geo_part(p)
                           and not re.fullmatch(r"(?i)organic|france|italy|spain|chile|usa|ca", p)]
                prod, wine = name, ", ".join(details)
                if section != "Pour s'éclater" or not wine:
                    p2, g = split_prod_grape(name)
                    if g and not wine:
                        prod, wine = p2, g
                    elif g and p2 and len(name.split()) > 2:
                        prod, wine = p2, f"{g} {wine}".strip()
                prod = re.sub(r"^Champagne\s+", "", prod)
                if not wine:
                    w2, p3 = split_lower(prod)
                    if w2 and p3:
                        prod, wine = p3, w2
                if q:
                    wine = f'{wine} "{q}"'.strip()
                rows.append(mkrow(vid, section, wine or prod, prod, float(price), y, text))
                continue
        k += 1
    return _dedupe(rows)


REGION_IMPORTERS["b29_1838_antagoniste_html"] = b29_1838_antagoniste_html


APP_WORDS = set("""classico riserva superiore rosso bianco d'alba d'asti d'abruzzo di del della dei de delle d' montalcino montepulciano
nobile valpolicella amarone ripasso barolo barbaresco brunello chianti gavi soave lugana sancerre chablis rioja ribera duero
super tuscan bolgheri etna langhe nebbiolo dolcetto barbera morellino scansano cerasuolo vittoria taurasi aglianico vulture
toscana igt doc docg greco tufo fiano avellino vernaccia san gimignano grillo sicilia sicily pinot noir grigio nero d'avola
primitivo manduria salice salentino cannonau sardegna vermentino gallura carignano sulcis friulano collio ribolla gialla
pouilly fuisse fume meursault puligny montrachet chassagne cotes côtes du rhone rhône chateauneuf pape gigondas
champagne prosecco franciacorta cava lambrusco moscato asti brut rosé rose sangiovese merlot cabernet sauvignon blanc
chardonnay malbec zinfandel syrah shiraz tempranillo albarino albariño riesling pecorino passerina falanghina montecucco
ruche castagnole meritage red white dry crianza reserva bordeaux sangrantino passimento chateauneuf pouilly-fuisse
d’abruzzo d’alba d’asti d’avola cotes de provence rossa susumaniello piceno lange langhe carmignano rosso di valtellina sforzato sfursat sagrantino montefalco teroldego lagrein schiava gewurztraminer
""".split())


def app_first(text: str) -> tuple[str, str | None]:
    """'Gavi di Gavi Broglia La Meirana' -> ('Gavi di Gavi', 'Broglia La Meirana')."""
    words = text.split()
    i = grape_at(words, 0)
    while i < len(words) and (_n(words[i]) in APP_WORDS or grape_at(words, i)):
        i += max(1, grape_at(words, i))
    while i > 0 and _n(words[i - 1]) in {"di", "del", "della", "de", "d'"}:
        i -= 1
    if i == 0 or i >= len(words):
        return text, None
    return " ".join(words[:i]), " ".join(words[i:])


# ==================================================================================================
# 1841 Il Toscano (Webflow collection items: 'Wine Producer' / 'Region, 2019' / $ / 45); duplicates dropped
# ==================================================================================================
def b29_1841_il_toscano_html(vid: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows, section, skip, seen = [], "?", True, set()
    for el in soup.select("h3.wine-list-heading, .collection-item-2"):
        if el.name == "h3":
            t = el.get_text(" ", strip=True)
            skip = bool(re.search(r"(?i)glass|cocktail|large bottle", t))
            section = sec_of(t) or t
            continue
        if skip:
            continue
        name = clean_space((el.select_one(".menu-item") or el).get_text(" ", strip=True))
        desc = el.select_one(".description")
        desc = clean_space(desc.get_text(" ", strip=True)) if desc else ""
        pr = [p.get_text(strip=True) for p in el.select(".menu-price")]
        price = next((float(p.replace(",", "")) for p in pr if re.fullmatch(r"[\d,]+(?:\.\d+)?", p)), None)
        desc, y = vint(desc)
        name, q = _quoted(name)
        name = re.sub(r"(?i)\s+(?:organic|DOCG?|IGT)\b", "", name)
        name = re.sub(r"(\w)- (\w)", r"\1-\2", name).strip(" ,").replace("d’ ", "d’")
        name = re.sub(r"\s*[–]\s*|\s+-(?=\w)", " – ", name)
        dash = re.match(r"^(.+?) – (.+)$", name)
        if dash and app_first(dash.group(1) + " X")[1] == "X":
            wine, prod = dash.group(1), dash.group(2)
        elif name.startswith("Dom Perignon"):
            wine, prod = "Dom Pérignon", "Moët & Chandon"
        else:
            wine, prod = app_first(name.replace(" – ", " "))
        if not prod:
            p2, g = split_prod_grape(name)
            if g:
                prod, wine = p2, g
            else:
                wine, prod = split_lower(name)
                if not wine:
                    wine, prod = name, None
        if q:
            wine = f'{wine} "{q}"'
        key = (name.lower(), y)
        if key in seen:
            continue
        seen.add(key)
        rows.append(mkrow(vid, section, wine, prod, price, y, f"{name} | {desc} | {' '.join(pr)}",
                          region=desc.strip(" ,") or None))
    return _dedupe(rows)


REGION_IMPORTERS["b29_1841_il_toscano_html"] = b29_1841_il_toscano_html


# ==================================================================================================
# 1842 Misi (no prices): 'PRODUCER' / '‘Cuvée’ Appellation 2018 (1.5L) • Region IT' / grapes; large formats kept
# ==================================================================================================
def b29_1842_misi_html(vid: str, raw: bytes) -> list[WineRow]:
    L = _html_lines(raw)
    rows, section, large = [], "?", False
    for k, s in enumerate(L):
        m = re.fullmatch(r"Vini (Spumanti|Bianchi|Rosati|Rossi|Macerati|Orange|Dolci)", s)
        if m:
            section = {"Spumanti": "Sparkling", "Bianchi": "White", "Rosati": "Rosé", "Rossi": "Red",
                       "Macerati": "Orange", "Orange": "Orange", "Dolci": "Sweet"}[m.group(1)]
            large = False
            continue
        if s == "Large Format":
            large = True
            continue
        if k + 1 >= len(L) or " • " not in L[k + 1] or s.upper() != s or not re.search(r"[A-Z]", s):
            continue
        if section == "Sweet":
            continue
        det = L[k + 1]
        grapes = L[k + 2] if k + 2 < len(L) and " • " not in L[k + 2] and L[k + 2].upper() != L[k + 2] else None
        body, _, region = det.partition(" • ")
        if re.search(r"(?i)\((?:375|500) ?ml\)", body):
            continue
        fmt = 750
        mf = re.search(r"\((1\.5|3|6)L\)", body)
        if mf:
            fmt = int(float(mf.group(1)) * 1000)
            body = body.replace(mf.group(0), " ")
        body, y = vint(clean_space(body))
        body, q = _quoted(body.replace("’Morei’", "‘Morei’"))
        wine = clean_space(body)
        if q:
            wine = f'{wine} "{q}"'.strip()
        if not wine:
            wine = grapes or region
        sec = section
        rows.append(mkrow(vid, f"Large Format {sec}" if large else sec, wine, title(s), None, y,
                          f"{s} | {det} | {grapes or ''}", grapes, fmt, region=region.strip() or None))
    return _dedupe(rows)


REGION_IMPORTERS["b29_1842_misi_html"] = b29_1842_misi_html


# ==================================================================================================
# 1843 Lilia (no prices): 'Producer ‘Cuvée,’ Appellation 2020 (1.5L) • Region' / grapes
# ==================================================================================================
def b29_1843_lilia_html(vid: str, raw: bytes) -> list[WineRow]:
    L = _html_lines(raw)
    rows, section = [], None
    for k, s in enumerate(L):
        m = re.fullmatch(r"Vini (Spumante|Bianchi|Rosati|Rossi|Macerati|Orange|Dolci) Alla Bottiglia", s)
        if m:
            section = {"Spumante": "Sparkling", "Bianchi": "White", "Rosati": "Rosé", "Rossi": "Red",
                       "Macerati": "Orange", "Orange": "Orange", "Dolci": None}[m.group(1)]
            continue
        if not section or " • " not in s:
            continue
        grapes = L[k + 1] if k + 1 < len(L) and " • " not in L[k + 1] and not L[k + 1].startswith("Vini ") else None
        body, _, region = s.partition(" • ")
        if re.search(r"(?i)\((?:375|500) ?ml\)", body):
            continue
        fmt = 750
        mf = re.search(r"\((1\.5|3|6)L\)", body)
        if mf:
            fmt = int(float(mf.group(1)) * 1000)
            body = body.replace(mf.group(0), " ")
        body, y = vint(clean_space(body))
        mq = re.search(r"[‘'](.+?),?[’'](?=,?\s|,?$)", body)
        if mq:
            prod = body[:mq.start()].strip(" ,")
            wine = f'{body[mq.end():].strip(" ,")} "{mq.group(1)}"'.strip()
        else:
            prod, _, wine = body.partition(",")
            prod, wine = prod.strip(), wine.strip()
        if not wine:
            wine = grapes or region
        rows.append(mkrow(vid, section, wine, prod, None, y, f"{s} | {grapes or ''}", grapes, fmt,
                          region=region.strip() or None))
    return _dedupe(rows)


REGION_IMPORTERS["b29_1843_lilia_html"] = b29_1843_lilia_html


# ==================================================================================================
# 1845 Manetta's: 'Wine' / '$43.00' (or '/Half Bottle' + '/Full Bottle') / 'Producer | Region | 2019'
# ==================================================================================================
def b29_1845_manettas_html(vid: str, raw: bytes) -> list[WineRow]:
    L = _html_lines(raw)
    start = L.index("Italian Red")
    rows, section = [], "Red"
    k = start
    while k < len(L):
        s = L[k]
        if re.fullmatch(r"Italian Red|International Red Wines", s):
            section = "Red"
        elif re.fullmatch(r"Italian White|International White Wines", s):
            section = "White"
        elif s == "Sparkling":
            section = "Sparkling"
        elif s == "ROSATO:":
            section = "Rosé"
        elif s in ("CABERNET SAUVIGNON:",):
            section = "Red"
        prices = []
        j = k + 1
        while j < len(L) and re.match(r"^\$\d", L[j]):
            prices.append(L[j])
            j += 1
        if prices and j < len(L) and "|" in L[j]:
            full = [p for p in prices if "Half" not in p]
            if full and not re.search(r"1/2 Bottle", s):
                price = float(re.match(r"\$(\d+(?:\.\d+)?)", full[-1]).group(1))
                det = [x.strip() for x in L[j].split("|") if x.strip()]
                y = None
                if det and re.fullmatch(r"(?:19|20)\d\d", det[-1]):
                    y = int(det.pop())
                elif det:
                    det[-1], y = vint(det[-1])
                prod = re.sub(r"\s+(?:Vineyards|Winery|Wines|Estates?|Estate & Vineyards)(?:\s+LVMH)?$", "", det[0]) if det else None
                prod = {"Moet & Chan Don": "Moet & Chandon"}.get(prod, prod)
                wine = re.sub(r"''|\"\s*([^\"]+?)'(?=$|\s)", lambda m: '"' if m.group(0) == "''" else f'"{m.group(1)}"', s)
                prod = re.sub(r"\s+Vineyards of .*$", "", prod or "") or None
                if prod and wine.lower().startswith(prod.lower() + " ") and len(wine) > len(prod) + 3:
                    wine = wine[len(prod):].strip()
                wine, q = _quoted(wine)
                if q:
                    wine = f'{wine.strip(" ,")} "{q}"'.strip()
                rows.append(mkrow(vid, section, wine, prod, price, y, f"{s} | {' '.join(prices)} | {L[j]}",
                                  region=", ".join(det[1:]) or None))
            k = j + 1
            continue
        k += 1
    return _dedupe(rows)


REGION_IMPORTERS["b29_1845_manettas_html"] = b29_1845_manettas_html


# ==================================================================================================
# 1849 Vesta: 'R1 Wine 2019, Producer, [Cuvée], Region, Country 88'
# ==================================================================================================
def b29_1849_vesta_html(vid: str, raw: bytes) -> list[WineRow]:
    rows, section = [], "?"
    for s in _html_lines(raw):
        if s in ("RED", "WHITE", "SPARKLING", "ROSE", "ROSÉ", "ORANGE"):
            section = sec_of(s) or s.title()
            continue
        m = re.match(r"^[RWSPO]\d+\s+(.+?)\s+(\d{2,4})$", s, re.I)
        if not m:
            continue
        body, price = m.group(1), float(m.group(2))
        parts = [p.strip() for p in body.split(",") if p.strip()]
        first, y = vint(parts[0])
        if y is None:
            for i, p in enumerate(parts):
                p2, y2 = vint(p)
                if y2 and re.fullmatch(r"(?:NV)?\d{2}|(?:19|20)\d\d", p.strip()):
                    y = y2
                    parts[i] = ""
        rest = [p for p in parts[1:] if p and not _is_geo_part(p) and not _geo_only(p)
                and not re.fullmatch(r"(?i)NV\d+|DOCG?|brut|extra dry|brut nature|blanc de blanc|grand cru classe|"
                                     r"rose brut|riserva|pet-nat", p)]
        style = [p for p in parts[1:] if re.fullmatch(r"(?i)DOCG?|brut|extra dry|brut nature|blanc de blanc|rose brut", p)]
        wine = " ".join([first] + style)
        if "pet-nat" in first.lower() and rest:
            wine = f"Pet-Nat {rest.pop(0)}"
        if re.match(r"(?i)ch[aâ]teau", first):
            prod = first
        elif rest:
            prod = rest[-1] if section == "Sparkling" and len(rest) > 1 else rest[0]
            cuv = [p for p in rest if p != prod]
            if cuv:
                wine += " " + " ".join(f'"{c}"' for c in cuv)
        else:
            prod = None
        rows.append(mkrow(vid, section, wine, prod, price, y, s))
    return _dedupe(rows)


REGION_IMPORTERS["b29_1849_vesta_html"] = b29_1849_vesta_html


# ==================================================================================================
# 1851 Santa Panza: 'Producer “Cuvée” 65' / 'appellation-or-grape, ’24 region, IT (1L) · natural'
# ==================================================================================================
def b29_1851_santa_panza_html(vid: str, raw: bytes) -> list[WineRow]:
    L = _html_lines(raw)
    rows, section = [], "?"
    for k, s in enumerate(L):
        m = re.fullmatch(r"\[(.+)\]", s)
        if m:
            t = m.group(1)
            section = "Sparkling" if "spark" in t.lower() else ("Chilled Red" if "chilled" in t.lower() else (sec_of(t) or t))
            continue
        mp = re.match(r"^(.+?)\s+(\d{2,3})$", s)
        if not mp or k + 1 >= len(L) or not re.search(r"[’‘']\d\d\b", L[k + 1]):
            continue
        name, price = mp.group(1), float(mp.group(2))
        det = L[k + 1]
        fmt = 1000 if "(1L)" in det else 750
        name, q = _quoted(name)
        prod = title(name) if name.islower() else name
        q = (title(q) if q and q.islower() else q)
        first = det.split(",")[0].strip()
        my = re.search(r"[’‘'](\d\d)\b", det)
        y = 2000 + int(my.group(1)) if my else None
        region = re.sub(r"\s*\(1L\)|\s*·.*$", "", det[my.end():] if my else "").strip(" ,")
        wine = title(first)
        if q:
            wine = f'{wine} "{q}"'
        is_grape = grape_at(first.split(), 0) > 0 or "/" in first
        rows.append(mkrow(vid, section, wine, prod, price, y, f"{s} | {det}",
                          first if is_grape else None, fmt, region=region or None))
    return _dedupe(rows)


REGION_IMPORTERS["b29_1851_santa_panza_html"] = b29_1851_santa_panza_html


# ==================================================================================================
# 1852 Westlight (bottle list only): 'Grape - Producer ‘Cuvée’ 2022' / 'Region' / '$' / price
# ==================================================================================================
def b29_1852_westlight_html(vid: str, raw: bytes) -> list[WineRow]:
    L = _html_lines(raw)
    start = L.index("WINE BY THE BOTTLE")
    end = next((k for k in range(start, len(L)) if L[k] == "Reservations"), len(L))
    rows, section, fmt = [], "?", 750
    for k in range(start, end):
        s = L[k]
        if re.fullmatch(r"CHAMPAGNE & SPARKLING|LARGE FORMAT CHAMPAGNE|ROSÉ CHAMPAGNE & SPARKLING|White|ROSÉ|Red", s):
            section = {"CHAMPAGNE & SPARKLING": "Champagne & Sparkling", "LARGE FORMAT CHAMPAGNE": "Large Format Champagne",
                       "ROSÉ CHAMPAGNE & SPARKLING": "Rosé Champagne & Sparkling"}.get(s) or sec_of(s)
            continue
        if not (k + 3 < end and L[k + 2] == "$" and re.fullmatch(r"[\d,]+", L[k + 3])):
            continue
        price = float(L[k + 3].replace(",", ""))
        body = s
        fmt = 750
        mf = re.search(r"\s(1\.5|3)L\b", body)
        if mf:
            fmt = int(float(mf.group(1)) * 1000)
            body = body.replace(mf.group(0), "")
        body = re.sub(r"\s*\+\s*", " + ", body).replace("–", "-")
        body, q = _quoted(re.sub(r"[‘'](.+?)['’]", r"‘\1’", body))
        body, y = vint(clean_space(body))
        mg = re.match(r"^(.+?)\s*-\s*(.+)$", body) or re.match(r"^((?:Grenache|Mourvèdre) \+)\s+(.+)$", body)
        if mg and "Champagne" not in section:
            wine, prod = mg.group(1).strip(" +"), mg.group(2).strip(" ’'")
            mv = re.match(r"^(\S+)\s+(.+ Vineyard)$", prod)
            if mv:
                prod, wine = mv.group(1), f'{wine} "{mv.group(2)}"'
        else:
            wine, prod = None, body
        if not wine:
            if "Champagne" in section or "Sparkling" in section:
                pw = re.match(r"^(Moet & Chandon|Dom Pérignon|Krug|Ruinart|Billecart Salmon|Laurent Perrier|Pierre Peters|"
                              r"Egly-Ouriet|Jacquesson|Drappier|Vilmart & Cie|J\. Lassalle|Rene Geoffroy|Dirler-Cadé)\s*(.*)$", body)
                if pw:
                    prod, wine = pw.group(1), pw.group(2) or "Champagne"
                    if prod == "Dom Pérignon":
                        prod, wine = "Moët & Chandon", f"Dom Pérignon {pw.group(2)}".strip()
                else:
                    wine, prod = split_lower(body)
            else:
                mapp = re.match(r"^(.*?)\s+((?:Bourgueil|Chateauneuf du Pape|Brunello di Montalcino).*)$", body)
                if mapp:
                    prod, wine = mapp.group(1), mapp.group(2)
                else:
                    prod, wine = body, ("" if q else body)
        if q:
            wine = f'{wine} "{q}"'.strip()
        rows.append(mkrow(vid, section, wine, prod, price, y, f"{s} | {L[k + 1]} | {price}", fmt=fmt, region=L[k + 1]))
    return _dedupe(rows)


REGION_IMPORTERS["b29_1852_westlight_html"] = b29_1852_westlight_html


# ==================================================================================================
# 1858 Angelina's: 'Producer, Wine' / ['2019'] / '$75' ; glass list, halves, 350 ml, magnums skipped
# ==================================================================================================
def b29_1858_angelinas_html(vid: str, raw: bytes) -> list[WineRow]:
    L = _html_lines(raw)
    rows, section, skip, color = [], "?", False, "Red"
    k = L.index("Champagne & Bubbles")
    stop = next((i for i, s in enumerate(L) if s.startswith("ANGELINA'S MARKET")), len(L))
    sub = None
    while k < stop:
        s = L[k]
        if k + 1 < stop and L[k + 1] == "Year" or s in ("Brunello di Montalcino",):
            sub = s if s in ("Cabernet Sauvignon", "Pinot Noir", "Merlot", "Amarone", "Chianti", "Barolo",
                             "Brunello di Montalcino") else None
        if s in ("Year", "Price"):
            k += 1
            continue
        if re.fullmatch(r"Wines By The Glass|Half Bottle Selections", s):
            skip = True
            k += 1
            continue
        if re.fullmatch(r"Champagne & Bubbles|Wines Of The Month|French Red Selection|French White Selection|"
                        r"White Wine Selections|Rose Wines|California Red Wines|Italian Red Wines|Cellar Selections|"
                        r"International Wines", s):
            skip = False
            section = s
            sub = None
            color = ("Sparkling" if "Champagne" in s else "White" if "White" in s else "Rosé" if "Rose" in s else "Red")
            k += 1
            continue
        if skip or s.startswith("$") or re.fullmatch(r"(?:19|20)\d\d", s) or len(s) < 3:
            k += 1
            continue
        j = k + 1
        y = None
        if j < stop and re.fullmatch(r"(?:19|20)\d\d", L[j]):
            y = int(L[j])
            j += 1
        if not (j < stop and re.fullmatch(r"\$[\d,]+", L[j])):
            k += 1
            continue
        price = float(L[j][1:].replace(",", ""))
        k = j + 1
        if re.search(r"(?i)350 ?ml|375|1\.5 ?£|3 ?£|\b1\.5 ?l|magnum", s):
            continue
        body = re.sub(r"\s*(?:N/V|NIV)\b.*$", "", s).replace("&£", "&")
        body = re.sub(r"(?i)\b750\.?\s*(?:ml|mf)?\.?\s*,?", "", body)
        body, q = _quoted(body.replace("'", "‘", 1) if body.count("'") == 1 and '"' in body else body)
        parts = [p.strip() for p in body.split(",") if p.strip()]
        if not parts:
            continue
        prod = parts[0]
        rest = [p for p in parts[1:] if not _is_geo_part(p) and not re.fullmatch(r"(?i)toscana|organic grapes", p)]
        wine = ", ".join(rest)
        if sub in ("Amarone", "Chianti", "Barolo") and wine and sub.lower() not in wine.lower() and "Riserva" in wine:
            wine = f"{sub} {wine}"
        geo_tail = re.match(r"^(.*?)\s+(Italy|California|USA|France|Spain|Argentina)$", wine or prod)
        if geo_tail:
            if wine:
                wine = geo_tail.group(1)
            else:
                prod = geo_tail.group(1)
        if not wine:
            w2, p2 = split_lower(prod)
            if w2 and p2 and section in ("White Wine Selections",):
                prod, wine = p2, w2
            else:
                wine = sub or prod
        if q:
            wine = f'{wine} "{q}"'.strip()
        sec = color
        rows.append(mkrow(vid, sec, wine, prod, price, y, f"{s} | {y or ''} | {price}"))
    return _dedupe(rows)


REGION_IMPORTERS["b29_1858_angelinas_html"] = b29_1858_angelinas_html


# ==================================================================================================
# 1871 La Vara: entries broken over lines; 'Wine 2019, Producer 75' or 'Producer, Wine 2018 15/60',
# then 'Grapes | Region'.  Glass prices and the magnum skipped.
# ==================================================================================================
def b29_1871_la_vara_html(vid: str, raw: bytes) -> list[WineRow]:
    L = _html_lines(raw)
    rows, section, buf = [], "?", []
    for s in L:
        if s in ("CONTACT US", "GIFT CARDS"):
            break
        if s in ("BURBUJAS", "BLANCO", "NARANJA/rosado/Vi brisat", "tinto"):
            section = {"BURBUJAS": "Sparkling", "BLANCO": "White", "tinto": "Red"}.get(s, "Orange / Rosé")
            buf = []
            continue
        if "|" not in s:
            buf.append(s)
            continue
        if s.lstrip().startswith("|"):
            grapes = buf.pop() if buf else ""
        else:
            grapes = s.split("|")[0]
        geo_rx = (r"(?i)catalunya|portugal|galicia|douro|spain|castilla|andaluc|canary|azores|a[çc]ores|rioja|"
                  r"penedès|priorat|bairrada|ribeira sacra|minho|madrid|euskadi")
        while len(buf) > 1 and (buf[0].startswith((",", "|")) or (re.search(geo_rx, buf[0]) and not re.search(r"\d", buf[0])
                                                                  and len(buf[0].split()) <= 4)):
            buf.pop(0)
        text = clean_space(" ".join(buf)).replace(" ,", ",")
        buf = []
        mp = None
        for mm in re.finditer(r"\s(\d{2,3})(?:/(\d{2,3}))?\.?(?=\s|$)", text):
            if re.match(r"\s(?:19|20)\d\d", mm.group(0)):
                continue
            mp = mm
        mp = next((mm for mm in re.finditer(r"\s(\d{2,3})(?:/(\d{2,3}))?\.?(?=\s|$)", text)
                   if not re.fullmatch(r"(?:19|20)\d\d", mm.group(1)) and int(mm.group(2) or mm.group(1)) >= 40
                   and not re.match(r"^\s*\d", text[mm.end():])), None) if mp else None
        if not mp:
            continue
        price = float(mp.group(2) or mp.group(1))
        body = text[:mp.start()].strip(" ,.")
        if re.search(r"(?i)magnum|1\.5 ?l", body) or section == "?":
            continue
        body, q = _quoted(body.replace("‘", "“").replace("’", "”") if "‘" in body else body)
        my = re.search(r"\b((?:19|20)\d\d|NV)\b", body)
        y = int(my.group(1)) if my and my.group(1).isdigit() else None
        if my:
            before, after = body[:my.start()].strip(" ,"), body[my.end():].strip(" ,")
        else:
            before, after = body, ""
        if after:                                    # 'Wine 2019, Producer'
            wine, prod = before, after
        elif "," in before:                          # 'Producer, Wine 2018'
            prod, wine = [x.strip() for x in before.split(",", 1)]
        elif grapes.strip() and re.match(r"(?i)adega|guimaro|bodega|celler|quinta", before):
            wine, prod = grapes.strip(), before
        else:
            wine, prod = before, None
        if q:
            wine = f'{wine} "{q}"'.strip()
        sec = section
        if section == "Orange / Rosé":
            sec = "Rosé" if re.search(r"(?i)rosad|rosat|clarete", body) else "Orange"
        rows.append(mkrow(vid, sec, wine or (grapes.strip()), prod, price, y, f"{text} | {s}", grapes.strip() or None))
    return _dedupe(rows)


REGION_IMPORTERS["b29_1871_la_vara_html"] = b29_1871_la_vara_html


# ==================================================================================================
# 1873 Café Mado: 'Producer, Cuvée' / 'Grape, Appellation ’22' / price
# ==================================================================================================
def b29_1873_cafe_mado_html(vid: str, raw: bytes) -> list[WineRow]:
    L = _html_lines(raw)
    rows, section = [], "?"
    for k, s in enumerate(L):
        if re.fullmatch(r"Sparkling|White|Orange|Skin Contact|Ros[eé]|Rosé & Light Red|Red|Red Wines|Dessert|Sweet", s):
            section = {"Skin Contact": "Orange", "Rosé & Light Red": "Rosé & Light Red", "Red Wines": "Red"}.get(s) \
                or sec_of(s) or s
            continue
        if not (k + 2 < len(L) and re.fullmatch(r"\d{2,4}", L[k + 2]) and re.search(r"[‘’']\s?(?:\d\d|NV)", L[k + 1])):
            continue
        if section in ("Dessert", "Sweet") or re.search(r"(?i)magnum|1\.5 ?l|375|500 ?ml", s + L[k + 1]):
            continue
        det = L[k + 1]
        price = float(L[k + 2])
        my = re.search(r"[‘’']\s?(\d\d|NV)(?:/\d\d)?\s*$", det)
        y = None
        if my and my.group(1) != "NV":
            v = int(my.group(1))
            y = 2000 + v if v <= 30 else 1900 + v
        det = det[:my.start()].strip(" ,") if my else det
        prod, _, cuv = s.partition(",")
        prod, cuv = prod.strip(), cuv.strip().rstrip(".")
        dparts = [p.strip() for p in det.split(",") if p.strip()]
        grapes = dparts[0] if dparts else None
        app = [re.sub(r"\s+(?:IT|FR|CA|ES|AT|DE|US)\.?$", "", p) for p in dparts[1:]
               if not _is_geo_part(p) and not re.fullmatch(r"(?i)vin de france|vdf|california|oregon|ca\.?|it\.?|fr\.?", p)]
        wine = " ".join(app) if app else (grapes or "")
        if cuv:
            wine = f'{wine} "{cuv}"'.strip()
        if grapes and not (grape_at(grapes.split(), 0) or "/" in grapes or re.search(r"(?i)blend", grapes)):
            if not app:
                wine = f'{grapes} "{cuv}"' if cuv else grapes
            grapes = None
        rows.append(mkrow(vid, section, wine, prod, price, y, f"{s} | {L[k + 1]} | {L[k + 2]}", grapes))
    return _dedupe(rows)


REGION_IMPORTERS["b29_1873_cafe_mado_html"] = b29_1873_cafe_mado_html


# ==================================================================================================
# 1853 Ops East Village (three columns): 'Producer  72' / 'WINE 2023 *' / 'GRAPES - REGION, CC'  (* = maceration)
# ==================================================================================================
def b29_1853_ops_east_village_pdf(vid: str, raw: bytes) -> list[WineRow]:
    import io
    import pdfplumber
    rows = []
    section = "?"
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        for page in pdf.pages:
            W = page.width
            ws = page.extract_words(keep_blank_chars=False, x_tolerance=1.5)
            from collections import Counter
            cnt = Counter(round(w["x0"] / 3) * 3 for w in ws)
            starts = []
            for x, _ in cnt.most_common():
                if all(abs(x - y) > 120 for y in starts):
                    starts.append(x)
                if len(starts) == 3:
                    break
            starts.sort()
            bounds = [0, starts[1] - 6, starts[2] - 6, W + 1] if len(starts) == 3 else [0, W * 0.335, W * 0.668, W + 1]
            heads = []
            hl = {}
            for w in ws:
                hl.setdefault(round(w["top"]), []).append(w)
            for top, g in sorted(hl.items()):
                txt = " ".join(x["text"] for x in sorted(g, key=lambda x: x["x0"]) if x["x0"] < W * 0.3).strip().lower()
                if re.fullmatch(r"bubbles|white / maceration\*?|ros[eé] / red|red|ros[eé]|sweet", txt):
                    heads.append((top, "Sparkling" if txt == "bubbles" else "White" if txt.startswith("white") else "Red"))

            def sec_at(t):
                cur = section
                for ht, hs in heads:
                    if ht <= t + 2:
                        cur = hs
                return cur
            for c in range(3):
                cw = [w for w in ws if bounds[c] <= w["x0"] < bounds[c + 1]]
                cw.sort(key=lambda w: (round(w["top"]), w["x0"]))
                lines = []                       # (top, text)
                for w in cw:
                    if lines and abs(w["top"] - lines[-1][0]) <= 3:
                        lines[-1][1].append(w)
                    else:
                        lines.append([w["top"], [w]])
                L = [(t, " ".join(x["text"] for x in sorted(g, key=lambda x: x["x0"])).strip()) for t, g in lines]
                prices = [(t, x) for t, x in L if re.fullmatch(r"[\d/]+(?:\s*\(.*\))?(?:\s*/\s*\d+\s*\(.*\))?", x)]
                used = set()
                for i, (t, x) in enumerate(L):
                    hx = x.strip().lower()
                    if re.fullmatch(r"bubbles|white / maceration\*?|ros[eé] / red|red|ros[eé]|sweet", hx):
                        continue
                    if i + 2 >= len(L):
                        continue
                    m = re.match(r"^(.*?[A-Za-zÀ-ÿ’'.)])\s+([\d/]+(?:\s*\(.*)?)$", x)
                    name = m.group(1) if m else x
                    wl, gl = L[i + 1][1], L[i + 2][1]
                    if not (re.search(r"\s-\s", gl) and re.search(r"[A-Z]{2,3}$", gl) and not re.search(r"\s-\s", wl)):
                        continue
                    if name.upper() == name and not re.search(r"[a-z]", name):
                        continue
                    if m:
                        ptxt = m.group(2)
                    else:
                        cand = [(abs(pt - t), k, px) for k, (pt, px) in enumerate(prices) if k not in used and abs(pt - t) < 40]
                        if not cand:
                            continue
                        _, kk, ptxt = min(cand)
                        used.add(kk)
                    if re.search(r"(?i)\(\.5l\)\s*/\s*\d+\s*\(1l\)", ptxt):
                        price, fmt = float(re.search(r"/\s*(\d+)\s*\(1L\)", ptxt, re.I).group(1)), 1000
                    elif re.search(r"(?i)\.5l|375|500|mag", ptxt) and not re.match(r"\d+/", ptxt):
                        continue
                    else:
                        price, fmt = float(re.match(r"(\d+)", ptxt).group(1)), 750
                    grapes, _, region = gl.partition(" - ")
                    if re.search(r"(?i)lambic|pear|apple|cider|beer|\bale\b", grapes):
                        continue
                    orange = wl.rstrip().endswith("*")
                    w2, y = vint(wl.rstrip(" *"))
                    wine = title(w2) if w2.isupper() else w2
                    prod = re.sub(r"\b([a-zà-ÿ])", lambda mm: mm.group(1).upper(), name) if name.islower() else name
                    sec0 = sec_at(t)
                    sec = "Orange" if orange and sec0 == "White" else sec0
                    rows.append(mkrow(vid, sec, wine or title(grapes), prod, price, y, f"{x} | {wl} | {gl} | {ptxt}",
                                      title(grapes), fmt, region=region))
            if heads:
                section = heads[-1][1]
    return _dedupe(rows)


REGION_IMPORTERS["b29_1853_ops_east_village_pdf"] = b29_1853_ops_east_village_pdf
