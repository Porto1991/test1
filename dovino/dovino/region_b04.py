"""Importers for Paolo's list of 28/12/2026, batch 04: London venues (census 1366-1424).

Sources are in sources_b04.json (ids ``n<census>_<slug>``). Prices are in GBP as printed
(the sources carry "currency": "GBP").

Most London lists are PDFs with one wine per line, «… name, producer, region, country 2023  12 / 34 / 50»:
the glass / carafe / bottle prices sit at the end of the line and the bottle price is the last one.
``_engine`` reads such lines (pdftotext -raw or -layout), follows the section headers (sparkling,
white, rosé, red...), drops the sections Paolo asked to skip (by the glass, Coravin, magnums, half
bottles, sweet and fortified wines, non-alcoholic drinks, beer, cocktails, spirits...) and splits the
name with a per-list splitter (``_wp`` «Wine, Producer, Region», ``_pw`` «Producer, Wine, Region»,
``_caps`` «APPELLATION Producer, Region»...). Every importer has the usual signature
``fn(venue_id, raw) -> list[WineRow]`` and is registered under a ``b04_`` name.
"""
from __future__ import annotations

import json
import re
import unicodedata

from .model import WineRow
from .shops import _pdf_text, _soup
from .textutil import clean_space, find_format, find_vintage

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<!\d){YEAR}(?!\d)")

def _n(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower().strip(" .")


# section vocabulary -------------------------------------------------------------------------------
SKIP_RX = re.compile(
    r"by the glass|\bglass(?:es)?\b|coravin|carafe|\bpot\b|half[- ]?bottle|halves|\b37\.?5 ?cl|\b375 ?ml|\b50 ?cl|\b500 ?ml|"
    r"magnum|\bmag\b|large format|\b1\.5 ?l|\b150 ?cl|jeroboam|dessert|sweet|sticki|pudding|fortified|\bports?\b|sherr|madeira|"
    r"non[- ]?alc|alcohol[- ]free|low (?:&|and) no|\b0(?:\.0)?%|beer|lager|\bales?\b|cider|perry|cocktail|spirit|\bgin\b|whisk|"
    r"vodka|tequila|mezcal|\brum\b|brandy|cognac|armagnac|calvados|liqueur|digesti|aperiti|soft drink|mocktail|\btea\b|"
    r"coffee|juice|water|\bsak[eé]\b|draught|on tap|\btap\b|by the lit|tasting|flight|vermouth|bag in box|per litre",
    re.I)
SEC_WORDS = [
    ("Sparkling", re.compile(r"champagne|sparkling|bubbl|fizz|cr[eé]mant|petillant|p[eé]t[- ]nat", re.I)),
    ("Orange", re.compile(r"\borange\b|skin[- ]contact|on skins?|amber|macerat", re.I)),
    ("Rosé", re.compile(r"\bros[eé]s?\b|\bpink\b", re.I)),
    ("White", re.compile(r"\bwhites?\b|\bblancs?\b", re.I)),
    ("Red", re.compile(r"\breds?\b|\brouges?\b", re.I)),
]
BOTTLE_RX = re.compile(r"by the bottle|\bbottles?\b|cellar list|wine list", re.I)

COUNTRIES = {
    "france", "italy", "spain", "portugal", "germany", "austria", "greece", "england", "uk", "united kingdom", "wales",
    "scotland", "usa", "u.s.a", "us", "united states", "california", "oregon", "washington", "new zealand", "nz",
    "australia", "south africa", "chile", "argentina", "uruguay", "lebanon", "israel", "hungary", "slovenia", "croatia",
    "georgia", "switzerland", "canada", "japan", "china", "mexico", "brazil", "romania", "moldova", "bulgaria",
    "turkey", "cyprus", "czech republic", "slovakia", "luxembourg", "armenia", "palestine", "india", "serbia",
    "north macedonia", "macedonia", "crete", "sicily", "sardinia", "corsica", "tasmania",
}
REGIONS = {
    "bordeaux", "burgundy", "bourgogne", "loire", "loire valley", "rhône", "rhone", "rhône valley", "rhone valley",
    "northern rhône", "southern rhône", "northern rhone", "southern rhone", "champagne", "alsace", "languedoc",
    "languedoc-roussillon", "roussillon", "provence", "beaujolais", "jura", "savoie", "south west", "south west france",
    "gascogne", "cahors", "côte d'or", "cote d'or", "côte de beaune", "côte de nuits", "chablis", "mâconnais",
    "piedmont", "piemonte", "tuscany", "toscana", "veneto", "puglia", "campania", "abruzzo", "marche", "friuli",
    "friuli-venezia giulia", "alto adige", "südtirol", "sudtirol", "trentino", "lombardy", "lombardia", "umbria",
    "lazio", "emilia-romagna", "liguria", "basilicata", "calabria", "etna", "rioja", "la rioja", "ribera del duero",
    "priorat", "rueda", "rías baixas", "rias baixas", "galicia", "catalonia", "catalunya", "penedès", "penedes",
    "navarra", "jerez", "murcia", "castilla y leon", "castillia y leon", "alicante", "jumilla", "valencia", "aragon", "bierzo", "toro", "douro", "douro valley", "alentejo", "dão", "dao", "bairrada", "lisboa",
    "vinho verde", "madeira", "mosel", "rheingau", "rheinhessen", "nahe", "pfalz", "baden", "franken", "wachau",
    "kamptal", "kremstal", "burgenland", "wagram", "marlborough", "central otago", "hawke's bay", "martinborough",
    "barossa", "barossa valley", "mclaren vale", "clare valley", "eden valley", "adelaide hills", "yarra valley",
    "margaret river", "victoria", "south australia", "western australia", "napa", "napa valley", "sonoma",
    "sonoma coast", "sonoma county", "russian river valley", "santa barbara", "willamette valley", "paso robles",
    "mendoza", "uco valley", "maipo", "casablanca", "stellenbosch", "swartland", "western cape", "franschhoek",
    "walker bay", "hemel-en-aarde", "elgin", "paarl", "constantia", "kent", "sussex", "west sussex", "east sussex",
    "hampshire", "cornwall", "surrey", "essex", "dorset", "devon", "norfolk", "somerset", "kefalonia", "santorini",
    "macedonia", "nemea", "peloponnese", "attica", "naoussa", "bekaa valley", "tokaj", "médoc", "medoc", "pauillac",
    "margaux", "saint-julien", "st. julien", "saint-estèphe", "pomerol", "saint-émilion", "pessac-léognan",
    "pessac-leognan", "graves", "sauternes", "maremma", "bolgheri", "langhe", "montalcino", "chianti",
}
COUNTRIES = {_n(x) for x in COUNTRIES}
REGIONS = {_n(x) for x in REGIONS}
REGION_RX = re.compile(r"\bvalley\b|\bcoast\b|\bcounty\b|\bhills\b|\bregion\b|\bigp\b|\baop?c?\b|\bdoc[g]?\b|\bpays d|"
                       r"vino de la tierra|\bigt\b|\bvdp\b", re.I)
PRODUCER_RX = re.compile(
    r"\b(?:domaine|dom\.|ch[aâ]teau|ch\.|weingut|bodegas?|maison|cave|caves|tenuta|cantina|cantine|quinta|famille|estate|"
    r"winery|vineyards?|azienda|fattoria|castello|clos|mas|cellars?|wines|vignobles?|herdade|celler|schloss|podere|"
    r"agricola|produttori|family|& fils|et fils|p[eè]re|freres|frères|brothers|bros)(?:\b|(?<=\.))", re.I)
NOT_WINE_NAME = re.compile(r"^est\.?$|\.indd\b|\bcontents\b|\bflight\b|\btasting\b|\bpairing\b|corkage|\bper glass\b|\b0(?:\.0)?% ?(?:abv)?\b|non[- ]?alc|"
                           r"alcohol[- ]free|\bsoda\b|\btonic\b|\bkombucha\b|\bjuice\b|\bcider\b|\bsake\b|\bport\b|"
                           r"\bsherry\b|\bmadeira\b|\bmanzanilla\b|\bfino\b|\boloroso\b|\bamontillado\b", re.I)
GRAPE_RX = re.compile(
    r"^(?:chardonnay|sauvignon blanc|sauvignon|pinot noir|pinot grigio|pinot gris|pinot blanc|riesling|merlot|"
    r"cabernet sauvignon|cabernet franc|syrah|shiraz|grenache|garnacha|tempranillo|malbec|chenin blanc|viognier|"
    r"albari[nñ]o|alvarinho|gr[uü]ner veltliner|gamay|nebbiolo|sangiovese|zinfandel|primitivo|carmen[eè]re|"
    r"verdejo|vermentino|gew[uü]rztraminer|assyrtiko|semillon|s[eé]millon|mencia|menc[ií]a|xinomavro|agiorgitiko|"
    r"bacchus|furmint|touriga nacional|blend|red blend|white blend|pinotage|godello|tannat|aglianico|grillo|fiano)$",
    re.I)

PRICE_TOK = re.compile(r"(?<![\w,'’£])(?<!\d\.)£?\s?(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d{1,4}(?:\.\d{1,2})?)\s*$")
ML_TOK = re.compile(r"\(\s*\d+(?:\.\d+)?\s*(?:ml|cl|l|kcals?)\s*\)\s*$|\b\d+\s?(?:ml|cl)\s*$", re.I)
TRAIL_JUNK = " \t~/|–—-.·…_*,:;"
VINTAGE_TAIL = re.compile(rf"(?:,?\s*(?:\(?{YEAR}(?:\s*/\s*(?:{YEAR}|\d{{2}}))?\)?|\bN\.?V\.?|\bMV|[‘'’]\d{{2}})\s*)$", re.I)
VINTAGE_HEAD = re.compile(rf"^\s*(?:(?P<y>{YEAR})(?:\s*/\s*(?:{YEAR}|\d{{2}}))?|(?P<nv>N\.?V\.?|MV|M\.V\.))\s+", re.I)


# ==========================================================================
# helpers
# ==========================================================================


def _tidy(s: str | None) -> str:
    s = re.sub(r"(?:\s*\.){2,}", " ", s or "")                       # dot leaders
    s = re.sub(r"(?i)\s*\bcoravin\b", "", s)
    s = re.sub(r"\((?:v|vg|ve|vg\s*/\s*o|o|b|bio|org|n)\)", " ", s, flags=re.I)  # vegan / organic marks
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*]+|[\s,;:–—\-|·•*]+$", "", s))


