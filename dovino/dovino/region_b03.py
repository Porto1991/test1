"""Importers for batch 03 of Paolo's list of 12/2026: London restaurants and pubs (census n 1307-1365).
Sources are in sources_b03.json (ids ``n<n>_<slug>``, "currency": "GBP").

Almost every venue publishes a text PDF with one wine per line, laid out the British way:

    2022   Meursault 'Les Tillets', Domaine Roulot, Burgundy, France          176
    Pinot Noir, Roncier, Louis Tramier & Fils ve      Burgundy, France     6.5    8.5    38

so one engine (``_lines``) reads them all and a small per-venue config (``CFG``) says where the bottle list
starts and stops, which sections to skip (by the glass, Coravin, halves, magnums, sake, spirits... as Paolo asked),
which price column is the bottle price and whether the producer comes before or after the wine.

Row rules (all venues):
* vintage: leading ``2019`` / ``NV`` or a ``'19`` / ``2019`` inside the name; removed from the name.
* price: last price column of the line (``£1,250.00``, ``1,250``, ``95``), pounds as printed.
* producer: the comma part after the wine once trailing region/country parts are moved to ``region``
  (``Meursault, Domaine Roulot, Burgundy, France`` -> wine Meursault, producer Domaine Roulot);
  venues printing ``Producer, Wine`` set ``order: "pw"``. Bordeaux ``Château X, Pauillac`` -> producer Château X.
* section: last colour/category heading (Sparkling, White, Red, Rosé, Sweet...) + the region heading under it.
* anything not 750 ml (magnum, half bottle, 50 cl, litre) is dropped unless the config keeps magnums.
"""
from __future__ import annotations

import re

from .importers import pdf_to_text
from .model import WineRow
from .textutil import clean_space
from .winecat import wine_cat

# --------------------------------------------------------------------------- lexicons
COUNTRIES = (r"francia|spagna|germania|portogallo|grecia|ungheria|slovenia|croazia|georgia|libano|resto del mondo|"
             r"france|italy|italia|spain|espa[ñn]a|portugal|germany|austria|england|english|uk|united kingdom|wales|scotland|"
             r"usa|u\.s\.a?\.?|u\.s\.|united states|america|australia|new zealand|n\.?z\.?|south africa|s\.? ?africa|"
             r"argentina|chile|greece|hungary|lebanon|georgia|slovenia|croatia|japan|china|canada|uruguay|switzerland|"
             r"israel|mexico|moldova|romania|bulgaria|turkey|armenia|cyprus|luxembourg|india|brazil|peru|serbia|"
             r"north macedonia|macedonia|czech republic|slovakia|tasmania")
REGIONS = (r"bordeaux|burgundy|bourgogne|rh[ôo]ne(?: valley)?|northern rh[ôo]ne|southern rh[ôo]ne|loire(?: valley)?|alsace|"
           r"provence|languedoc(?:-roussillon)?|roussillon|jura|savoie|beaujolais|south[- ]west(?: france)?|sud[- ]ouest|"
           r"corsica|corse|champagne|"
           r"tuscany|toscana|piedmont|piemonte|piemont|veneto|sicily|sicilia|sardinia|sardegna|campania|puglia|apulia|"
           r"lombardy|lombardia|friuli(?:[- ]venezia[- ]giulia)?|alto[- ]adige|s[üu]dtirol|trentino(?:[- ]alto[- ]adige)?|"
           r"marche|le marche|abruzzo|umbria|lazio|emilia[- ]romagna|liguria|basilicata|calabria|molise|"
           r"valle d.aosta|aosta valley|aosta|"
           r"catalonia|catalunya|castilla y le[óo]n|castilla[- ]la mancha|la mancha|galicia|navarra|aragon|andalucia|"
           r"canary islands|mallorca|"
           r"napa(?: valley)?|sonoma(?: county| coast)?|california|oregon|willamette valley|washington(?: state)?|"
           r"santa barbara|sta\.? rita hills|st\.? rita hills|santa rita hills|central coast|paso robles|"
           r"santa cruz mountains|finger lakes|new york|mendocino|russian river(?: valley)?|anderson valley|"
           r"marlborough|central otago|hawke.?s bay|martinborough|nelson|waipara|canterbury|gisborne|wairarapa|"
           r"barossa(?: valley)?|eden valley|mclaren vale|margaret river|yarra valley|adelaide hills|clare valley|"
           r"hunter valley|coonawarra|mornington peninsula|victoria|south australia|western australia|geelong|"
           r"heathcote|beechworth|great southern|"
           r"stellenbosch|swartland|elgin|hemel[- ]en[- ]aarde|walker bay|franschhoek|paarl|western cape|"
           r"constantia|cape town|robertson|tulbagh|breedekloof|darling|"
           r"mendoza|uco valley|valle de uco|salta|patagonia|maipo(?: valley)?|casablanca(?: valley)?|"
           r"colchagua(?: valley)?|maule|itata|bio[- ]bio|aconcagua|"
           r"sussex|west sussex|east sussex|kent|hampshire|essex|cornwall|surrey|dorset|norfolk|devon|"
           r"mosel|rheingau|pfalz|nahe|rheinhessen|baden|franken|wachau|kamptal|kremstal|burgenland|"
           r"steiermark|styria|wagram|douro|d[ãa]o|alentejo|vinho verde|bairrada|madeira|lisboa|tejo|"
           r"tokaj|santorini|naoussa|nemea|crete|peloponnese|bekaa(?: valley)?|kakheti|"
           r"aube|c[ôo]te des bar|montagne de reims|c[ôo]te des blancs|vall[ée]e de la marne|reims|epernay|[ée]pernay|a[ÿy]|"
           r"south of france|southern france|pays d.oc|"
           r"ontario|niagara|british columbia|okanagan|ningxia|istria|r[ií]as baixas|valdeorras|ribeira sacra|bierzo|"
           r"lebanon|bekka|yamanashi|hokkaido|campania|etna|collio|langhe|"
           r"columbia valley|walla walla|sonoma county|santa cruz|monterey|lodi|"
           r"swartland|cape south coast|wellington|"
           r"valle de guadalupe|baja california")
REGION_RX = re.compile(rf"^(?:{COUNTRIES}|{REGIONS})$", re.I)
# a column after the wine that only holds 'Region, Country' / 'Country'
REGION_COL_RX = re.compile(rf"^(?:(?:[\w'’.\- ]+,\s*)?(?:{COUNTRIES}|{REGIONS}))$", re.I)