def _cap(s: str) -> str:
    """'CHABLIS 1ER CRU' -> 'Chablis 1er Cru' (only for all-caps text)."""
    if not s or s.upper() != s:
        return s
    out = s.title()
    out = re.sub(r"\b(1Er|2Eme|1St|De|Du|Des|La|Le|Les|Di|Del|Della|Et|En|Sur|Lie|Da|Do|Dos|Das|Von|Und|Y|E)\b",
                 lambda m: m.group(1).lower(), out)
    out = re.sub(r"(?<=\w)['’]S\b", lambda m: m.group(0).lower(), out)
    return out[0].upper() + out[1:]


def split_tail(s: str) -> tuple[str, list[float]]:
    """Strip the price columns at the end of a line: 'Name 2023 . . 12 / 34 / 50' -> ('Name 2023', [12, 34, 50])."""
    prices: list[float] = []
    while True:
        s = s.rstrip(TRAIL_JUNK)
        m = ML_TOK.search(s)
        if m and (prices or "kcal" in m.group(0).lower()):
            s = s[:m.start()]
            continue
        m = PRICE_TOK.search(s)
        if not m:
            break
        tok = m.group(1)
        if re.fullmatch(YEAR, tok) and "£" not in m.group(0):
            break                                   # a vintage, not a price
        prices.insert(0, float(tok.replace(",", "")))
        s = s[:m.start()]
    return s.rstrip(TRAIL_JUNK + " "), prices


def strip_vintage(body: str) -> tuple[str, int | None]:
    """Remove a leading or trailing vintage / NV from the name, return (name, vintage)."""
    y = None
    m = VINTAGE_HEAD.match(body)
    if m:
        y = int(m.group("y")) if m.group("y") else None
        body = body[m.end():]
    else:
        m = VINTAGE_TAIL.search(body)
        if m:
            yy = YEAR_RX.search(m.group(0))
            if yy:
                y = int(yy.group(0))
            else:
                ap = re.search(r"[‘'’](\d{2})", m.group(0))
                if ap:
                    y = 2000 + int(ap.group(1)) if int(ap.group(1)) < 40 else 1900 + int(ap.group(1))
            body = body[:m.start()]
    if y is None:
        yy = YEAR_RX.search(body)
        if yy and not re.search(r"(?i)since|est\.|founded|\bcuv[eé]e\s*$", body[:yy.start()]):
            y = int(yy.group(0))
            body = (body[:yy.start()] + body[yy.end():])
    return _tidy(body), y


def _parts(s: str) -> list[str]:
    return [p.strip() for p in re.split(r",\s*", s) if p.strip()]


def _drop_geo(parts: list[str], keep: int = 1) -> tuple[list[str], str | None]:
    """Drop trailing country / region parts; return (rest, region)."""
    region = None
    while len(parts) > keep:
        k = _n(parts[-1])
        if k in COUNTRIES or k in REGIONS or REGION_RX.search(parts[-1]) and not PRODUCER_RX.search(parts[-1]):
            region = region or parts[-1]
            parts = parts[:-1]
            continue
        break
    return parts, region


def _wp(body: str) -> tuple[str, str | None]:
    """'Wine, (Label,) Producer, Region, Country' -> (wine, producer)."""
    parts, _ = _drop_geo(_parts(body))
    if len(parts) == 1:
        return parts[0], parts[0] if re.match(r"(?i)ch[aâ]teau |clos |domaine ", parts[0]) else None
    kw = [i for i, p in enumerate(parts) if PRODUCER_RX.search(p)]
    if kw and kw[-1] > 0:
        i = kw[-1]
    elif kw == [0] or re.match(r"(?i)ch[aâ]teau|ch\.|clos|domaine", parts[0]):
        return ", ".join(parts), parts[0]
    else:
        i = len(parts) - 1
    return ", ".join(parts[:i] + parts[i + 1:]), parts[i]


def _wp_kw(body: str) -> tuple[str, str | None]:
    """Like _wp, but a producer only when a part names one (Domaine, Château, Weingut...)."""
    parts, _ = _drop_geo(_parts(body))
    kw = [i for i, p in enumerate(parts) if PRODUCER_RX.search(p)]
    if len(parts) > 1 and kw and kw[-1] > 0:
        i = kw[-1]
        return ", ".join(parts[:i] + parts[i + 1:]), parts[i]
    return ", ".join(parts), None


from .winecat import NAME as _WC_NAME  # noqa: E402

WINEISH_RX = re.compile(r"(?i)\bcru\b|riserva|reserva|\bclassico\b|superiore|\bdoc[g]?\b|\baoc\b|vieilles vignes|"
                        r"blanc de|\bbrut\b|\bcuv[eé]e\b|\bsec\b|trocken|kabinett|sp[aä]tlese|\bblanc\b|\brouge\b|\btinto\b|"
                        r"\bbianco\b|\brosso\b|grosses gew|crianza|\bmonopole\b|vintage|\bros[eé]\b")


def _wineish(p: str) -> bool:
    t = _n(p)
    return bool(GRAPE_RX.match(p) or WINEISH_RX.search(p) or any(rx.search(t) for _, rx in _WC_NAME))


def _auto(body: str) -> tuple[str, str | None]:
    """Mixed 'Producer, Wine' / 'Wine, Producer' lists: the producer is the part that names a house
    (Domaine, Château…) or else the first part that does not look like an appellation, grape or cuvée."""
    parts, _ = _drop_geo(_parts(body))
    if len(parts) == 1:
        return parts[0], parts[0] if re.match(r"(?i)ch[aâ]teau |clos |domaine ", parts[0]) else None
    kw = [i for i, p in enumerate(parts) if PRODUCER_RX.search(p) and not re.match(r"(?i)clos\b|cuv[eé]e", p)]
    if kw:
        i = kw[0]
    else:
        plain = [i for i, p in enumerate(parts) if not _wineish(p)]
        if not plain:
            return ", ".join(parts), None
        i = plain[0]
    return ", ".join(parts[:i] + parts[i + 1:]), parts[i]


DASH_RX = re.compile(r"\s+[-–]\s*|\s*[-–]\s+")


def _dash3(body: str) -> tuple[str, str | None]:
    """'Wine - Producer - Region, Country' (Prawn on the Lawn)."""
    parts = [p.strip(" ,") for p in DASH_RX.split(body) if p.strip(" ,")]
    if len(parts) >= 3:
        return parts[0], parts[1]
    if len(parts) == 2:
        p1 = _parts(parts[1])
        if _n(p1[0]) in REGIONS | COUNTRIES or re.match(r"(?i)vin de france|vino d", p1[0]):
            return parts[0], parts[0] if re.match(r"(?i)ch[aâ]teau |domaine ", parts[0]) else None
        return parts[0], parts[1]
    return _wp(body)


def _dash_tail(body: str) -> tuple[str, str | None]:
    """'Saint-Véran ‘Vieilles Vignes’ Burgundy, France - Rijckaert' (Cabotte)."""
    m = re.match(r"^(?P<w>.+?)\s+[-–]\s+(?P<p>[^-–]+)$", body)
    if not m:
        return _wp(body)
    parts, _ = _drop_geo(_parts(m.group("w")), keep=1)
    w, _r = _strip_region_words(", ".join(parts))
    return (w or ", ".join(parts)).strip(" ,"), m.group("p").strip(" ,")


def _wp_grapes(body: str) -> tuple[str, str | None]:
    """'Wine, Producer, Region, Country - Grape, Grape' (The Culpeper): the grapes after the dash are dropped."""
    return _wp(re.split(r"\s+-\s+", body)[0])


def _pw(body: str) -> tuple[str, str | None]:
    """'Producer, Wine, (Grape,) Region, Country' -> (wine, producer)."""
    parts, _ = _drop_geo(_parts(body))
    if len(parts) == 1:
        return parts[0], parts[0] if re.match(r"(?i)ch[aâ]teau |clos |domaine ", parts[0]) else None
    return ", ".join(parts[1:]), parts[0]


def _caps(body: str, section: str = "") -> tuple[str, str | None]:
    """'CHABLIS 1ER CRU Côte de Léchet, Domaine Defaix, Burgundy, France' -> appellation + label, producer."""
    m = re.match(r"^((?:[A-ZÀ-ÖØ-Þ0-9'’&./-]{2,}|1ER|1er|DE|DI|DU|LA|LE|DES|D'|ET|Y)(?:[\s-]+(?:[A-ZÀ-ÖØ-Þ0-9'’&./-]{2,}|DE|DI|DU|"
                 r"LA|LE|DES|ET|Y|D'|À|A))*)\b[\s,]*(.*)$", body)
    if not m or not m.group(2):
        return _wp(body)
    head, rest = _cap(m.group(1).strip(" ,")), m.group(2)
    parts, _ = _drop_geo(_parts(rest), keep=0)
    if section == "Sparkling":
        return " ".join([head] + parts), head          # champagne houses: 'BOLLINGER La Grande Année'
    if not parts:
        return head, None
    if len(parts) == 1:
        p = parts[0]
        if PRODUCER_RX.search(p) or len(p.split()) <= 4:
            return head, p
        return f"{head} {p}", None
    return f"{head} {', '.join(parts[:-1])}", parts[-1]


def _row(vid: str, section: str, wine: str, producer: str | None, raw: str, price: float | None,
         vintage: int | None = None, fmt: int | None = None, region: str | None = None,
         grapes: str | None = None) -> WineRow:
    wine = _tidy(wine)
    producer = _tidy(producer) or None if producer else None
    if producer and _n(producer) == _n(wine):
        pass
    flags = [] if producer else ["producer_missing"]
    if price is None:
        flags.append("price_missing")
    return WineRow(venue_id=vid, section=section or "", wine=wine, producer=producer,
                   vintage=vintage if vintage is not None else find_vintage(raw),
                   format_ml=fmt or find_format(raw), price_bottle=price, region=region, grapes=grapes,
                   raw=clean_space(raw)[:400], flags=flags)