CAT_RX = [  # heading -> category word kept in `section`
    ("Orange", re.compile(r"\borange|skin.?contact|\bamber\b", re.I)),
    ("Sparkling", re.compile(r"sparkling|\bbolle\b|\bbulles?\b|champagne|bubbl|fizz|spumant|bollicin|cr[ée]mant|franciacorta|"
                             r"metodo classico|prosecco|cava\b|pet.?nat|english sparkling", re.I)),
    ("Sweet", re.compile(r"sweet|dessert|dolci|vini dolci|pudding|sticky|stickies|vin doux|botrytis", re.I)),
    ("Fortified", re.compile(r"fortified|sherry|\bport\b|madeira|marsala", re.I)),
    ("Rosé", re.compile(r"\bros[ée]s?\b|\bros[ée]wines?|\brosato\b|\brosati\b|\bpink\b", re.I)),
    ("Red", re.compile(r"\breds?\b|\bredwines?|\brossi?\b|\brosso\b|\brouges?\b|vini rossi", re.I)),
    ("White", re.compile(r"\bwhites?\b|\bwhitewines?|\bbianchi\b|\bbianco\b|\bblancs?\b|vini bianchi", re.I)),
]
DEFAULT_SKIP = (r"by ?the ?glass|by ?glass|\bglass|al calice|calici|coravin|carafe|caraffa|half bottle|halves|"
                r"\b37\.?5 ?cl\b|\b375 ?ml\b|magnums?\b|large formats?|big bottles|jeroboam|\bsak[ée]\b|cocktail|spirits|"
                r"\bbeers?\b|\bciders?\b|non.?alcoholic|alc\w*\s?.?\s?free|low (?:&|and) no|\bno (?:&|and) low|soft drinks|"
                r"mocktail|aperitif|aperitivi|digestif|whisk|cognac|armagnac|\bgin\b|vodka|\brum\b|tequila|mezcal|"
                r"grappa|liqueur|amari\b|vermouth|baijiu|shochu|umeshu|\btea\b|coffee|by the bottle\s*&\s*glass")
NOT_FORMAT_RX = re.compile(r"\bmagnums?\b|\bjeroboam\b|\bmethuselah\b|\bnebuchadnezzar\b|\bimperial\b|\brehoboam\b|"
                           r"\b1\.5 ?l(?:t|tr|itre)?\b|\b150 ?cl\b|\b1500 ?ml\b|\b3 ?l\b|\b300 ?cl\b|\bdouble magnum\b|"
                           r"\bhalf(?: bottle)?\b|\b37\.?5 ?cl\b|\b375 ?ml\b|\b50 ?cl\b|\b500 ?ml\b|\b1 ?l(?:itre)?\b|"
                           r"\b100 ?cl\b|\b62\.?5 ?cl\b|\b20 ?cl\b|\b187 ?ml\b|\b10 ?cl\b|\b25 ?cl\b|\b35 ?cl\b|\bbag in box\b|"
                           r"\b1 ?litre\b|\bpot\b|\b(?:1\.5|3|4\.5|5|6|9|12|15|18|1) ?(?:l|lt|ltr|litres?)\b", re.I)
GLASS_ONLY_RX = re.compile(r"(?i)glass")
FORMAT_SKIP_RX = re.compile(r"(?i)half|magnum|large|coravin|carafe|sak[ée]|cocktail|spirit|beer|alcohol")
MAGNUM_RX = re.compile(r"\bmagnums?\b|\b1\.5 ?l(?:t|tr|itre)?\b|\b150 ?cl\b|\b1500 ?ml\b", re.I)
NOT_WINE_NAME_RX = re.compile(r"www\.|\.com\b|@|\bsak[ée]\b|junmai|ginjo|daiginjo|nigori|\bcider\b|\bbeer\b|\blager\b|\bipa\b|\bale\b|"
                              r"\bwhisk(?:e)?y\b|\bcognac\b|\bvodka\b|\bgin\b|\brum\b|\btequila\b|\bmezcal\b|\bgrappa\b|"
                              r"alcohol[- ]free|non[- ]alcoholic|\b0\.0\b|\b0%|\bmocktail\b|\bjuice\b|\bwater\b|\bsoda\b|"
                              r"\btonic\b|\bkombucha\b|\bliqueur\b|\bamaro\b|\bvermouth\b|\bcalvados\b|\barmagnac\b|"
                              r"\bbaijiu\b|\bshochu\b|\bumeshu\b|\bcocktail\b|\bspritz\b|\bnegroni\b|\bmartini\b|"
                              r"\bespresso\b|\bcoffee\b|\btea\b|\bbottled\b", re.I)
FORTIFIED_NAME_RX = re.compile(r"\bport\b|\bporto\b|\btawny\b|\bLBV\b|\bsherry\b|\bfino\b|\bmanzanilla\b|\bamontillado\b|"
                               r"\boloroso\b|palo cortado|pedro xim[ée]nez|\bPX\b|\bmadeira\b|\bmarsala\b|\bmalmsey\b|"
                               r"\bsercial\b|\bverdelho\b.*madeira|\bbual\b|\bboal\b|\bbanyuls\b|\bmaury\b|\brasteau\b.*vdn|"
                               r"\bvin doux naturel\b|\brivesaltes\b|\bpommeau\b|\bmistelle\b|\bratafia\b", re.I)

YEAR = r"(?:19[2-9]\d|20[0-2]\d)"
LEAD_VINT_RX = re.compile(rf"^\s*(?P<v>{YEAR}|N\.?V\.?|M\.?V\.?)\b[\s\-–—.,:]*", re.I)
YEAR_IN_RX = re.compile(rf"(?<![\d/.,£])({YEAR})(?![\d/])")
SHORT_YEAR_RX = re.compile(r"(?<![\w])[’'‘`](\d{2})(?![\d\w])")
NV_RX = re.compile(r"(?<![\w])(?:N\.?V\.?|M\.?V\.?)(?![\w])")
PRICE_TOK = r"£?\s?\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|£?\s?\d{1,5}(?:\.\d{1,2})?"
TAIL_PRICES_RX = re.compile(rf"(?:(?:^|\s+)(?:{PRICE_TOK}))+\s*$")
PRICE_PIECE_RX = re.compile(rf"(?:^|\s+)({PRICE_TOK})\s*$")


def _tail(line: str) -> tuple[str, list[float], str]:
    """(body, prices left to right, tail text): price columns at the end of the line; a bare year stops the tail."""
    body, toks = line.rstrip(), []
    while True:
        m = PRICE_PIECE_RX.search(body)
        if not m:
            break
        tok = m.group(1)
        if "£" not in tok and re.fullmatch(YEAR, tok.strip()):
            break
        toks.insert(0, tok)
        body = body[:m.start()]
    prices = [p for p in (_price(t) for t in toks) if p is not None]
    return body, prices, " ".join(toks)
TOKEN_RX = re.compile(PRICE_TOK)
MARKERS_RX = re.compile(r"(?:\s+(?:ve|v|vg|veg|vegan|o|org|b|bio|n|\(v\)|\(ve\)|\(vg\)|\(o\)|\(b\)|\(n\)|\*+|†|‡|•|"
                        r"[ⓥⓋⓄⓑⓞⓔ]|🌱|🌿|ⓞ|Ⓥ|Ⓞ|Ⓑ|ⓝ|Ⓝ|ʋ|bd|\(bd\)|\(org\)|\(bio\)))+\s*$", re.I)
HEADING_JUNK_RX = re.compile(r"\b(?:bottles?|btl|\d+(?:\.\d+)? ?(?:ml|cl|l)|price|£)(?!\w)", re.I)
FORMAT_HEAD_RX = re.compile(r"(?<![\d.])(?:37\.5|375|50|500|150|1\.5|12\.5|17\.5|125|175|250|100|187) ?(?:cl|ml|l|ltr|litre)\b", re.I)
GRAPES_RX = re.compile(r"(?i)\b(?:chardonnay|pinot|sauvignon|riesling|syrah|shiraz|merlot|cabernet|grenache|garnacha|malbec|"
                       r"chenin|gamay|nebbiolo|sangiovese|tempranillo|viognier|zinfandel|semillon|s[ée]millon|gr[üu]ner|"
                       r"albari[ñn]o|assyrtiko|carignan|cinsault|mourv[èe]dre|blend|cuv[ée]e|meunier|bacchus|"
                       r"gew[üu]rztraminer|furmint|verdejo|godello|mencia|touriga|pinotage|carmen[èe]re|petit verdot)\b")