def _spaced(line: str) -> bool:
    """Letter-spaced header ('R ED', 'C HAMPAG N E', 'W H I T E W I N E S')."""
    return bool(re.search(r"\b\w \w \w\b", line) or
                line.upper() == line and len(line) < 50 and re.search(r"(?:^|\s)[A-ZÀ-Ý](?:\s|$)", line))


def _section_of(line: str) -> str | None:
    packed = line.replace(" ", "") if _spaced(line) else None   # 'C HAMPAG N E', 'W H I T E'
    hits = [name for name, rx in SEC_WORDS if rx.search(line)]
    if not hits and packed:
        pk = _n(packed)
        for name, word in (("Sparkling", "sparkling"), ("Sparkling", "champagne"), ("Orange", "orange"),
                           ("Rosé", "rose"), ("White", "white"), ("Red", "red")):
            if word in pk:
                hits.append(name)
    if not hits:
        return None
    if "Sparkling" in hits and not re.search(r"(?i)sparkling|bubbl|fizz|cr[eé]mant|p[eé]t", line) and \
            re.search(r"(?i)\b(?:white|red)s?\b", line):
        return "White" if re.search(r"(?i)\bwhites?\b", line) else "Red"   # 'CHAMPAGNE WHITE', 'FRANCE RED, …, CHAMPAGNE'
    return hits[0]


COLS_RX = re.compile(r"^(?:(?:glass|bottle|carafe|half|pot|btl|magnum|jug|\d+(?:\.\d+)?\s?(?:mls?|cl|l|ltr)\.?|1[2-7]5|250|375|500|750|[/|*~])\s*)+$", re.I)


def _strip_cols(s: str) -> str:
    """'RED  Glass 175ml' -> 'RED' (a colour header followed by the column labels)."""
    toks = s.split()
    for k in range(1, len(toks)):
        head, rest = " ".join(toks[:k]), " ".join(toks[k:])
        if COLS_RX.match(rest) and not COLS_RX.match(head) and not SKIP_RX.search(head):
            return head
    return s


def _is_header(s: str, maxlen: int = 60) -> bool:
    if s.startswith("*") or re.search(r"(?i)\bavailable\b|\bplease\b|\bsubject to\b|\binclud|\bservice\b|\ball (?:our )?wines\b", s):
        return False                                   # a note, not a header
    if re.search(r"(?:,|\bN\.?V\.?|\bMV)\s*$", s) or YEAR_RX.search(s):
        return False                                   # a wrapped wine name, not a header
    if COLS_RX.match(s) and not re.fullmatch(r"(?i)magnums?|half(?: bottles?)?", s.strip()):
        return False                                   # column labels 'Glass Carafe Bottle', '175ml 500ml 750ml'
    if _spaced(s) and SKIP_RX.search(s.replace(" ", "")) and len(s) <= 2 * maxlen:
        return True
    if not s or len(s) > maxlen or re.search(r"\d{2,}", s) and not re.search(r"\b(?:37\.?5|375|50|500|150|1\.5|125|175)\s?(?:cl|ml|l)\b", s, re.I):
        return False
    return bool(_section_of(s) or SKIP_RX.search(s) or BOTTLE_RX.search(s))


def _engine(vid: str, lines: list[str], split=_wp, *, min_price: float = 18.0, sticky: str = r"glass|coravin|magnum",
            clear: str = r"by the bottle|bottle", start: str | None = None, stop: str | None = None,
            join_comma: bool = True, header_len: int = 60, skip_extra: str | None = None,
            keep_magnum: bool = False, line_filter=None, reset: str | None = None,
            nextline: bool = False, drop_house: str | None = None, noskip: str | None = None,
            three_mid: bool = False, bin_prefix: bool = False, cut_after_year: bool = False) -> list[WineRow]:
    """Generic 'one wine per line, prices at the end' reader (see the module docstring)."""
    rows: list[WineRow] = []
    section, skip, stick = "?", False, False
    sticky_rx, clear_rx = re.compile(sticky, re.I) if sticky else None, re.compile(clear, re.I)
    skip_x = re.compile(skip_extra, re.I) if skip_extra else None
    started = start is None
    pending = ""
    lines = [clean_space(x.replace("\t", " ")) for x in lines]
    lines = [x for x in lines if x]
    i = -1
    while i + 1 < len(lines):
        i += 1
        s = lines[i]
        if bin_prefix:
            s = re.sub(r"^\d{3}\s+(?=\D)", "", s)          # bin numbers ('164 Michel Sarrazin, Givry…')
        if not started:
            started = bool(re.search(start, s, re.I))
            continue
        if stop and re.search(stop, s, re.I):
            break
        if reset and (re.search(reset, s, re.I) or re.search(reset, s.replace(" ", ""), re.I)):
            section, skip, stick, pending = "?", False, False, ""
            continue
        if line_filter and not line_filter(s):
            continue
        body, prices = split_tail(s)
        if not prices:
            full, s = s, _strip_cols(s)
            if _is_header(s, header_len):
                pending = ""
                packed = full + " | " + full.replace(" ", "") if _spaced(full) else full
                if clear_rx.search(packed) and not (sticky_rx and sticky_rx.search(s)):
                    stick = False
                sec = _section_of(s)
                hs = s + " | " + s.replace(" ", "") if _spaced(s) else s
                is_skip = bool(SKIP_RX.search(hs) and not BOTTLE_RX.search(s) or skip_x and skip_x.search(hs))
                if keep_magnum and re.search(r"magnum|1\.5 ?l|150 ?cl", s, re.I) and not re.search(r"glass", s, re.I):
                    is_skip = False
                if noskip and re.search(noskip, s, re.I):
                    is_skip = False
                if is_skip:
                    skip = True
                    if sticky_rx and sticky_rx.search(s):
                        stick = True
                    if sec:
                        section = sec
                elif sec:
                    section, skip = sec, stick
                elif BOTTLE_RX.search(s):
                    skip = stick
                continue
            if join_comma and re.search(r"[,&\-–]$|\b(?:de|du|des|di|la|le|et|and|of)$", s, re.I):
                pending = (pending + " " + s).strip()
            else:
                pending = ""
            continue
        if pending:
            body = pending + " " + body
            s = pending + " " + s
            pending = ""
        if nextline and i + 1 < len(lines):
            nxt = lines[i + 1]
            if not split_tail(nxt)[1] and not _is_header(nxt, header_len) and \
                    not (reset and re.search(reset, nxt, re.I)) and not re.fullmatch(r"[A-Z][a-z]+(?: [A-Z][a-z]+)?", nxt):
                body, s, i = f"{body.rstrip(' ,')}, {nxt}", f"{s} | {nxt}", i + 1
        if skip or not body:
            continue
        price = prices[-2] if three_mid and len(prices) == 3 else prices[-1]   # glass / bottle / magnum
        if price < min_price:
            continue
        if NOT_WINE_NAME.search(body) or skip_x and skip_x.search(body):
            continue
        if cut_after_year:
            m = re.match(rf"^(.+?\s(?:{YEAR}(?:\s*/\s*\d{{2,4}})?|NV))\s+\S", body)
            if m:
                body = m.group(1)                          # 'Wine Producer 2024 Region, Country' -> drop the region
        name, vint = strip_vintage(body)
        if not name or len(name) < 3:
            continue
        fmt = 750
        if re.search(r"magnum|\b1\.5 ?l(?:tr)?\b|\b150 ?cl|1500 ?ml", s, re.I):
            if not keep_magnum:
                continue
            fmt = 1500
        if re.search(r"\b37\.?5 ?cl|\b375 ?ml|\bhalf\b|\b50 ?cl|\b500 ?ml", body, re.I):
            continue
        name = re.sub(r"\(?\b(?:magnum|1\.5 ?l(?:tr)?|150 ?cl|1500 ?ml)\b\)?", "", name, flags=re.I)
        wine, prod = split(_tidy(name), section) if split is _caps else split(_tidy(name))
        if drop_house and not prod and re.search(drop_house, wine, re.I):
            continue                                   # house label without a producer (Paolo)
        if not wine:
            continue
        sec = section
        if sec in ("White", "Red", "?") and re.search(r"(?i)\bros[eé]\b|\brosado\b|\brosato\b", wine.replace("Rose", "")) and \
                not re.search(r"(?i)champagne|brut|sparkling|cr[eé]mant|cava\b", wine):
            sec = "Rosé"
        rows.append(_row(vid, sec, _cap(wine), _cap(prod) if prod else None, s, price, vintage=vint, fmt=fmt))
    return _dedupe(rows)


def _dedupe(rows: list[WineRow]) -> list[WineRow]:
    """The same bottle printed twice (a Coravin page and the main list): keep the first."""
    seen, out = set(), []
    for r in rows:
        k = (re.sub(r"[^a-z0-9]", "", _n(r.wine)), re.sub(r"[^a-z0-9]", "", _n(r.producer or "")), r.vintage, r.price_bottle)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def _lines(raw: bytes, layout="raw") -> list[str]:
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", _pdf_text(raw, layout)).splitlines()


# ==========================================================================
# Cubitt House pubs (Thomas Cubitt, Barley Mow, Coach Makers Arms, Alfred Tennyson)
# ==========================================================================
KERN_FIXES = [
    (re.compile(r"(\w)l (a|ac|age|al|ars|aume|and|aroche|ande)\b"), r"\1l\2"),
    (re.compile(r"\bl (aroche|alande)\b"), r"l\1"),
    (re.compile(r"(\w) (ss\w*)"), r"\1\2"),
    (re.compile(r"\bl a\b"), "la"),
    (re.compile(r"(\w)g (al|ary)\b"), r"\1g\2"),
    (re.compile(r"\btok aj\b"), "tokaj"),
]


def _unkern(s: str) -> str:
    """Raw pdftotext of the Cubitt lists breaks letter-spaced words ('engl and', 'ca ssara', 'l a')."""
    s = s.lower()
    for rx, rep in KERN_FIXES:
        s = rx.sub(rep, s)
    return s


def _cubitt_prod(line: str) -> str | None:
    parts = _parts(_unkern(line))
    if len(parts) >= 2 and _n(parts[0]) not in REGIONS | COUNTRIES and \
            not re.search(r"pomerol|^pessac|^(?:saint|st)[-. ]|^south of|^c[oô]tes? d", parts[0]) and \
            (len(parts) >= 3 or _n(parts[-1]) in COUNTRIES):
        return _cap(parts[0].upper()) if parts[0].islower() else parts[0]
    return None


CUBITT_ENTRY = re.compile(rf"^(?:(?P<sec>WHITE|RED|ROS[EÉ]|SPARKLING|CHAMPAGNE)\s+)?(?P<y>{YEAR}|NV|MV)\s+(?P<body>.+?),?\s*"
                          r"(?P<p>\d{1,4}(?:\.\d{1,2})?)$")


def _cubitt(vid: str, raw: bytes, inline: bool = False) -> list[WineRow]:
    lines = [clean_space(x.replace("\t", " ")) for x in _lines(raw)]
    rows: list[WineRow] = []
    bottle, skip, section = False, False, "?"
    for i, s in enumerate(lines):
        if not s:
            continue
        if re.fullmatch(r"(?i)(?:wines? )?by the bottle", s):
            bottle, skip = True, False
            continue
        if re.search(r"(?i)^non.?alcoholic wines?$|^magnums$", s):
            bottle = False                       # sticky until the next 'BY THE BOTTLE' page
            continue
        if re.fullmatch(r"(?i)(?:wines? )?by the glass|by coravin.*", s):
            bottle = False
            continue
        m = CUBITT_ENTRY.match(s)
        if not m:
            if len(s) < 50 and not re.search(r"\d", s) and not s.islower():
                if re.search(r"(?i)magnum|dessert|fortified|non.?alc|sweet", s):
                    skip = True
                elif _section_of(s) and not inline:
                    section, skip = _section_of(s), skip if re.fullmatch(r"(?i)sparkling|white|red|ros[eé]", s) else False
            continue
        if m.group("sec"):
            section = _section_of(m.group("sec"))
        if not bottle or skip:
            continue
        body = m.group("body").rstrip(" ,")
        sec = section
        if inline and section == "?":
            sec = "Sparkling"                    # the list opens with 'Champagne & Sparkling'
        if inline and re.search(r"(?i)\bros[eé]\b", body) and section == "White":
            sec = section = "Rosé"               # the rosés follow the whites, the label comes after them
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        j = i + 2
        while nxt.endswith(",") and j < len(lines) and lines[j][:1].islower() and not CUBITT_ENTRY.match(lines[j]):
            nxt, j = f"{nxt} {lines[j]}", j + 1
        if re.search(r"(?i)37\.?5 ?cl|half", nxt):
            continue
        if re.search(r"(?i)non.?alc|tokaj|sauternes|late harvest|icewine|recioto", body) or NOT_WINE_NAME.search(body):
            continue
        prod = _cubitt_prod(nxt) if nxt and not CUBITT_ENTRY.match(nxt) and nxt[:1].islower() else None
        if not prod and re.match(r"(?i)ch[aâ]teau|domaine|clos ", body):
            prod = body.split(",")[0]
        y = m.group("y")
        rows.append(_row(vid, sec, body, prod, f"{s} | {nxt}", float(m.group("p")),
                         vintage=int(y) if y.isdigit() else None))
    return rows