def _price(tok: str) -> float | None:
    t = tok.replace("£", "").replace(",", "").strip()
    try:
        return float(t)
    except ValueError:
        return None


def _spaced(s: str) -> str:
    """'W HI TE  W I N E S' (letter-spaced headings) -> 'WHITE WINES'."""
    out = []
    for chunk in re.split(r"\s{2,}", s.strip()):
        toks = chunk.split()
        ones = sum(len(t) == 1 for t in toks)
        if len(toks) >= 3 and sum(len(t) <= 3 for t in toks) * 2 >= len(toks) and (ones >= 2 or ones and len(toks) >= 4) \
                or len(toks) >= 3 and all(len(t) <= 3 for t in toks) and ones:
            chunk = "".join(toks)
        out.append(chunk)
    return " ".join(out)


def _vintage(text: str) -> tuple[str, int | None, bool]:
    """(text without vintage, vintage, is_nv)"""
    m = LEAD_VINT_RX.match(text)
    if m:
        v = m.group("v")
        rest = text[m.end():]
        if v[0].isdigit():
            return rest, int(v), False
        return rest, None, True
    m = None
    for m in YEAR_IN_RX.finditer(text):
        pass
    if m:
        return (text[:m.start()] + " " + text[m.end():]), int(m.group(1)), False
    m = None
    for m in SHORT_YEAR_RX.finditer(text):
        pass
    if m:
        y = int(m.group(1))
        return (text[:m.start()] + " " + text[m.end():]), (2000 + y if y <= 27 else 1900 + y), False
    m = NV_RX.search(text)
    if m:
        return (text[:m.start()] + " " + text[m.end():]), None, True
    return text, None, False


def _tidy(s: str) -> str:
    s = clean_space(s.replace("\u200b", " ").replace("\t", " "))
    s = re.sub(r"\s+([,.;:])", r"\1", s)
    s = re.sub(r"\(\s*\)", "", s)
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*/]+|[\s,;:–—\-|·•*/]+$", "", s))


BORDEAUX_HOUSE = re.compile(r"^(?:ch[âa]teau|ch\.|clos|vieux ch[âa]teau|domaine de|dom\. de)\b", re.I)
HOUSE_START = re.compile(r"^(?:ch[âa]teau|ch\.|domaine|dom\.|maison|bodegas?|quinta|weingut|tenuta|castello|"
                         r"fattoria|podere|cantina|cantine|azienda|clos|herdade|ca'|cascina|schloss)\b", re.I)
APPELLATION_RX = re.compile(r"^(?:sauternes|barsac|pauillac|margaux|saint[- ]julien|st\.?[- ]julien|saint[- ]est[èe]phe|"
                            r"st\.?[- ]est[èe]phe|pomerol|lalande[- ]de[- ]pomerol|saint[- ][ée]milion(?: grand cru)?|"
                            r"st\.?[- ][ée]milion(?: grand cru)?|pessac[- ]l[ée]ognan|haut[- ]m[ée]doc|m[ée]doc|listrac(?:[- ]m[ée]doc)?|"
                            r"moulis(?:[- ]en[- ]m[ée]doc)?|graves|fronsac|c[ôo]tes de bourg|blaye|entre[- ]deux[- ]mers|"
                            r"dry creek(?: valley)?|alexander valley|carneros|santa lucia highlands|"
                            r"rioja(?: alavesa| alta)?|ribera del duero|priorat|toro|bierzo|r[ií]as baixas|rueda|jerez|"
                            r"valdej[aá]lon|montsant|pened[eè]s|"
                            r"mendoza|stellenbosch|swartland|barossa(?: valley)?|marlborough|central otago)$", re.I)
WINE_WORDS = re.compile(r"^(?:(?:extra |ultra )?brut(?: nature| reserve| r[ée]serve| ros[ée]| zero| sauvage| tradition)?|"
                        r"r[ée]serve(?: brut)?|reserva|riserva|gran reserva|crianza|ros[ée]|blanc|rouge|bianco|rosso|"
                        r"blanc de blancs|blanc de noirs|grand cru|1er cru|premier cru|trocken|vieilles vignes|classico|"
                        r"superiore|cuv[ée]e(?: [\w’']+)?|demi[- ]sec|sec|doux|extra dry|dosage z[ée]ro|pas dos[ée]|"
                        r"millesime|mill[ée]sim[ée]|vintage|non[- ]vintage|late harvest|grande cuv[ée]e|"
                        r"brut nature|zero dosage|ros[ée] brut|blanc de blancs brut|premier cru brut|grand cru brut|"
                        r"(?:brut |extra brut )?(?:ros[ée]|blanc de blancs|blanc de noirs)|\d+(?:st|nd|rd|th)? edition|"
                        r"edition \d+|grand cru blanc de blancs(?: brut)?)$", re.I)
QUOTE_TAIL_RX = re.compile(r"^(?P<w>.*[’'‘\"”](?:\s*(?:riserva|reserva|grand cru|1er cru|brut))?)\s+(?P<p>[A-ZÀ-Ý][\w&.’'\- ]{2,40})$")


def _guess_producer(wine: str) -> tuple[str, str | None]:
    """no comma: 'Chardonnay 'Les Noisetiers' Kistler Vineyards' -> producer after the quoted name, else a known name."""
    m = QUOTE_TAIL_RX.match(wine)
    if m and not re.search(r"(?:^|\s)[dlDL][’'‘]$", m.group("w")) and not WINE_WORDS.match(m.group("p").strip()) and not REGION_RX.match(m.group("p").strip()) \
            and not re.search(r"(?i)\b(?:riserva|reserva|brut|cru|vintage|rosso|bianco|rouge|blanc|ros[ée]|doc|docg|igt)\b",
                              m.group("p")) and not GRAPES_RX.search(m.group("p")):
        return _tidy(m.group("w")), _tidy(m.group("p"))
    try:
        from .producers import guess
        g = guess(wine)
    except Exception:                           # noqa: BLE001
        g = None
    return wine, g


GRAPE_WORDS = set("""chardonnay pinot noir gris grigio blanc bianco nero meunier sauvignon cabernet franc merlot syrah shiraz
riesling grenache garnacha malbec chenin gamay nebbiolo sangiovese tempranillo viognier zinfandel semillon sémillon
grüner gruner veltliner albariño albarino assyrtiko carignan cinsault mourvèdre mourvedre gewurztraminer gewürztraminer
furmint verdejo godello mencia touriga nacional pinotage carmenère carmenere petit verdot petite sirah bacchus vermentino
trebbiano fiano falanghina aglianico barbera dolcetto primitivo négrette marsanne roussanne picpoul muscat moscato
torrontés torrontes tannat zweigelt blaufränkisch blaufrankisch rosé rose noirs blancs de &""".split())
SPARKLING_TAIL_RX = re.compile(r"(?i)\b(?:brut|cuv[ée]e|blanc de|ros[ée]|extra|mill[ée]sim|vintage|r[ée]serve|grand cru|"
                               r"premier cru|1er cru|dosage|nature|zero|z[ée]ro|sec\b|demi)")


def _grape_only(s: str) -> bool:
    toks = re.sub(r"[/,]", " ", s.lower()).split()
    return bool(toks) and all(t in GRAPE_WORDS for t in toks)