def b04_cubitt_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """'2025 Grillo 38' then 'cassara, sicily, italy' (producer, region, country; lower case). Only the
    'BY THE BOTTLE' pages; magnums, dessert / fortified and non-alcoholic wines skipped."""
    return _cubitt(vid, raw)


def b04_cubitt_inline_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """The Builders Arms: same rows, the colour label printed before the first wine of a page ('RED 2023 …')."""
    return _cubitt(vid, raw, inline=True)


# ==========================================================================
# Wolseley group (The Wolseley, Wolseley City, Delaunay, Soutine, Zédel):
# 'Wine, Producer, Region, Country 2025 . . . 12.25 30.75 42.00' (glass / carafe / bottle)
# ==========================================================================
def b04_wolseley_pdf(vid: str, raw: bytes) -> list[WineRow]:
    return _engine(vid, _lines(raw, True), _wp, sticky=r"magnum|coravin|half", clear=r"bottle|^(?:white|red|ros[eé]|sparkling|champagne)",
                   skip_extra=r"cocktail|coravin|served by|fine wine collection by the glass", reset=r"~\s*page|^page\w+$")


def _simple(split, layout="raw", **kw):
    def fn(vid: str, raw: bytes) -> list[WineRow]:
        return _engine(vid, _lines(raw, layout), split, **kw)
    return fn


# per-list settings of the generic reader (see _engine): splitter, pdftotext mode, extra options
SIMPLE = {
    "b04_generic_wp": (_wp, "raw", {}),
    "b04_generic_pw": (_pw, "raw", {}),
    "b04_generic_caps": (_caps, "raw", {}),
    "b04_generic_wp_layout": (_wp, True, {}),
    "b04_generic_pw_layout": (_pw, True, {}),
    "b04_generic_caps_layout": (_caps, True, {}),
    "b04_wp_kw": (_wp_kw, "raw", {}),
    "b04_pw_nextline_layout": (_pw, True, {"nextline": True}),
    "b04_pw_nextline": (_pw, "raw", {"nextline": True, "reset": r"^cellar selection$|^fine (?:&|and) rare|^rare"}),
    "b04_caps_nextline": (_caps, "raw", {"nextline": True}),
    "b04_pw_nosticky": (_pw, "raw", {"sticky": r"by the glass|coravin"}),
    "b04_wp_nosticky": (_wp, "raw", {"sticky": r"by the glass|coravin"}),
    "b04_sophies": (_wp_kw, "raw", {"sticky": r"by the glass|coravin", "cut_after_year": True}),
    "b04_auto_nosticky": (_auto, "raw", {"sticky": r"by the glass|coravin"}),
    "b04_auto": (_auto, "raw", {}),
    "b04_auto_layout": (_auto, True, {}),
    "b04_chinatang": (_auto, "raw", {"sticky": r"by the glass|coravin", "stop": r"^glass selection"}),
    "b04_prawn": (_dash3, "raw", {}),
    "b04_cabotte": (_dash_tail, "raw", {"noskip": r"by the glass", "sticky": r"coravin", "reset": r"^sommelier"}),
    "b04_culpeper": (_wp_grapes, True, {}),
    "b04_escargot": (_auto, "raw", {"three_mid": True, "bin_prefix": True,
                                  "line_filter": lambda s: not re.search(r"(?i)soho 1927|wine list", s)}),
    "b04_fortnum_bar": (_wp, True, {"drop_house": r"^fortnum"}),
    "b04_fortnum_rex": (_wp, True, {"drop_house": r"^fortnum", "nextline": True}),
}


REGION_IMPORTERS = {
    "b04_cubitt_pdf": b04_cubitt_pdf,
    "b04_cubitt_inline_pdf": b04_cubitt_inline_pdf,
    "b04_wolseley_pdf": b04_wolseley_pdf,
    **{name: _simple(split, layout, **kw) for name, (split, layout, kw) in SIMPLE.items()},
}
REGION_FETCHERS: dict = {}


# ==========================================================================
# Quo Vadis: lower-case lines 'name 'label' (grapes) 2023 producer region, country  [glass] bottle'
# ==========================================================================
QV_LINE = re.compile(rf"^(?P<name>.+?)\s*(?:\((?P<gr>[^)]*)\))?\s*(?P<y>{YEAR}(?:\s*/\s*\d{{2,4}})?|nv)\s*(?P<rest>.*?)\s*$", re.I)
QV_REGIONS = {_n(x) for x in (
    "vigneti delle dolomiti", "maconnais", "mâconnais", "côte de beaune", "cote de beaune", "côte de nuits", "rousette de savoie",
    "roussette de savoie", "vale de miño", "santa ynez valley", "santa barbara county california", "santa barbara county",
    "cape south coast", "maldonado", "langhe", "langudoc", "burgudy", "burg", "ríoja", "aix-enprovence", "bandol", "galicia",
    "corbières langudoc", "corbieres languedoc", "south africa", "new zealand", "united kingdom", "loire", "rhone",
    "sicily", "etna", "friuli", "alto adige", "lombardy", "umbria", "piedmont", "campania", "tuscany", "veneto",
    "abruzzo", "mosel", "rheingau", "wagram", "kamptal", "stellenbosch", "swartland", "california", "oregon",
    "adelaide hills", "australia", "mendoza", "marlborough", "central otago", "peloponnese", "priorat", "rioja",
    "ribera del duero", "rías baixas", "rias baixas", "navarra", "bordeaux", "burgundy", "margaux", "pauillac",
    "saint-julien", "pomerol", "saint-émilion", "st emilion", "graves", "haut-médoc", "chablis", "champagne",
    "jura", "savoie", "beaujolais", "northern rhône", "southern rhône", "rhône", "douro", "dão", "alentejo",
    "bairrada", "sussex", "hampshire", "kent", "macedonia", "santorini", "crete", "lebanon", "chile", "argentina",
    "uruguay", "italy", "france", "spain", "portugal", "germany", "austria", "greece", "usa", "fr", "it", "sp", "es",
    "uk", "nz", "sa", "willamette valley", "sonoma", "napa", "napa valley", "colchagua", "maipo", "barossa",
    "mclaren vale", "margaret river", "yarra valley", "tasmania", "hawke's bay", "martinborough")}


def _strip_region_words(text: str) -> tuple[str, str | None]:
    """'fritz haag mosel' -> ('fritz haag', 'mosel'); 'sesti' -> ('sesti', None)."""
    toks = text.split()
    for k in range(min(4, len(toks)), 0, -1):
        tail = _n(" ".join(toks[-k:]))
        if tail in QV_REGIONS or tail in REGIONS or tail in COUNTRIES or re.search(r"\b(?:valley|coast|county)$", tail):
            return " ".join(toks[:-k]), " ".join(toks[-k:])
    return text, None