def _split(text: str, order: str, cat: str = "") -> tuple[str, str | None, str | None]:
    """'Meursault 'Tillets', Roulot, Burgundy, France' -> (wine, producer, region)."""
    parts = [p.strip() for p in re.split(r",\s*", text) if p.strip()]
    region: list[str] = []
    while len(parts) > 1 and (REGION_RX.match(parts[-1].strip(" .")) or APPELLATION_RX.match(parts[-1].strip(" ."))):
        region.insert(0, parts.pop())
    reg = ", ".join(region) or None
    if not parts:
        return text, None, reg
    if len(parts) == 1:
        if order == "none":
            return parts[0], None, reg
        w, p = _guess_producer(parts[0])
        return w, p, reg
    if order == "none":
        return ", ".join(parts), None, reg
    if order == "pw":
        if WINE_WORDS.match(parts[0]):
            return ", ".join(parts[:-1]), parts[-1], reg
        return ", ".join(parts[1:]), parts[0], reg
    if len(parts) >= 3 and WINE_WORDS.match(parts[-1]):
        # 'Champagne Réserve, Charles Heidsieck, Brut' : style at the end
        w = ", ".join(parts[:-2]) + " " + parts[-1]
        p = parts[-2]
        if re.match(r"^[‘'’\"]", p):
            w2, p2 = _guess_producer(p)
            if p2 and w2 != p:
                return f"{', '.join(parts[:-2])} {w2} {parts[-1]}", p2, reg
        return w, p, reg
    if len(parts) == 2 and BORDEAUX_HOUSE.match(parts[0]) and not HOUSE_START.match(parts[1]):
        return f"{parts[0]} {parts[1]}", parts[0], reg
    if re.match(r"^[‘'’\"]", parts[-1]):
        w, p = _guess_producer(parts[-1])
        if p and w != parts[-1]:
            return ", ".join(parts[:-1]) + " " + w, p, reg
    if WINE_WORDS.match(parts[-1]) or re.match(r"^[‘'’\"]", parts[-1]) or (_grape_only(parts[-1]) and not _grape_only(parts[0])) \
            or (cat == "Sparkling" and len(parts) == 2 and SPARKLING_TAIL_RX.search(parts[-1])
                and not SPARKLING_TAIL_RX.search(parts[0])):
        # 'Pol Roger, Reserve Brut' / 'Ridge, 'Montebello'' : producer first
        return ", ".join(parts[1:]), parts[0], reg
    if HOUSE_START.match(parts[0]) and not HOUSE_START.match(parts[-1]) and len(parts) == 2 \
            and len(parts[1].split()) <= 4 and not re.search(r"['‘’\"]", parts[0]):
        # 'Domaine Leflaive, Puligny-Montrachet' : producer first
        return parts[1], parts[0], reg
    return ", ".join(parts[:-1]), parts[-1], reg


COLOUR_ONLY_RX = re.compile(r"^(?:red|white|ros[ée]|sparkling|orange|amber|sweet)(?: ?wines?)?$", re.I)


def _heading(line: str) -> str | None:
    """A heading line: short, no price, mostly capitals or a category word."""
    s = _spaced(line.strip())
    s = clean_space(HEADING_JUNK_RX.sub(" ", s))
    s = re.sub(r"(?i)\s*\bvintage\s*$", "", s) if not re.fullmatch(r"(?i)\s*(?:non[- ]?)?vintage\s*", s) else s
    s = s.strip(" -–—:|•·/")
    if not s or len(s) > 48 or re.search(r"\d{3,}", s):
        return None
    letters = [c for c in s if c.isalpha()]
    if len(letters) < 3:
        return None
    upper = sum(c.isupper() for c in letters) / len(letters)
    compact = re.sub(r"[\s´`]+", "", s)
    if re.fullmatch(r"(?i)(?:red|white|ros[ée]?|sparkling|sweet|orange|champagne|dessert)s?(?:wines?)?", compact):
        return compact.replace("Ros", "Rosé").replace("ROS", "ROSÉ") if re.fullmatch(r"(?i)ros", compact) else compact
    if upper > 0.8 or MIXED_HEAD_RX.match(s):
        return s
    return None


MIXED_HEAD_RX = re.compile(r"(?i)^(?:(?:[\w&'’-]+\s+){0,3}?(?:wines?|reds?|whites?|ros[ée]s?|sparkling|champagnes?|bubbles|"
                           r"sweet|dessert|orange|fortified|bianchi|rossi|rosati|bollicine|dolci)"
                           r"(?:\s+(?:wines?|(?:&|and)\s.*))?(?:\s*\(.*\))?|bianco|rosso|blanc|rouge|rosato|(?:bianco|rosato|rosso)\s*&\s*\w+)$")
NEXT_VINT_RX = re.compile(rf"^\s*(?P<g>[^\d£]*?)[,\s]*(?P<v>{YEAR}|NV|N\.V\.)\s*$")


def _split_columns(text: str, col: int) -> str:
    """Two columns in one -layout text: per page, the left column then the right one; centred headings go to both."""
    out = []
    for page in text.split("\f"):
        left, right = [], []
        for line in page.splitlines():
            ln = line.replace("\t", "    ")
            st = ln.strip()
            if st and not _tail(ln)[1] and _heading(ln) and len(st) < 40 and ln.find(st) > col - 30 \
                    and ln.find(st) < col + 5:
                left.append(st)
                right.append(st)
                continue
            k = col
            while 0 < k < len(ln) and not (ln[k - 1] == " " and (k >= len(ln) or ln[k] == " " or ln[k - 2] == " ")):
                k -= 1
                if col - k > 12:
                    k = col
                    break
            left.append(ln[:k])
            right.append(ln[k:])
        out.append("\n".join(left + [""] + right))
    return "\f".join(out)


def _lines(venue_id: str, text: str, cfg: dict) -> list[WineRow]:
    order = cfg.get("order", "wp")
    skip_rx = re.compile(DEFAULT_SKIP + ("|" + cfg["skip"] if cfg.get("skip") else ""), re.I)
    unskip_rx = re.compile(cfg["unskip"], re.I) if cfg.get("unskip") else None
    start_rx = re.compile(cfg["start"], re.I | re.M) if cfg.get("start") else None
    stop_rx = re.compile(cfg["stop"], re.I | re.M) if cfg.get("stop") else None
    drop_rx = re.compile(cfg["drop"], re.I) if cfg.get("drop") else None
    keep_magnum = cfg.get("keep_magnum", False)
    min_price = cfg.get("min_price", 18)
    if start_rx:
        m = start_rx.search(text)
        if m:
            text = text[m.start():]
    if stop_rx:
        m = stop_rx.search(text, 1)
        if m:
            text = text[:m.start()]
    for a, b, *through in cfg.get("cut", []):
        ma = re.search(a, text, re.I | re.M)
        if ma:
            mb = re.search(b, text[ma.end():], re.I | re.M)
            text = text[:ma.start()] + (text[ma.end() + (mb.end() if through else mb.start()):] if mb else "")
    if cfg.get("pre"):
        text = cfg["pre"](text)
    for a, b in cfg.get("replace", {}).items():
        text = text.replace(a, b)
    two_line = cfg.get("two_line", False)
    pending = ""
    head_rx = re.compile(cfg["producer_head"]) if cfg.get("producer_head") else None
    house = None
    rows: list[WineRow] = []
    cat, sub, skipping = cfg.get("cat0", ""), "", False
    seen: set = set()
    if cfg.get("split_col"):
        text = _split_columns(text, cfg["split_col"])
    page_rx = re.compile(cfg["page_cat"], re.M) if cfg.get("page_cat") else None
    lines = []
    for page in text.split("\f"):
        if page_rx:
            mp = page_rx.search(page)
            if mp:
                lines.append("\x00CAT " + next((c for c, rx in CAT_RX if rx.search(mp.group(0))), ""))
        lines.extend(page.splitlines())
    prev_line = before = ""
    for raw in lines:
        if raw.strip():
            prev_line, before = before, (raw if not _tail(raw)[1] else "")
        if raw.startswith("\x00CAT "):
            cat = raw[5:] or cat
            continue
        line = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", raw.replace("\t", "    ").replace("\u200b", "").replace("\xa0", " ")).rstrip()
        if not line.strip():
            continue
        line = re.sub(r"\s*(?:\.\s*){3,}", "    ", line).rstrip()
        if cfg.get("bins"):
            line = re.sub(cfg.get("bins_rx", r"^\s*\d{2,5}\s+(?=\S)"), "", line)
        if cfg.get("strip"):
            line = re.sub(cfg["strip"], "  ", line)
        line = re.sub(r"(?i),?\s*\babv\s*\d+(?:\.\d+)?\s*%", "", line)
        body, prices, tail = _tail(line)
        if head_rx and not prices:
            mh = head_rx.match(line)
            if mh:
                house = _tidy(mh.group("p"))
                continue
        if not prices or not re.search(r"[A-Za-zÀ-ÿ]{3}", body):
            h = _heading(line if not prices else body)
            if cfg.get("next_vintage") and not h and not prices and rows and rows[-1].vintage is None \
                    and NEXT_VINT_RX.match(line) and not rows[-1].flags:
                mv = NEXT_VINT_RX.match(line)
                rows[-1].vintage = int(mv.group("v")) if mv.group("v")[0].isdigit() else None
                rows[-1].grapes = _tidy(mv.group("g")) or None
                rows[-1].flags.append("next")
                continue
            if cfg.get("next_producer") and not h and not prices and rows and "np" not in rows[-1].flags \
                    and re.search(r"[A-Za-zÀ-ÿ]{3}", line) and not re.search(r"[·•]", line):
                npl = _tidy(re.sub(r"\s{2,}", " ", line))
                npl = re.split(r"\s+[–—-]\s+", npl)
                pp = [x.strip() for x in npl[0].split(",") if x.strip()]
                if pp:
                    rows[-1].producer = pp[0]
                    rows[-1].region = ", ".join(pp[1:]) or rows[-1].region
                    if len(npl) > 1:
                        rows[-1].grapes = _tidy(npl[1])
                rows[-1].flags.append("np")
                continue
            if (two_line or cfg.get("wrap")) and not h and not prices:
                pending = clean_space(line) if not (cfg.get("wrap") and pending and re.search(r",\s*$", pending)) \
                    else pending + " " + clean_space(line)
                continue
            if h:
                pending = ""
                hit_cat = next((c for c, rx in CAT_RX if rx.search(h)), None)
                compact = re.sub(r"\s+", "", h)
                if not hit_cat and len(compact) <= 12:
                    hit_cat = next((c for c, rx in CAT_RX if rx.search(compact)), None)
                    if hit_cat:
                        h = compact
                bottle_head = re.search(r"(?i)bottle|\bbtl\b|\b75 ?cl|\b750 ?ml", line + " " + prev_line)
                if ((skip_rx.search(h) and not (bottle_head and GLASS_ONLY_RX.search(h) and not FORMAT_SKIP_RX.search(h)))
                        or (FORMAT_HEAD_RX.search(line) and not bottle_head)) and not (unskip_rx and unskip_rx.search(h)):
                    skipping = True
                    continue
                if skipping and (cfg.get("sticky_skip") or COLOUR_ONLY_RX.match(h)) \
                        and not (unskip_rx and unskip_rx.search(h)):
                    if hit_cat:
                        cat, sub = hit_cat, ""
                    continue
                skipping = False
                if hit_cat:
                    cat = hit_cat
                    rest = clean_space(next(rx for c, rx in CAT_RX if c == hit_cat).sub(" ", h))
                    rest = re.sub(r"(?i)\b(?:wines?|vini|and|&|the|our|list)\b|\(\s*\)", " ", rest).strip(" -–—,&()")
                    sub = clean_space(rest) if len(rest) > 2 else ""
                else:
                    sub = h.title() if h.isupper() else h
                    if cfg.get("reset_cat") and re.search(cfg["reset_cat"], h, re.I):
                        cat = ""
            continue
        if skipping:
            pending = ""
            continue
        prod_line = None
        if cfg.get("wrap") and pending and (not re.search(r"[A-Za-zÀ-ÿ]{3}", re.sub(r"(?i)\babv\b", "", body))):
            body = pending + " " + body
            pending = ""
        if two_line and pending:
            prod_line, body = body, pending
            pending = ""
        # body columns: wine text | region column(s)
        body = re.sub(r"\s(?:ve|v|vg)(?=\s{2,}|\s*$)", " ", body)
        cols = [c.strip() for c in re.split(r"\s{2,}", body.strip()) if c.strip()]
        if not cols:
            continue
        if len(cols) > 1 and re.fullmatch(rf"{YEAR}|N\.?V\.?|M\.?V\.?|\d{{2}}yo", cols[0], re.I):
            cols[0:2] = [cols[0] + " " + cols[1]]
        extra = []
        grapes = None
        if cfg.get("grape_col") and len(cols) > 1 and not REGION_COL_RX.match(cols[-1]):
            grapes = cols.pop()
        while len(cols) > 1 and REGION_RX.match(cols[0].strip(" .")):
            extra.append(cols.pop(0))
        pcol = None
        if cfg.get("producer_col") and len(cols) >= 2 and not prod_line:
            pcol = cols.pop(1)
        if cfg.get("producer_last") and len(cols) >= 2 and not prod_line \
                and not re.fullmatch(rf"{YEAR}|N\.?V\.?", cols[-1]):
            pcol = cols.pop()
        name = cols[0]
        for c in cols[1:]:
            if REGION_COL_RX.match(c.strip(" .")) or (cfg.get("region_cols") and not re.search(r"['‘’]", c)):
                extra.append(c)
            else:
                name += " " + c
        price = prices[cfg.get("price_col", -1)] if len(prices) >= abs(cfg.get("price_col", -1)) else prices[-1]
        if cfg.get("price_col_if_n") and len(prices) in cfg["price_col_if_n"]:
            price = prices[cfg["price_col_if_n"][len(prices)]]
        if price is None or price < min_price or (1950 <= price <= 2030 and "," not in tail and "£" not in tail):
            continue
        full = name + (" " + prod_line if prod_line else "")
        if drop_rx and drop_rx.search(full + " " + sub):
            continue
        fmt = 750
        if NOT_FORMAT_RX.search(full):
            if keep_magnum and MAGNUM_RX.search(full):
                fmt = 1500
            else:
                continue
        if NOT_WINE_NAME_RX.search(full) or (cfg.get("no_fortified") and FORTIFIED_NAME_RX.search(full)):
            continue
        if cfg.get("dash"):
            name = re.sub(r"\s+[-–—]\s+", ", ", name)
        if cfg.get("sep"):
            name = re.sub(cfg["sep"], ", ", name)
        if cfg.get("lead_region"):
            lp = [x.strip() for x in name.split(",")]
            while len(lp) > 2 and REGION_RX.match(lp[0].strip(" .")):
                extra.insert(0, lp.pop(0))
            name = ", ".join(lp)
        name = re.sub(r"(?i)\b(?:disg|d[ée]g)\.?\s*:?\s*\d{1,2}/\d{2,4}", " ", name)
        mt = re.search(rf",\s*({YEAR}|NV)\s*,\s*([^,\d]+)$", name)
        if mt:
            extra.append(mt.group(2).strip())
            name = name[:mt.start()] + ", " + mt.group(1)
        name, vintage, _nv = _vintage(name)
        name = MARKERS_RX.sub("", _tidy(name))
        if fmt == 1500:
            name = _tidy(MAGNUM_RX.sub(" ", name))
        if cfg.get("fix"):
            name = cfg["fix"](name)
        mrx = re.match(cfg["name_rx"], name) if cfg.get("name_rx") else None
        if mrx:
            gd = mrx.groupdict()
            wine = _tidy(" ".join(x for x in (gd.get("w"), gd.get("w2")) if x))
            producer, region = _tidy(gd.get("p") or "") or None, _tidy(gd.get("r") or "") or None
            grapes = _tidy(gd.get("g") or "") or grapes
        elif prod_line is not None:
            pl = MARKERS_RX.sub("", _tidy(re.sub(r"\s{2,}", ", ", prod_line.strip())))
            pparts = [x.strip() for x in pl.split(",") if x.strip()]
            while len(pparts) > 1 and re.match(r"^[‘'’\"]", pparts[0]):
                name = f"{name} {pparts.pop(0)}"
            wine, producer, region = name, (pparts[0] if pparts else None), ", ".join(pparts[1:]) or None
            if producer and (REGION_RX.match(producer) or APPELLATION_RX.match(producer)
                             or re.search(r"(?i)\bcru\b|class[ée]", producer)):
                producer, region = (re.match(r"(?i)(ch[âa]teau [^,]+)", wine).group(1)
                                    if re.match(r"(?i)ch[âa]teau ", wine) else None), pl
        elif house:
            hp = [x.strip() for x in name.split(",") if x.strip()]
            wine, producer, region = hp[0] if hp else name, house, None
            grapes = ", ".join(hp[1:]) or grapes
        elif pcol is not None:
            pp = [x.strip() for x in pcol.split(",") if x.strip()]
            wine, producer, region = name, pp[0], ", ".join(pp[1:]) or None
            if REGION_COL_RX.match(pcol):
                wine, producer, region = *_split(name, order, cat)[:2], pcol
            elif APPELLATION_RX.match(pp[0]) or re.search(r"(?i)\bcru\b|class[ée]|\b(?:AOC|IGP|IGT|DOC|DOCG)\b", pp[0]):
                producer, region = (re.match(r"(?i)(ch[âa]teau [^,]+)", wine).group(1)
                                    if re.match(r"(?i)ch[âa]teau ", wine) else None), pcol
        else:
            wine, producer, region = _split(name, order, cat)
        wine = _tidy(MARKERS_RX.sub("", _tidy(wine)))
        producer = _tidy(MARKERS_RX.sub("", producer)) if producer else None
        if extra:
            region = ", ".join(x for x in [region, *extra] if x)
        if not re.search(r"[A-Za-zÀ-ÿ]{3}", wine) or len(wine) > 140 or REGION_RX.match(wine) \
                or re.fullmatch(r"(?i)(?:fortified|sweet|dessert|red|white|ros[ée]|sparkling|champagne|orange)(?: wines?)?", wine):
            continue
        c2 = cat
        if cat in ("Sparkling", "Rosé") and wine_cat(None, wine) in ("w", "r"):
            c2 = {"w": "White", "r": "Red"}[wine_cat(None, wine)]
        section = clean_space(f"{c2} {sub}") if cfg.get("with_sub", True) else c2
        if cfg.get("section_fn"):
            section = cfg["section_fn"](cat, sub, wine)
        if cfg.get("need_producer") and not producer:
            continue
        k = (wine.lower(), (producer or "").lower(), vintage, fmt)
        if k in seen and cfg.get("dedupe", True):
            continue
        seen.add(k)
        rows.append(WineRow(venue_id, section or "Wine", wine, producer, vintage, fmt, price_bottle=price,
                            region=_tidy(region) if region else None, grapes=grapes, raw=clean_space(line)))
    return rows