def _lc_title(s: str) -> str:
    """'château desmirail' -> 'Château Desmirail' (the list is printed in lower case)."""
    s = s.lower()
    out = re.sub(r"(?:^|(?<=[\s(/])|(?<=[\s(]['‘’]))(\w)", lambda m: m.group(1).upper(), s)
    return re.sub(r"\b(De|Du|Des|Di|Del|Della|La|Le|Les|Et|En|Sur|Da|Do|Dos|E|Y|Von|Der|Und)\b",
                  lambda m: m.group(1).lower(), out[:1] + out[1:]) if out else out


def b04_quovadis_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """Sections sparkling / champagne / white / rosé / orange / red; the sherry, by-the-glass, half-bottle
    and magnum blocks skipped (Paolo). Producer = text after the vintage minus the region words."""
    rows: list[WineRow] = []
    section, skip = "?", False
    lines = [clean_space(x.replace("\t", " ")) for x in _lines(raw)]
    lines = [x for x in lines if x]
    pending = ""
    for s in lines:
        low = s.lower()
        body, prices = split_tail(s)
        if not prices:
            hdr = low.replace(" ", "")
            if len(s) < 40 and not YEAR_RX.search(s):
                if re.search(r"sherry|bytheglass|halfbottle|magnum|dessert|sweet|fortified|port\b|madeira|sake|cocktail", hdr):
                    skip = True
                    continue
                sec = _section_of(hdr) or _section_of(low)
                if sec:
                    if not (skip and sec in ("White", "Red", "Sparkling")) or re.search(r"wines?$", hdr) or sec in ("Rosé", "Orange"):
                        skip = False if (sec in ("Rosé", "Orange") or re.search(r"wines?$", hdr) or not skip) else skip
                    section = sec
                    continue
                if re.fullmatch(r"(?i)champagne|sparkling", low):
                    section = "Sparkling"
                continue
            pending = s if re.search(r"(?i)\bnv\b|" + YEAR, s) else ""
            continue
        if pending and not YEAR_RX.search(body) and not re.search(r"(?i)\bnv\b", body):
            body, s = f"{pending} {body}", f"{pending} {s}"
        pending = ""
        if skip or prices[-1] < 25 or re.search(r"(?i)\b(?:500|375|1500)\s?ml\b|\b37\.5\s?cl", s):
            continue
        m = QV_LINE.match(body)
        if not m:
            continue
        name = m.group("name").strip(" ,")
        rest = m.group("rest").strip(" ,")
        rest = re.sub(r"\s*\b(?:nv)\b\s*", " ", rest, flags=re.I).strip()
        head = rest.split(",")[0].strip()
        prod, region = _strip_region_words(head)
        prod = re.sub(r"\([^)]*\)", "", prod).strip(" ,/") or None
        if prod and _n(prod) in QV_REGIONS:
            prod = None
        y = m.group("y")
        vint = int(y[:4]) if y[:1].isdigit() else None
        if NOT_WINE_NAME.search(name):
            continue
        wine = _lc_title(name)
        if not prod and re.match(r"(?i)ch[aâ]teau|ch\.|domaine|clos ", name):
            prod = wine
        rows.append(_row(vid, section, wine, _lc_title(prod) if prod else None, s, prices[-1], vintage=vint,
                         region=_lc_title(region) if region else None, grapes=m.group("gr")))
    return _dedupe(rows)


REGION_IMPORTERS["b04_quovadis_pdf"] = b04_quovadis_pdf


# ---------------------------------------------------------------------------
# HTML wine lists (one entry spread over several text lines)
# ---------------------------------------------------------------------------

def _html_lines(raw: bytes) -> list[str]:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(raw.decode("utf-8", errors="replace"), "lxml")
    for t in soup(["script", "style", "noscript", "header", "footer", "nav"]):
        t.decompose()
    out = []
    for line in soup.get_text("\n").splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if line:
            out.append(line)
    return out


HPRICE = re.compile(r"^(?:from\s+)?£\s?(\d[\d,]*(?:\.\d{1,2})?)$|^(\d{1,4}(?:\.\d{2}))$")


def _hprice(s: str) -> float | None:
    m = HPRICE.match(s)
    if not m:
        return None
    return float((m.group(1) or m.group(2)).replace(",", ""))


def _hsection(line: str, cur: str | None) -> str | None:
    sec = _section_of(line)
    return sec or cur


def b04_bistroaix_html(vid: str, raw: bytes) -> list[WineRow]:
    """Bistro Aix: numbered entries 'YEAR Wine by Producer (Region)' + '£price' (bottle only list)."""
    lines = _html_lines(raw)
    rows, section, started, skip = [], None, False, False
    entry = re.compile(r"^(?:(?P<y>(?:19|20)\d{2}|NV)\s+)?(?P<w>.+?)\s+by\s+(?P<p>.+?)(?:\s*\((?P<r>[^)]+)\))?$")
    for i, s in enumerate(lines):
        if not started:
            if s == "Champagne" and i + 1 < len(lines) and lines[i + 1] == "1":
                started, section = True, "Sparkling"
            continue
        if re.match(r"(?i)^(dessert wines|digestifs|hot drinks|sweet)", s):
            skip = True
            continue
        if re.match(r"(?i)^(white|red|orange|ros[eé]|champagne|cr[eé]mant|sparkling)", s) and len(s) < 40:
            section, skip = _section_of(s) or ("Red" if "pape" in s.lower() else section), False
            continue
        if s.lower().startswith("châteauneuf du pape") and len(s) < 25:
            section = "Red"
            continue
        m = entry.match(s)
        if skip or not m or i + 1 >= len(lines) or not (lines[i - 1].isdigit() or ";" not in s and len(s) < 110 and not re.search(r"\b(?:this|from|the|its)\b", s[:30], re.I)):
            continue
        price = _hprice(lines[i + 1])
        if price is None or price < 18 or re.search(r"\b(?:37\.?5|50) ?cl\b|magnum", s, re.I):
            continue
        rows.append(_row(vid, section, m.group("w"), m.group("p"), s, price,
                         vintage=int(m.group("y")) if m.group("y") and m.group("y") != "NV" else None))
    return _dedupe(rows)