def _pdf_columns(raw: bytes, cuts: tuple[float, ...] = (0.5,), pages: str = "") -> str:
    """pdftotext -layout of each page cut in vertical strips (two-column lists): left strip, then right strip."""
    import subprocess
    import tempfile
    out: list[str] = []
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        info = subprocess.run(["pdfinfo", "-f", "1", "-l", "999", f.name], capture_output=True, check=False)
        sizes = re.findall(r"Page\s+\d+ size:\s+([\d.]+) x ([\d.]+)", info.stdout.decode("utf-8", "replace"))
        for i, (w, h) in enumerate(sizes, 1):
            w, h = float(w), float(h)
            edges = [0.0, *cuts, 1.0]
            for a, b in zip(edges, edges[1:]):
                r = subprocess.run(["pdftotext", "-layout", "-f", str(i), "-l", str(i), "-x", str(int(a * w)), "-y", "0",
                                    "-W", str(int((b - a) * w)), "-H", str(int(h) + 1), f.name, "-"],
                                   capture_output=True, check=False)
                out.append(r.stdout.decode("utf-8", "replace"))
    return "\n".join(out)


def _despace(raw: bytes, text: str) -> str:
    """Join words that pdftotext -layout splits ('VEU VE', 'CH ALKLANDS'), using the words of pdftotext -raw."""
    import subprocess
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        r = subprocess.run(["pdftotext", "-raw", "-enc", "UTF-8", f.name, "-"], capture_output=True, check=False)
    words = set(re.findall(r"[\wÀ-ÿ'’-]+", r.stdout.decode("utf-8", "replace")))

    def fix(m: re.Match) -> str:
        toks = m.group(0).split(" ")
        out: list[str] = []
        i = 0
        while i < len(toks):
            for k in (3, 2):
                cand = "".join(toks[i:i + k])
                if i + k <= len(toks) and cand in words and any(t not in words for t in toks[i:i + k]):
                    out.append(cand)
                    i += k
                    break
            else:
                out.append(toks[i])
                i += 1
        return " ".join(out)
    return re.sub(r"[\wÀ-ÿ'’-]+(?: [\wÀ-ÿ'’-]+)+", fix, text)


# --------------------------------------------------------------------------- per-venue configs
CFG: dict[str, dict] = {}


def _make(name: str, cfg: dict):
    CFG[name] = cfg

    def importer(venue_id: str, raw: bytes, _cfg=cfg) -> list[WineRow]:
        if raw[:1] == b"{":                       # pdf_list fetcher: {"pdfs": [{"url", "b64"}, ...]}
            import base64
            import json
            parts = [base64.b64decode(p["b64"]) for p in json.loads(raw.decode()).get("pdfs", [])]
            text = "\n\f".join(_pdf_columns(b, _cfg["columns"]) if _cfg.get("columns") else pdf_to_text(b) for b in parts)
        elif raw[:5] != b"%PDF-":
            text = raw.decode("utf-8", "replace")
        elif _cfg.get("columns"):
            text = _pdf_columns(raw, _cfg["columns"])
        else:
            text = pdf_to_text(raw)
        if _cfg.get("despace") and raw[:5] == b"%PDF-":
            text = _despace(raw, text)
        return _lines(venue_id, text, _cfg)
    importer.__name__ = name
    return importer


REGION_IMPORTERS: dict = {}
REGION_FETCHERS: dict = {}


def _v(slug: str, **cfg) -> None:
    name = f"b03_{slug}"
    REGION_IMPORTERS[name] = _make(name, cfg)


# n 1307 MiMi Mei Fair: bottles from the second CHAMPAGNE heading, sake at the end
_v("1307_mimimei", start=r"^\s*CH\s?A\s?MPA\s?GNE\s*$", stop=r"^\s*(?:SAKE\b|JUNMAI)")
# n 1309 Petersham Nurseries: chapters by estate, glass list first; magnum/jeroboam lines dropped
_v("1309_petersham", start=r"^\s*Artisan Champagne", cat0="Sparkling", stop=r"^\s*Fortified Wines")
# n 1311 Quaglino's: Champagne (glass + bottle columns: last = bottle), glass/Coravin pages skipped, magnums at the end
_v("1311_quaglinos", stop=r"^\s*MAGNUMS")
# n 1312 Osteria Vibrato: 'Producer, Wine, Region, Year'; the second half «Per Prezzo» repeats the list
_v("1312_vibrato", start=r"^Bolle & Bulle", cat0="Sparkling", stop=r"^Per Prezzo", order="pw")
# n 1308 Swan: glass page first, then bottles from SPARKLING; halves & large formats skipped
_v("1308_swan", start=r"^\s*SPARKLING\s*$")
# n 1314 Piazza Italiana: glass & carafe first, large formats cut out
_v("1314_piazza", start=r"^\s*SPARKLING WINES\s*$", bins=True)
# n 1315 Daphne's: bottle list after 'OUR HISTORY'; repeats between sections removed
_v("1315_daphnes", dash=True, grape_col=True, start=r"^\s*SPARKLING\s*$\s*^\s*CHAMPAGNE")
# n 1316 Canton Blue (The Peninsula): bottles from CHAMPAGNE & SPARKLING WINE, fortified at the end dropped
_v("1316_cantonblue", start=r"^\s*CHAMPAGNE & SPARKLING WINE\s*$", stop=r"^\s*FORTIFIED WINE", no_fortified=True)
# n 1317 Otto's: wine on one line, 'Producer, Region, Country  £price' on the next; halves/ports/sherry cut
_v("1317_ottos", two_line=True, start=r"^\s*CHAMPAGNE & SPARKLING WINE", stop=r"^\s*DIGESTIF",
   cut=[(r"^\s*NON ALCOHOLIC", r"^\s*WHITE WINE\s*$")], cat0="Sparkling")
# n 1318 Bocca di Lupo: Italian/English headings, winter glass list cut
_v("1318_boccadilupo", next_vintage=True, cut=[(r"^\s*WINTER\s?BY\s?THE\s?GLASS", r"^\s*WHITE - NORTHERN ITALY")], stop=r"^\s*MARSALA")
# n 1319 Boisdale of Belgravia: bin | wine + vintage | producer column | (members price) | bottle price (last)
_v("1319_boisdale", start=r"^\s*BOISDALE HOUSE SELECTION", stop=r"^\s*FORTIFIED AND SWEET", bins=True,
   bins_rx=r"^\s*(?=[A-Z0-9]*\d)[A-Z0-9]{2,5}\s+(?=\S)", strip=r"\bMEMBERS\b", producer_col=True)
# n 1323 Hutong: bottles from CHAMPAGNE; magnums, alcohol-free, sake, baijiu, port skipped
_v("1323_hutong", start=r"^\s*CHAMPAGNE\s*$", stop=r"^\s*(?:PORT|SAKE)\s*$")
# n 1324 Julie's: glass list first; bottles from the second 'Champagne & Sparkling'
_v("1324_julies", start=r"^Champagne\s*$", cat0="Sparkling", no_fortified=True)
# Hawksmoor lists (n 1325 Guildhall, 1328 Wood Wharf, 1331 Borough, 1341 Air Street/Spitalfields): two columns per page,
# 'Producer, 'Wine' Grape Vintage   [glass/carafe] BTL', region on the next line; sherry, magnums, halves skipped
for _n, _slug in (("1325", "guildhall"), ("1328", "woodwharf"), ("1331", "borough"), ("1341", "airstreet")):
    _v(f"{_n}_hawksmoor_{_slug}", columns=(0.5,), order="wp" if _n in ("1331", "1341") else "pw", no_fortified=True,
       reset_cat=r"r\s?e\s?s\s?e\s?r\s?v\s?e")
# n 1326 Villa di Geggiano: 'Vintage  Wine, Producer  £glass £bottle', grapes on the next line
_v("1326_geggiano", start=r"^\s*Our estate wines", cat0="Red")
# n 1327 Levan: wine list + cellar list (pdf_list fetcher), 'Producer, Vintage Wine, Grape - Region, Country  price'
_v("1327_levan", order="pw", dash=True, producer_head=r"^\s*(?P<p>[^“”\d]{3,60}?)\s+//\s+\S",
   cut=[(r"Jura Wines By", r"^\s*5\s*$")], replace={"Sava in": "Savagnin", "Ho erg": "Hofberg", "Pu eney": "Puffeney"})
# n 1329 Clarke's: glass list on page 1, bottles from 'champagne & white wine'; port/sherry & spirits at the end
_v("1329_clarkes", start=r"^\s*champagne & white wine", stop=r"^\s*dessert wine & port")
# n 1330 Trullo: 'Producer・Wine・Region  price', vintage and grapes on the next lines
_v("1330_trullo", sep=r"\s*・\s*", order="pw", next_vintage=True, keep_magnum=True)
# n 1334 The Devonshire: 'Country, Vintage, Producer, Wine  price', glass list first
_v("1334_devonshire", start=r"^\s*FIZZ\b", cat0="Sparkling", lead_region=True, order="pw")
# n 1310 Theo Randall: glass list first; the colour title of each page ('Red Wines') gives the colour; halves at the end
_v("1310_theorandall", start=r"^\s*Sparkling Wines\s*$", stop=r"^\s*Half Bottles", cat0="Sparkling",
   page_cat=r"^\s*(?:Sparkling Wines|White Wines?|Ros[ée] Wines|Red Wines)\s*$")
# n 1313 SUSHISAMBA City: beverage book, wine pages from 'WINE & CHAMPAGNE'; sake/spirits/cocktails, magnums and
# rows without a producer left out (Paolo)
_v("1313_sushisamba", start=r"^\s*WINE & CHAMPAGNE\s*$", stop=r"^\s*SPIRITS\s*$", cat0="Sparkling", need_producer=True)
# n 1335 Bluebird Chelsea: glass list first, magnums cut
_v("1335_bluebird", start=r"^\s*CHAMPAGNE\s?&\s?SPARKLING", cut=[(r"^\s*MAGNUMS\s*$", r"^\s*SWEET & FORTIFIED")])
# n 1336 Primeur: one list, magnums dropped
_v("1336_primeur", name_rx=r"^(?P<g>[^,]+),\s*(?P<p>[^‘']+?)\s*[‘'](?P<w>.+)[’']\s*(?P<r>[^’']*)$",
   bins=True, bins_rx=r"^\s*(?:\d{2}/\d{2}|N/V)\s+")