def b04_samsriverside_html(vid: str, raw: bytes) -> list[WineRow]:
    """Sam's Riverside: 'Wine • Region • YEAR' then 'Bottle (750ml):' '£80' 'Glass (125ml):' '£14'."""
    lines = _html_lines(raw)
    rows, section, skip = [], None, False
    for i, s in enumerate(lines):
        if i + 2 < len(lines) and lines[i + 1].startswith("Bottle (750ml)"):
            price = _hprice(lines[i + 2])
            if skip or price is None or price < 18:
                continue
            parts = [p.strip() for p in s.split("•")]
            vint = next((int(p) for p in parts if re.fullmatch(r"(?:19|20)\d{2}", p)), None)
            name = parts[0]
            name, v2 = strip_vintage(name)
            prod = parts[1] if len(parts) > 2 and not re.fullmatch(r"(?:19|20)\d{2}", parts[1]) else None
            if prod and (_n(prod.split(",")[0]) in REGIONS | COUNTRIES or REGION_RX.search(prod)):
                prod = None
            rows.append(_row(vid, section, name, prod, s, price, vintage=vint or v2))
            continue
        if _hprice(s) is not None or s.endswith(":") or s == "-":
            continue
        if len(s) < 40 and not "•" in s:
            if re.search(r"(?i)sweet|dessert|port|sherry|fortified|non.?alc|alcohol.?free|by the glass|magnum|half", s):
                skip = True
            elif _section_of(s):
                section, skip = _section_of(s), False
    return _dedupe(rows)


def b04_stjohn_html(vid: str, raw: bytes) -> list[WineRow]:
    """St. JOHN: 'NAME YEAR' / 'Producer, Region' / [glass] bottle [half price]."""
    lines = _html_lines(raw)
    rows, section, skip = [], None, False
    i = 0
    while i < len(lines):
        s = lines[i]
        if (i + 2 < len(lines) and _hprice(s) is None and _hprice(lines[i + 1]) is None
                and _hprice(lines[i + 2]) is not None and re.search(r"(?:(?:19|20)\d{2}|NV|BIB)$", s)):
            prices, j = [], i + 2
            while j < len(lines) and (_hprice(lines[j]) is not None or lines[j].lower() in ("half", "magnum")):
                if lines[j].lower() in ("half", "magnum"):
                    j += 2                                  # skip the half/magnum price
                    continue
                prices.append(_hprice(lines[j]))
                j += 1
            if prices and prices[-1] >= 18 and not skip and not s.endswith("BIB"):
                name, vint = strip_vintage(s)
                prod = lines[i + 1].split(",")[0].strip()
                if _n(prod) in REGIONS or REGION_RX.fullmatch(prod) or re.match(r"(?i)saint|st[ .-]|pessac|margaux|pauillac|pomerol", prod):
                    prod = None                             # Bordeaux: 'La Dame d'Angludet' / 'Margaux'
                rows.append(_row(vid, section, _cap(name), prod, s + " | " + lines[i + 1], prices[-1], vintage=vint))
            i = j
            continue
        if len(s) < 30 and _hprice(s) is None and s not in ("Glass", "Bottle", "half"):
            if re.search(r"(?i)sweet|dessert|port|sherry|madeira|fortified|aperitif|digestif|beer|cider|spirit", s):
                skip = True
            elif _section_of(s):
                section, skip = _section_of(s), False
        i += 1
    return _dedupe(rows)


def b04_lsc_html(vid: str, raw: bytes) -> list[WineRow]:
    """London Steakhouse Co.: 'Wine' / 'YEAR · Country' / ['150ml £x'] / '£bottle'."""
    lines = _html_lines(raw)
    rows, section, skip = [], None, False
    i = 0
    while i < len(lines):
        s = lines[i]
        if (i + 2 < len(lines) and re.match(r"^(?:(?:19|20)\d{2}|NV)\b", lines[i + 1])
                and _hprice(s) is None):
            j, price = i + 2, None
            while j < len(lines) and (re.match(r"^\d+\s?(?:ml|cl)\b", lines[j], re.I) or _hprice(lines[j]) is not None):
                if _hprice(lines[j]) is not None:
                    price = _hprice(lines[j])
                j += 1
            if price and price >= 18 and not skip:
                y = re.match(r"^((?:19|20)\d{2})", lines[i + 1])
                rows.append(_row(vid, section, s, None, s + " | " + lines[i + 1], price,
                                 vintage=int(y.group(1)) if y else None))
            i = j
            continue
        if len(s) < 40:
            if re.search(r"(?i)sweet|dessert|port\b|sherry|fortified|flight|by the glass\b|magnum|half", s):
                skip = True
            elif _section_of(s) or re.search(r"(?i)^fine wines?$", s):
                section, skip = _section_of(s) or section, False
        i += 1
    return _dedupe(rows)


REGION_IMPORTERS.update({
    "b04_bistroaix_html": b04_bistroaix_html,
    "b04_samsriverside_html": b04_samsriverside_html,
    "b04_stjohn_html": b04_stjohn_html,
    "b04_lsc_html": b04_lsc_html,
})


def _join_prices(lines: list[str]) -> list[str]:
    """HTML lists with each price on its own line: glue the bare numbers to the line before."""
    out: list[str] = []
    for s in lines:
        if out and re.fullmatch(r"(?:£\s?)?\d{1,4}(?:[.,]\d{1,2})?", s) and not re.fullmatch(r"(?:19|20)\d{2}", s):
            out[-1] += " " + s.replace("£", "")
        else:
            out.append(s)
    return out


def b04_html_join(vid: str, raw: bytes) -> list[WineRow]:
    return _engine(vid, _join_prices(_html_lines(raw)), _auto)


REGION_IMPORTERS["b04_html_join"] = b04_html_join


def b04_sinabro_html(vid: str, raw: bytes) -> list[WineRow]:
    """Sinabro: 'Wine, Producer YEAR Region/ Grapes glass / bottle' (grapes after the slash dropped)."""
    def split(body: str) -> tuple[str, str | None]:
        return _auto(re.split(r"\s*/\s*", body)[0])
    return _engine(vid, _html_lines(raw), split, start=r"^SPARKLING$")


REGION_IMPORTERS["b04_sinabro_html"] = b04_sinabro_html


OPSO_LEAD = {"greece", "france", "italy", "spain", "portugal", "austria", "hungary", "germany", "n.zealand", "usa",
             "lebanon", "macedonia", "aegean", "peloponnese", "crete", "thrace", "sterea", "attica", "epirus",
             "thessaly", "ionian", "drama", "amyntaio", "florina", "siatista", "naoussa", "evia", "tinos",
             "avdira", "achinos", "burgundy", "bordeaux", "loire", "rhone", "rhône", "champagne", "marlborough",
             "wachau", "tokaji", "piedmont", "tuscany", "rioja", "mantinia", "nemea", "kefalonia"}


def _opso_split(body: str) -> tuple[str, str | None]:
    """OPSO / Kima: 'Country Region Wine, Producer' — the leading geography words are dropped."""
    toks = body.split()
    k = 0
    while k < min(3, len(toks) - 1) and _n(toks[k]).strip(",") in {_n(x) for x in OPSO_LEAD}:
        k += 1
    if k and toks[k - 1].lower() == "champagne" and not re.search(r",", " ".join(toks[k:])):
        return " ".join(toks[k:]), None
    return _wp(" ".join(toks[k:]))


REGION_IMPORTERS["b04_opso_pdf"] = _simple(_opso_split, "raw")