# n 1337 Briciole: 'Region | Wine | Vintage | Producer | price', grapes on the next line; halves at the top
_v("1337_briciole", cat0="Sparkling", cut=[(r"Mezze bottiglie", r"^\s*Vini Ros[ée]")], producer_last=True, next_vintage=False)
# Cafe Murano (n 1338 Marylebone, 1342 Covent Garden, 1346 St James's, 1353 Bermondsey): 'Vintage Wine' then
# 'Producer   Region   price'; aperitivo, glass & carafe pages and dessert wines (small bottles) left out
for _n, _slug in (("1338", "marylebone"), ("1342", "coventgarden"), ("1346", "stjames"), ("1353", "bermondsey")):
    _v(f"{_n}_cafemurano_{_slug}", two_line=True, start=r"^\s*SPARKLING WINES\s*$", cat0="Sparkling",
       stop=r"^\s*DESSERT WINES\s*$")
# n 1339 Simpson's in the Strand (Grand Divan): champagne first, vermouth/sherry/glass cut, magnums skipped
_v("1339_simpsons", cut=[(r"^\s*ENGLISH VERMOUTHS", r"^\s*WHITE WINES OF FRANCE")], stop=r"^\s*FORTIFIED WINES",
   cat0="Sparkling")
# Sartoria (n 1350) and Fiume (n 1344), same group: glass list first, magnums cut, sweet kept
for _n, _slug in (("1344", "fiume"), ("1350", "sartoria")):
    _v(f"{_n}_{_slug}", start=r"^\s*SPARKLING\s*$(?![\s\S]{0,200}^\s*WHITE\s*$)", cat0="Sparkling",
       cut=[(r"^\s*MAGNUMS\s*$", r"^\s*SWEET & FORTIFIED")], no_fortified=True)
# n 1347 Brigadiers: glass list first, magnums cut, spirit list at the end
_v("1347_brigadiers", start=r"SWEET 1OOML[\s\S]*?^\s*SPARKLING\b", cat0="Sparkling", stop=r"^\s*S\s?P\s?I\s?R\s?I\s?T\s*L\s?I\s?S\s?T", no_fortified=True,
   cut=[(r"^\s*MAGNUMS\b", r"^\s*ROS[ÉE]\s*$[\s\S]*?(?=^\W*WHITE\b)", True)])
# n 1348 The Park: cocktails, snacks and glass list first; bottles from 'WINES BY THE BOTTLE'; magnums skipped
_v("1348_thepark", start=r"^\s*WINES\s?BY\s?THE\s?BOTTLE", cat0="Sparkling")
# n 1349 Arlington: dot leaders, 'Wine, Producer, Region, Vintage ... glass carafe bottle' (last = bottle); aperitifs and sherry left out
_v("1349_arlington", cut=[(r"^\s*A\s?peritifs", r"^\s*CHAMPAGNE\s?&\s?SPARKLING")], no_fortified=True)
# n 1351 Spring: 'Wine Vintage  £price', then 'Producer, Region' on the next line; glass pages first
_v("1351_spring", start=r"^\s*SPARKLING\s*$", cat0="Sparkling", next_producer=True, stop=r"^\s*SWEET\s*$")
# n 1352 Kudu: 'VINTAGE PRODUCER 'LABEL' WINE, REGION  glass carafe bottle' (last = bottle); cocktails etc. first
_v("1352_kudu", start=r"^\s*SPARKLING WINE\s*$", cat0="Sparkling", stop=r"^\s*TEQUILA\b",
   name_rx=r"^(?P<p>[^‘',]+?)\s+[‘'](?P<w>[^’']+)[’']\s*(?P<w2>[^,]*)(?:,\s*(?P<r>.*))?$")
# n 1355 St. JOHN Bread and Wine: two columns; 'WINE VINTAGE  glass bottle', then 'Producer, Region – Grapes'
_v("1355_stjohn_breadwine", split_col=94, next_producer=True, cat0="Sparkling")
# Roast (n 1340 Borough Market, 1356 Shoreditch): champagne and large formats first, then glass/carafe and Coravin pages
for _n, _slug in (("1340", "roast_borough"), ("1356", "roast_shoreditch")):
    _v(f"{_n}_{_slug}", start=r"^\s*ENGLISH SPARKLING WINE\s*$", cat0="Sparkling", no_fortified=True, despace=True, min_price=25,
       cut=[(r"^\s*CORAVIN WINES BY THE GLASS", r"^\s*CELLAR SELECTIONS|^\s*WHITE\s?WINES\s*$")])
# n 1357 Darwin (Sky Garden): glass and Coravin pages first, bottles from the sparkling page
_v("1357_darwin", start=r"^\s*SPARKLING\s?WINE(?!.*GLASS)", cat0="Sparkling", no_fortified=True)
# n 1358 Tamarind: glass & carafes first; magnums cut; sweet & fortified left out
_v("1358_tamarind", start=r"^\s*\d*\s*CHAMPAGNE & SPARKLING WINE\s*$", cat0="Sparkling",
   stop=r"^\s*\d*\s*MAGNUMS & LARGE FORMATS")
# n 1359: cocktails, spirits, fortified and glass first; bottles from the second 'English Sparkling & Champagne'
_v("1359_surprise", start=r"^\s*BY THE BOTTLE\s*$", cat0="Sparkling", no_fortified=True, bins=True)
# Same group menu (n 1360, 1361): glass pages first, bottles from 'BY THE BOTTLE / CHAMPAGNE'; rosé magnums skipped
_v("1360_princessroyal", start=r"^\s*NON ALCOHOLIC WINE[\s\S]*?^\s*CHAMPAGNE\s*$", cat0="Sparkling", no_fortified=True,
   stop=r"^\s*Non Alcoholic Wines")
_v("1361_grazinggoat", start=r"^\s*Fortified Wine[\s\S]*?^\s*Champagne\s*$", cat0="Sparkling", no_fortified=True,
   stop=r"^\s*Non Alcoholic Wines")
# n 1362: glass list first; magnums at the end
_v("1362_skylon", start=r"^\s*CHAMPAGNE\s?&\s?SPARKLING", cat0="Sparkling", stop=r"^\s*MAGNUMS\s*$")
# n 1363: glass list first; bottles from the second CHAMPAGNE heading
_v("1363_kahani", start=r"^\s*REDWINE\s*$[\s\S]*?^\s*CHAMPAGNE\s*$", cat0="Sparkling", no_fortified=True, bins=True)
# n 1364: sparkling bottles, magnums and glass first, then the 'connection' pages
_v("1364_sucre", start=r"^\s*SPARKLING\s*$(?=\s*^.*NV,)", cat0="Sparkling", no_fortified=True,
   cut=[(r"^\s*MAGNUMS\s*$", r"^\s*WHITE\s*$(?=\s*^\s*SPANISH CONNECTION)")])
# n 1365: glass list first; half bottles cut
_v("1365_durrants", bins=True, start=r"^\s*RED\s*$[\s\S]*?^\s*CHAMPAGNE & SPARKLING\s*$", cat0="Sparkling", no_fortified=True,
   cut=[(r"^\s*HALF\b", r"^\s*RED\s*$"), (r"^\s*HALF\b", r"(?!x)x")])
