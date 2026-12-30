"""Importers for Paolo's list of New York venues, batch 26 (census 1698-1741, group newyork-1).

Sources are in sources_b26.json (ids ``n<census>_<slug>``). Prices are USD bottle prices as printed.

Most lists are PDFs with one wine per line, «[bin] Producer, Label, Appellation   YEAR   PRICE» (or the
vintage first, or the wine first). ``_ny`` reads such lines: it follows the colour headers (sparkling,
white, rosé, orange, red, sweet), drops the blocks Paolo asked to skip (glasses, half bottles, magnums and
large formats, spirits, beer, cocktails, sake...; dessert / fortified wines when he says so), optionally
keeps an appellation sub-header («CHABLIS PREMIER CRU» above «Moreau-Naudet, Forêts») to complete the
wine name, and splits producer / wine with a per-list splitter. Each importer has the usual signature
``fn(venue_id, raw) -> list[WineRow]`` and is registered under a ``b26_`` name.
"""
from __future__ import annotations

import re
import unicodedata

from .model import WineRow
from .region_b05 import _known
from .shops import _pdf_text
from .textutil import clean_space

YEAR = r"(?:19[0-9]\d|20[0-2]\d)"
YEAR_RX = re.compile(rf"(?<!\d){YEAR}(?!\d)")


def _n(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower().strip(" .")


# --------------------------------------------------------------------------------------------------
# vocabulary
# --------------------------------------------------------------------------------------------------
SKIP_BASE = (r"by the glass|\bglass(?:es)?\b|\bbtg\b|coravin|carafe|half[- ]?bottles?|\bhalves\b|\b375 ?ml|\b500 ?ml|"
             r"\b37\.?5 ?cl|\b50 ?cl|magnums?|large[- ]formats?|big bottles|\b1\.5 ?l|\b3 ?l\b|jeroboam|"
             r"non[- ]?alc|alcohol[- ]free|zero[- ]proof|\bbeers?\b|lager|\bciders?\b|\bsidra|cocktails?|spirits?|\bgin\b|whisk|"
             r"vodka|tequila|mezcal|\brum\b|brandy|cognac|armagnac|calvados|liqueur|amar[oi]\b|digesti|aperiti|"
             r"\bsak[eé]\b|vermouth|grappa|eau[x]? de vie|bourbon|\bscotch\b|\brye\b|\bteas?\b|coffee|\bsodas?\b|"
             r"mocktail|juices?|\bwaters?\b|on tap|draft|draught")
SWEET = r"dessert|\bsweet|sticki|after dinner|dopocena|fortified|\bports?\b|porto\b|sherr|madeira|\bsauternes\b|late harvest"

COLOURS = [
    ("Sparkling", re.compile(r"champagne|sparkling|bubbl|fizz|cr[eé]mant|p[eé]tillant|p[eé]t[- ]?nat|spumante|"
                             r"franciacorta|\bcava\b|espumoso|frizzant|metodo classico|bollicine|spumanti", re.I)),
    ("Sweet", re.compile(r"dessert|\bsweet|sticki|after dinner|fortified|\bdolci\b", re.I)),
    ("Orange", re.compile(r"\borange\b|skin[- ]contact|on skins?|\bamber\b|macerat|ramato", re.I)),
    ("Rosé", re.compile(r"\bros[eé]s?\b|\brosato\b|\brosados?\b|\bpink\b|\brosati\b", re.I)),
    ("White", re.compile(r"\bwhites?\b|\bblancs?\b|\bbianchi\b|\bbianco\b|\bblancos?\b", re.I)),
    ("Red", re.compile(r"\breds?\b|\brouges?\b|\brossi\b|\brosso\b|\btintos?\b|^nebbiolo\b|^sangiovese\b", re.I)),
]

COUNTRIES = {_n(x) for x in (
    "france", "italy", "italia", "spain", "españa", "espana", "portugal", "germany", "austria", "greece", "england",
    "uk", "united kingdom", "usa", "u.s.a", "us", "united states", "america", "new zealand", "australia", "south africa", "chile",
    "argentina", "uruguay", "lebanon", "israel", "hungary", "slovenia", "croatia", "georgia", "switzerland", "canada",
    "japan", "mexico", "brazil", "romania", "moldova", "bulgaria", "turkey", "cyprus", "czech republic", "slovakia",
    "luxembourg", "armenia", "serbia", "north macedonia", "macedonia", "ca", "or", "wa", "ny", "fr", "it", "nz",
    "new york", "around the world", "the world", "rest of the world", "domestic", "american", "united states of america")}
BROAD = {_n(x) for x in (
    "burgundy", "loire", "loire valley", "rhône", "rhone", "rhône valley", "rhone valley", "northern rhône",
    "southern rhône", "northern rhone", "southern rhone", "alsace", "languedoc", "languedoc-roussillon", "roussillon",
    "provence", "jura", "savoie", "south west", "south west france", "southwest france", "sud ouest", "corsica",
    "piedmont", "piemonte", "tuscany", "toscana", "veneto", "puglia", "campania", "abruzzo", "marche", "friuli",
    "friuli-venezia giulia", "friuli venezia giulia", "alto adige", "südtirol", "trentino", "trentino-alto adige",
    "lombardy", "lombardia", "umbria", "lazio", "emilia-romagna", "emilia romagna", "liguria", "basilicata",
    "calabria", "sicily", "sicilia", "sardinia", "sardegna", "valle d'aosta", "aosta", "molise",
    "catalonia", "catalunya", "galicia", "castilla y leon", "andalucia", "canary islands", "basque country",
    "mosel", "rheingau", "rheinhessen", "nahe", "pfalz", "baden", "franken", "wachau", "kamptal", "kremstal",
    "burgenland", "niederösterreich", "steiermark", "styria", "california", "oregon", "washington",
    "washington state", "new york state", "finger lakes", "south australia", "western australia", "victoria",
    "tasmania", "western cape", "marlborough", "central otago", "mendoza", "patagonia", "côte de beaune", "côtes de beaune", "cotes de beaune",
    "cote de beaune", "côte de nuits", "cote de nuits", "côte d'or", "cote d'or", "maconnais", "mâconnais",
    "côte chalonnaise", "cote chalonnaise", "beaujolais", "bordeaux", "champagne", "left bank", "right bank",
    "le marche", "marche", "northern piedmont", "piedmont", "alto-adige", "tuscany", "lombardy", "umbria",
    "southern france", "northern france", "other france", "france other", "other varieties", "other whites", "other reds",
    "northern italy", "southern italy", "central italy", "north", "south", "central", "islands", "the islands",
)}
GENERIC_SUB = re.compile(
    r"(?i)^(?:autres|other|others|more|misc|continued|cont\.?|\(cont|selection|cuv[eé]es?|classics?|grower|"
    r"blanc de (?:blancs|noirs)|non[- ]vintage|vintage|prestige|tête de cuvée|brut|extra brut|rosé|rose|"
    r"producer|wines? of|by the bottle|.*\b(?:reds|whites|wines|style|nomadic)$|bottles?|wine list|list|grand marques?|grower|other|rare|limited|special|"
    r"grand crus?|premier crus?|1er crus?|italian|french|american|spanish|german|austrian|new world|old world)\b|\bcont(?:inued|\.)?\)?$|…|\.\.\.")
PRODUCER_RX = re.compile(
    r"\b(?:domaine|dom\.|ch[aâ]teau|chateau|weingut|bodegas?|maison|caves?|tenuta|cantina|cantine|quinta|famille|"
    r"estate|winery|vineyards?|azienda|fattoria|castello|cellars?|wines|vignobles?|herdade|celler|schloss|podere|"
    r"agricola|produttori|family|& fils|et fils|frères|freres|brothers)\b", re.I)


def _colour(s: str) -> str | None:
    t = re.sub(r"(?i)c[oô]te des blancs|blanc de (?:blancs|noirs)|blanc des blancs|blancs? de noirs?|\bros[eé] champagne|champagne ros[eé]", "Champagne", s)
    t = re.sub(r"(?i)\bpinot (?:blanc|bianco|noir|gris|grigio)\b|cabernet|sauvignon blanc|chenin blanc|\bcôtes? du rhône\b|"
               r"vin blanc|vino bianco|côte blonde|côte brune", "", t)
    for name, rx in COLOURS:
        if rx.search(t):
            return name
    return None


# --------------------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------------------
LIGS = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl", "\ufb05": "st", "\ufb06": "st"}


def _fix_ligs(txt: str) -> str:
    """Typographic ligatures; the private-use 'tt' glyphs of some fonts (Produ\ue001ori -> Produttori)."""
    for k, v in LIGS.items():
        txt = txt.replace(k, v)
    txt = re.sub("Le[\ue000\ue001]aive", "Leflaive", txt)
    return re.sub("[\ue000\ue001]", "tt", txt)


def _lines(raw: bytes, layout: bool | str = True) -> list[str]:
    txt = re.sub(r"[\x00-\x08\x0b-\x1f\x7f\u200b\u00ad\ufeff]", " ", _fix_ligs(_pdf_text(raw, layout)))
    return txt.splitlines()


def _bbox_lines(raw: bytes, tol: float = 4.0, drop_dots: bool = True) -> list[str]:
    """Rebuild text lines from pdftotext -bbox word boxes (lists whose dot leaders hide the price from -layout)."""
    import html
    import subprocess
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        out = subprocess.run(["pdftotext", "-bbox", f.name, "-"], capture_output=True).stdout.decode("utf-8", "replace")
    lines: list[str] = []
    for page in out.split("<page ")[1:]:
        words = []
        for m in re.finditer(r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">(.*?)</word>', page):
            x0, y0, x1, y1, w = float(m.group(1)), float(m.group(2)), float(m.group(3)), float(m.group(4)), _fix_ligs(html.unescape(m.group(5)))
            if drop_dots and re.fullmatch(r"[.·…]+", w):
                continue
            words.append(((y0 + y1) / 2, x0, re.sub(r"(?<=\w)\.{2,}$|^\.{2,}", "", w)))
        words.sort()
        rows: list[list] = []
        for y, x, w in words:
            if rows and abs(rows[-1][0] - y) <= tol:
                rows[-1][1].append((x, w))
            else:
                rows.append([y, [(x, w)]])
        for y, ws in rows:
            lines.append(" ".join(w for x, w in sorted(ws) if w))
    return lines


def _join_sup(lines: list[str]) -> list[str]:
    """Superscripts split by pdftotext: 'Les Roncières 1 er' + 'Cru 2010 690' -> one line."""
    out: list[str] = []
    for s in lines:
        if out and re.search(r"\b\d\s*(?:er|ère|ème|eme|re)\s*$", out[-1]):
            out[-1] = out[-1] + " " + s
        else:
            out.append(s)
    return out


def _tidy(s: str | None) -> str:
    s = re.sub(r"(?:\s*\.){2,}", " ", s or "")
    s = re.sub(r"\b(\d)\s+(er|ère|eme|ème|re)\b", r"\1\2", s)
    s = re.sub(r"\s+,", ",", s)
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*]+|[\s,;:–—\-|·•*~]+$", "", s))


def _cap(s: str) -> str:
    """'CHABLIS PREMIER CRU' -> 'Chablis Premier Cru' (only for all-caps text)."""
    if not s or s.upper() != s or not re.search(r"[A-Z]", s):
        return s
    out = s.title()
    out = re.sub(r"\b(1Er|1Ère|2Eme|De|Du|Des|La|Le|Les|Di|Del|Della|Dei|Et|En|Sur|Da|Do|Dos|Das|Von|Und|Y|E|Aux|Au|D|L)\b",
                 lambda m: m.group(1).lower(), out)
    out = re.sub(r"(?<=\w)['’]S\b", lambda m: m.group(0).lower(), out)
    out = re.sub(r"\b([dl])['’](\w)", lambda m: m.group(1) + "'" + m.group(2).upper(), out)
    return out[0].upper() + out[1:]


def _lc_title(s: str) -> str:
    """'villa venti, “a amphora”' -> 'Villa Venti, “A Amphora”' (lists printed in lower case)."""
    if not s or s.lower() != s:
        return s
    out = re.sub(r"(?:^|(?<=[\s(/“\"'‘-]))(\w)", lambda m: m.group(1).upper(), s)
    out = re.sub(r"(?<!^)\b(De|Du|Des|Di|Del|Della|Dei|La|Le|Les|Et|En|Sur|Da|Do|Dos|E|Y|Von|Der|Und|Al|Il)\b",
                 lambda m: m.group(1).lower(), out)
    out = re.sub(r"\b([DL])[’'](\w)", lambda m: m.group(1).lower() + "’" + m.group(2).upper(), out)
    return out


def _parts(s: str) -> list[str]:
    return [p.strip() for p in re.split(r",(?!['’])\s*(?![^()]*\))", s) if p.strip(" ,")]


def _drop_geo(parts: list[str], keep: int = 1) -> list[str]:
    while len(parts) > keep and (_n(parts[-1]) in COUNTRIES or _n(parts[-1]) in BROAD):
        parts = parts[:-1]
    return parts


PRICE_TAIL = re.compile(r"^(?P<body>.*?)[\s$]*\$?\s?(?P<p>\d{1,2},\d{3}|\d{2,5})(?:\.\d{0,2})?\s*$")
VINT_TAIL = re.compile(rf"^(?P<body>.*?)[\s,(]*(?P<y>{YEAR}|N\.?V\.?|M\.?V\.?)\)?\s*$", re.I)
VINT_HEAD = re.compile(rf"^\s*(?P<y>{YEAR}|N\.?V\.?|M\.?V\.?)\s+(?P<body>.+)$", re.I)


def parse_entry(s: str, *, bin_rx: str | None = r"^\d{3,5}\s+(?=\D)", year_anywhere: bool = True,
                min_price: float = 30) -> tuple[str, int | None, float, bool] | None:
    """'1126 Agrapart, 'Avizoise'   1996   1050' -> ('Agrapart, 'Avizoise'', 1996, 1050.0, has_year)."""
    if bin_rx:
        s = re.sub(bin_rx, "", s)
    s = re.sub(r"(?i)\s*(?<!\w)(?:DG|disg|d[ée]g)\.?\s*(?:\d{1,2}\s*[/.]\s*)?\d{2,4}\b", "", s)   # disgorgement dates
    m = PRICE_TAIL.match(s)
    if not m:
        return None
    body, p = m.group("body").rstrip(" .$|–-"), float(m.group("p").replace(",", ""))
    if re.fullmatch(YEAR, m.group("p")) and not re.search(r"\$\s*\d+$", s.strip()) and not VINT_TAIL.match(body):
        return None                                       # the line ends with a vintage, not a price
    if not body or p < min_price:
        return None
    vint, has_y = None, False
    m2 = VINT_TAIL.match(body)
    if m2 and m2.group("body"):
        body, y, has_y = m2.group("body"), m2.group("y"), True
        vint = int(y) if y[:1].isdigit() else None
    else:
        m2 = VINT_HEAD.match(body)
        if m2:
            body, y, has_y = m2.group("body"), m2.group("y"), True
            vint = int(y) if y[:1].isdigit() else None
        elif year_anywhere:
            m3 = YEAR_RX.search(body)
            if m3 and not re.search(r"(?i)\b(?:since|est\.?|founded)\s*$|cuv[eé]e\s*$|\bno\.?\s*$|\b(?:lot|edition)\s*$", body[:m3.start()]):
                vint, has_y = int(m3.group(0)), True
                body = body[:m3.start()] + body[m3.end():]
    return _tidy(body), vint, p, has_y


GRAPE_ONLY = re.compile(r"(?i)(?:(?:pinot noir|pinot blanc|pinot gris|pinot grigio|pinot bianco|chardonnay|sauvignon blanc|riesling|"
                        r"gr[uü]ner veltliner|chenin blanc|grenache|syrah|freisa|nebbiolo|barbera|dolcetto|gamay|cabernet franc|"
                        r"cabernet sauvignon|merlot|malbec|zinfandel|mourv[eè]dre|cinsault|carignan|trousseau|poulsard|savagnin|"
                        r"vermentino|verdejo|albari[nñ]o|loureiro|godello|palomino|xarel[·.]?lo|sumoll|gew[uü]rztraminer|"
                        r"viognier|marsanne|roussanne|aligot[ée]|melon|sylvaner|muscat|grenache blanc|chasselas|"
                        r"sangiovese|aglianico|nerello mascalese|blaufr[aä]nkisch|zweigelt|pinot meunier|meunier|"
                        r"furmint|assyrtiko|tempranillo|menc[ií]a|cari[nñ]ena|garnacha|petite sirah|semillon|s[ée]millon)"
                        r"(?:\s*[-/&+]\s*)?)+")


def split_pw(body: str) -> tuple[str, str | None]:
    """'Producer, Label, Appellation, Region' -> (label + appellation, producer)."""
    parts = _drop_geo(_parts(body))
    if len(parts) >= 2 and GRAPE_ONLY.fullmatch(parts[0]):
        return ", ".join([parts[0]] + parts[2:]), parts[1]      # 'Pinot Blanc, Domaine Barmès-Buecher, Rosenberg'
    if len(parts) == 1:
        m = re.match(r"^(.*?[A-Z].*?)\s+((?:[a-zà-ÿ][a-zà-ÿ'’-]+\s?)+)$", parts[0])
        if m and not re.search(r"\b(?:de|du|di|la|le|des|del|von|y|et|e)$", m.group(1)):
            return m.group(2), m.group(1)               # 'Albert Boxler riesling'
        return parts[0], None
    return ", ".join(parts[1:]), parts[0]


def split_wp(body: str) -> tuple[str, str | None]:
    """'Wine, Producer, Region' -> (wine, producer)."""
    parts = _drop_geo(_parts(body))
    if len(parts) == 1:
        return parts[0], None
    kw = [i for i, p in enumerate(parts) if PRODUCER_RX.search(p)]
    i = kw[-1] if kw and kw[-1] > 0 else len(parts) - 1
    return ", ".join(parts[:i] + parts[i + 1:]), parts[i]


WINE_WORDS = (
    # grapes
    r"pinot noir|pinot nero|pinot gris|pinot grigio|pinot blanc|pinot bianco|pinot meunier|meunier|chardonnay|sauvignon blanc|"
    r"sauvignon|cabernet sauvignon|cabernet franc|cabernet|merlot|syrah|shiraz|grenache|garnacha|garnatxa|tempranillo|malbec|"
    r"riesling|gew[uü]rztraminer|gr[uü]ner veltliner|gr[uü]ner|chenin blanc|chenin|viognier|marsanne|roussanne|zinfandel|"
    r"petite sirah|petit verdot|mourv[eè]dre|cinsault|carignan|cari[ñn]ena|gamay|nebbiolo|sangiovese|barbera|dolcetto|"
    r"aglianico|primitivo|negroamaro|nero d.avola|nerello mascalese|nerello|frappato|montepulciano|lagrein|teroldego|"
    r"schioppettino|refosco|corvina|trebbiano|vermentino|verdicchio|fiano|greco|falanghina|arneis|cortese|timorasso|"
    r"erbaluce|friulano|ribolla gialla|ribolla|malvasia|garganega|carricante|grillo|catarratto|zibibbo|pecorino|"
    r"passerina|albari[ñn]o|alvarinho|godello|verdejo|menc[ií]a|xarel.lo|macabeo|assyrtiko|xinomavro|agiorgitiko|"
    r"blaufr[aä]nkisch|zweigelt|st\.? laurent|furmint|melon de bourgogne|melon|aligot[ée]|sylvaner|silvaner|savagnin|"
    r"trousseau|poulsard|ploussard|mondeuse|jacqu[eè]re|altesse|chasselas|semillon|s[ée]millon|touriga|baga|"
    r"tannat|pais|país|cinsault|carmen[eè]re|pinotage|lambrusco|grignolino|freisa|ruch[eè]|pelaverga|sagrantino|"
    r"cannonau|ciliegiolo|canaiolo|vespolina|croatina|bonarda|nosiola|kerner|m[uü]ller.thurgau|picpoul|rolle|"
    r"clairette|colombard|petit manseng|gros manseng|"
    # Italian / French / Spanish appellations and words
    r"barolo|barbaresco|brunello|rosso di montalcino|rosso di|vino nobile|chianti|bolgheri|toscana|langhe|roero|"
    r"gattinara|ghemme|boca|lessona|bramaterra|carema|valtellina|amarone|valpolicella|ripasso|soave|lugana|"
    r"franciacorta|trento|prosecco|etna|taurasi|cerasuolo|vigneti|vino rosso|vino bianco|rosso|bianco|rosato|"
    r"champagne|cr[ée]mant|chablis|meursault|puligny|chassagne|corton|beaune|pommard|volnay|nuits|vosne|"
    r"gevrey|chambolle|morey|marsannay|fixin|santenay|savigny|pernand|monthelie|auxey|saint.aubin|st.aubin|"
    r"saint.romain|rully|mercurey|givry|montagny|m[aâ]con|pouilly|saint.v[ée]ran|bourgogne|beaujolais|fleurie|"
    r"morgon|moulin.[aà].vent|brouilly|juli[ée]nas|chiroubles|r[ée]gni[ée]|ch[ée]nas|sancerre|vouvray|savenni[eè]res|"
    r"chinon|bourgueil|saumur|anjou|muscadet|touraine|montlouis|c[oô]te.r[oô]tie|condrieu|hermitage|crozes|"
    r"cornas|saint.joseph|st.joseph|ch[aâ]teauneuf|gigondas|vacqueyras|c[oô]tes.du.rh[oô]ne|bandol|cassis|"
    r"palette|arbois|c[oô]tes.du.jura|vin jaune|bordeaux|pauillac|margaux|saint.julien|st.julien|saint.est[eè]phe|"
    r"pomerol|saint.[ée]milion|st.[ée]milion|pessac|graves|sauternes|haut.m[ée]doc|m[ée]doc|cahors|madiran|"
    r"rioja|ribera del duero|priorat|r[ií]as baixas|ribeira sacra|bierzo|jerez|txakoli|cava|douro|d[aã]o|"
    r"vinho verde|alentejo|quincy|reuilly|menetou.salon|cheverny|jasni[eè]res|irancy|"
    # New World
    r"napa|sonoma|russian river|anderson valley|willamette|eola|dundee|santa rita|sta\.? rita|santa barbara|"
    r"santa cruz|santa lucia|paso robles|central coast|carneros|mendocino|alexander valley|dry creek|"
    r"finger lakes|walla walla|columbia valley|marlborough|central otago|barossa|mclaren|margaret river|"
    r"mendoza|stellenbosch|swartland|"
    # styles
    r"brut|extra brut|blanc de blancs|blanc de noirs|ros[ée]|riserva|reserva|gran reserva|crianza|grand cru|"
    r"premier cru|1er cru|vieilles vignes|cuv[ée]e|blanc|rouge|tinto|blanco|vin de france|igt|doc|docg|"
    r"sp[aä]tlese|kabinett|auslese|trocken|grosses gew[aä]chs|smaragd|federspiel|red blend|white blend|"
    r"estate|reserve"
)
WINE_START = re.compile(rf"(?<![\w'’-])(?:{WINE_WORDS}|clos de vougeot|vougeot|entre.deux.mers|lalande|fronsac|listrac|moulis|"
                        rf"fleurie|crozes.hermitage|c[oô]tes? de [a-z]+|vin de pays|coteaux)(?![\w'’])|[“‘\"']", re.I)
APP_RUN = re.compile(rf"(?:(?<=\s)|^)(?:{WINE_WORDS}|clos de vougeot|vougeot|entre.deux.mers|lalande|fronsac|listrac|moulis|"
                     rf"crozes.hermitage|c[oô]tes? de [a-z]+|coteaux|de|du|des|di|d['’]\w+|la|le|les|sur|en|aux?|et|"
                     rf"quincy|reuilly|menetou.salon|cheverny|jasni[eè]res)(?![\w'’])[^\s“‘\"']*\s*", re.I)


def split_nosep(body: str) -> tuple[str, str | None]:
    """'Bella-Colonna Contrada Pignatuni Etna Rosso' -> ('Contrada Pignatuni Etna Rosso'?...) — lists with no
    separator between producer and wine: the producer runs up to the first grape, appellation, style word or
    quoted label; a comma, when there is one, wins."""
    if "," in body:
        w, p = split_pw(body)
        if p and not WINE_START.match(p):
            return w, p
    k = _known(body)
    if k and body[len(k):].strip(" ,") and not re.match(r"(?i)\s*(?:del|della|delle|dei|degli|di|de|du|des|la|le)\b",
                                                         body[len(k):]):
        return body[len(k):].strip(" ,"), k
    m0 = WINE_START.match(body)
    if m0 and body[:1] not in "“‘\"'":
        pos = 0                                         # appellation first: 'Gevrey-Chambertin Fourrier 'Vieilles Vignes''
        while True:
            m = APP_RUN.match(body, pos)
            if not m or m.end() == pos:
                break
            pos = m.end()
        while pos > 0 and re.search(r"(?i)\b(?:de|du|des|di|la|le|les|sur|en|aux?|et)\s*$", body[:pos]):
            pos = re.search(r"(?i)\b(?:de|du|des|di|la|le|les|sur|en|aux?|et)\s*$", body[:pos]).start()
        app, rest = body[:pos].strip(), body[pos:].strip()
        if app and rest:
            q = re.search(r"[“‘\"']", rest)
            if q and q.start() > 0:
                return f"{app} {rest[q.start():]}", rest[:q.start()].strip()
            if not q:
                return app, rest
    for m in WINE_START.finditer(body):
        if m.start() == 0:
            continue
        head = body[:m.start()].rstrip(" ,-–")
        if re.search(r"(?i)\b(?:del|di|de|della|delle|dei|degli|du|des|la|le|von|of|d['’])$", head) or not head:
            continue
        if re.fullmatch(r"(?i)(?:domaine|ch[aâ]teau|tenuta|cantina|bodegas?|weingut|cave|maison|clos|mas|castello|"
                        r"podere|fattoria|azienda agricola|agricola|quinta|vi[ñn]a)", head):
            continue
        return body[m.start():].strip(" ,"), head
    last = [m for m in WINE_START.finditer(body) if m.start() > 0 and body[m.start()] not in "“‘\"'"]
    if last and re.search(r"(?i)\b(?:del|di|de|della|delle|dei|degli)\s*$", body[:last[-1].start()]):
        return body[last[-1].start():].strip(), body    # 'Produttori del Barbaresco' -> Barbaresco by Produttori del B.
    return body, None


CAPS_HEAD = re.compile(r"^((?:(?:[A-ZÀ-ÖØ-Ý0-9][A-ZÀ-ÖØ-Ý0-9'’&.\-/]*|DE|DU|DI|LA|LE|ET|D['’]|&)\s+)*"
                       r"[A-ZÀ-ÖØ-Ý][A-ZÀ-ÖØ-Ý0-9'’&.\-/]+)\b\s*(.*)$")
HOUSE_RX = re.compile(r"\s(?=(?:Domaine|Dom\.|Ch[aâ]teau|Chateau|Maison|Clos|Tenuta|Cantina|Bodegas?|Weingut|Famille|"
                      r"Ca['’]|Castello|Fattoria|Podere|Marchesi|Azienda)\b)")


def _producer_tail(rest: str) -> tuple[str, str | None]:
    """'Clos du Paradis Florent Delaunay' -> ('Clos du Paradis', 'Florent Delaunay'): producer at the end."""
    from .region_b05 import _known as known
    rest = re.sub(r"(?:,?\s*(?:(?:Anderson|Napa|Russian River|Alexander|Dry Creek|Willamette|Santa Ynez|Edna|Columbia|Walla Walla)\s+)?"
                  r"(?:Valley|Coast|County|Hills|Mountains|Napa|Sonoma|Carneros|Willamette|Paso Robles|OR|CA|WA|NY))+$", "", rest).strip()
    k = known(rest, "suffix")
    if k and rest[:-len(k)].strip():
        return rest[:-len(k)].strip(" ,"), k
    hs = [m.start() for m in HOUSE_RX.finditer(rest)]
    if hs:
        return rest[:hs[-1]].strip(" ,"), rest[hs[-1]:].strip()
    if "," in rest:
        a, b = rest.rsplit(",", 1)
        return a.strip(), b.strip()
    w = rest.split()
    if len(w) <= 3:
        return "", rest or None
    return " ".join(w[:-2]), " ".join(w[-2:])


def split_caps(body: str) -> tuple[str, str | None]:
    """'SANCERRE Cuvée Edmond A Mellot' -> ('Sancerre Cuvée Edmond', 'A Mellot'); 'POL ROGER Réserve Brut' (a
    Champagne house in caps) -> ('Réserve Brut', 'Pol Roger')."""
    m = CAPS_HEAD.match(body)
    if not m or not m.group(2):
        return body, None
    head, rest = _cap(m.group(1)), m.group(2).strip()
    if re.search(r"(?i)\bbrut\b|blanc de|extra|nature|\bros[ée]\b|\bcuv[ée]e\b|dosage", rest) and \
            not re.search(r"(?i)cr[ée]mant|prosecco|cava|franciacorta|champagne", head):
        return rest, head
    label, prod = _producer_tail(rest)
    return clean_space(f"{head} {label}"), prod


def _row(vid: str, section: str, wine: str, producer: str | None, raw: str, price: float | None,
         vintage: int | None, fmt: int = 750, grapes: str | None = None, region: str | None = None) -> WineRow:
    wine = _tidy(re.sub(r"\s*\((?:[^()]*\b(?:disg|disgorged|base)\b[^()]*)\)", "", wine, flags=re.I))
    if wine[:1].islower():
        wine = wine[0].upper() + wine[1:]
    producer = (_tidy(producer) or None) if producer else None
    flags = [] if producer else ["producer_missing"]
    if price is None:
        flags.append("price_missing")
    return WineRow(venue_id=vid, section=section or "", wine=wine, producer=producer, vintage=vintage,
                   format_ml=fmt, price_bottle=price, grapes=grapes or None, region=region,
                   raw=clean_space(raw)[:400], flags=flags)


def _dedupe(rows: list[WineRow]) -> list[WineRow]:
    seen, out = set(), []
    for r in rows:
        k = (re.sub(r"[^a-z0-9]", "", _n(r.wine)), re.sub(r"[^a-z0-9]", "", _n(r.producer or "")), r.vintage,
             r.price_bottle, r.format_ml)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


BAD_FMT = re.compile(r"(?i)\b(?:375|500|187|250|1500|3000|1,500|3,000)\s?ml\b|\b(?:37\.5|50|150|300)\s?cl\b|\b(?:1\.5|3|6)\s?l(?:tr?)?\b|"
                     r"\bmagnum\b|\bhalf\b|jeroboam|rehoboam|methuselah|\bdemi\b(?!-sec)")


def _ny(vid: str, lines: list[str], split=split_pw, *, raw_in: list[str] | None = None, skip_extra: str | None = None, sweet_skip: bool = False,
        sticky: str | None = None, resume: str | None = None, start: str | None = None, stop: str | None = None,
        sub: bool = False, sub_first: bool = False, hdr_max: int = 60, bin_rx: str | None = r"^\d{3,5}\s+(?=\D)",
        min_price: float = 30, keep_rx: str | None = None, drop_rx: str | None = None, pre=None,
        join_next: bool = False, need_year: bool = False, sec_default: str = "?", reset_sub_on_colour: bool = True,
        title=None, noskip: str | None = None, colour_fn=None, grapes_next: bool = False,
        champ_sticky: bool = False, sub_rx: str | None = None, sub_as_grapes: bool = False,
        pipe_only: bool = False) -> list[WineRow]:
    """Generic 'one wine per line, price at the end' reader (see the module docstring)."""
    skip_rx = re.compile(SKIP_BASE + (("|" + SWEET) if sweet_skip else "") + (("|" + skip_extra) if skip_extra else ""), re.I)
    sticky_rx = re.compile(sticky, re.I) if sticky else None
    resume_rx = re.compile(resume, re.I) if resume else None
    colour_fn = colour_fn or _colour
    rows: list[WineRow] = []
    section, subhdr, base_sub, skip, stick = sec_default, None, None, False, False
    started = start is None
    raw_in = [x.replace("\t", "    ") for x in lines]
    lines = [clean_space(x.replace("\t", " ")) for x in lines]
    lines = [x for x in lines if x]
    lines = _join_sup(lines)
    if pre:
        lines = pre(lines)
    last_entry = -9
    if pre and getattr(pre, "raw_lines", False):
        lines = [clean_space(x) for x in pre(raw_in)]
    for i, s in enumerate(lines):
        if not started:
            started = bool(re.search(start, s, re.I))
            if not started:
                continue
        if stop and re.search(stop, s, re.I):
            break
        e = parse_entry(s, bin_rx=bin_rx, min_price=min_price)
        if e is not None:
            last_entry = i
        elif grapes_next and last_entry == i - 1 and s.upper() != s and not re.search(r"\d", s):
            if rows and rows[-1].raw.startswith(lines[i - 1][:30]) and not rows[-1].grapes:
                rows[-1].grapes = s
            continue
        if e is None or (need_year and not e[3]):
            if e is None and PRICE_TAIL.match(re.sub(bin_rx or "^$", "", s)) and not YEAR_RX.search(s[-6:]):
                continue                                  # a cheap line (glass price, note): neither header nor wine
            hs = re.sub(r"\s*\d+\s*$", "", s) if re.search(r"[A-Za-z]{3}.*\s\d{1,2}$", s) else s   # page numbers
            if len(hs) > hdr_max or (hs[:1].islower() and hs.lower() == hs and not title) or re.search(r"[.!?]\s*$", hs) and len(hs) > 30:
                continue
            if re.fullmatch(r"[\d\s|.$]*", hs):
                continue
            hn = hs + " | " + hs.replace(" ", "") if re.search(r"\b\w \w \w\b", hs) else hs
            if noskip and re.search(noskip, hn, re.I):
                is_skip = False
            else:
                is_skip = bool(skip_rx.search(hn))
            col = colour_fn(hn)
            if is_skip:
                skip = True
                stick = bool(sticky_rx and sticky_rx.search(hn))
                if col:
                    section = col
                continue
            if stick and not (resume_rx and resume_rx.search(hn)):
                continue
            stick, skip = False, False
            if col and champ_sticky and section == "Sparkling" and col in ("White", "Rosé") and \
                    not re.search(r"(?i)white|wine|vin\b|vino", hs):
                col = None                                  # 'Blanc', 'Rosé' inside the Champagne pages
            if col and sub and col == section and "|" not in hs and section != "?":
                col = None                                  # 'BLANC DE BLANCS' inside Champagne: a sub-header
            if col:
                section = col
                if reset_sub_on_colour:
                    subhdr = base_sub = None
                if sub and "|" in hs:
                    last = hs.split("|")[-1].strip()
                    base_sub = subhdr = last if _n(last) not in BROAD - {"champagne"} | COUNTRIES and \
                        not re.fullmatch(r"(?i)sparkling|white|red|ros[eé]|orange|sweet", last) and \
                        not (pipe_only and sub_rx and not re.search(sub_rx, last, re.I)) else None
                continue
            if sub and pipe_only:
                continue
            if sub:
                hs2 = re.sub(r"\s*\((?:cont|continued)[^)]*\)", "", re.split(r" - | \| ", hs)[-1]).strip()
                geo = any(_n(w) in COUNTRIES for w in re.split(r"\s*(?:[,&|/]|\band\b)\s*", hs2))
                subhdr = base_sub if (GENERIC_SUB.search(hs2) or _n(hs2) in COUNTRIES | BROAD or geo or
                                      (sub_rx and not re.search(sub_rx, hs2, re.I))) else hs2
            continue
        if skip:
            continue
        body, vint, price, _ = e
        if BAD_FMT.search(s):
            continue
        if keep_rx and not re.search(keep_rx, s, re.I):
            continue
        if drop_rx and re.search(drop_rx, s, re.I):
            continue
        body = re.sub(r"(?i)\s*\(?\b750\s?ml\b\)?", "", body)
        wine, prod = split(body)
        wine = _tidy(_strip_geo_tail(_tidy(wine)))
        grapes = _cap(subhdr) if sub_as_grapes and subhdr else None
        if sub and subhdr and not sub_as_grapes:
            sh = _cap(subhdr)
            if prod is None:
                prod, wine = wine, sh
            elif _n(sh) not in _n(wine):
                wine = f"{sh} {wine}"
        if not wine:
            continue
        if title:
            wine, prod = title(wine), title(prod) if prod else prod
        sec = section
        if sec in ("White", "Red", "?") and re.search(r"(?i)\bros[eé]\b|\brosado\b|\brosato\b", wine) and \
                not re.search(r"(?i)champagne|brut|sparkling|cr[eé]mant|cava\b|ros[eé] de", wine):
            sec = "Rosé"
        rows.append(_row(vid, sec, _cap(wine), _cap(prod) if prod else None, s, price, vint, grapes=grapes))
    return _dedupe(rows)


def _split_left_label(lines: list[str]) -> list[str]:
    """'GERMANY     Cantzheim, der Wiltinger, Saar 2024   95' -> 'GERMANY' + 'Cantzheim, …' (a label column on the left)."""
    out = []
    for s in lines:
        m = re.match(r"^\s*([A-ZÀ-Ý][A-ZÀ-Ý .&'’-]{2,}?)\s{2,}(\S.*\d)\s*$", s)
        if m and not re.search(r"[a-z]", m.group(1)):
            out += [m.group(1), m.group(2)]
        else:
            out.append(s)
    return out


_split_left_label.raw_lines = True


def _forgione_fix(lines: list[str]) -> list[str]:
    out = []
    for s in lines:
        s = re.sub(r"\b(19|20)(\d)\s+(\d)\b", r"\1\2\3", s)              # '202 3'
        s = re.sub(r"\b((?:19|20)\d)\s+(\d)\b", r"\1\2", s)
        s = re.sub(r"\b(19|20)\s+(\d{2})\b", r"\1\2", s)                   # '20 18'
        s = re.sub(r"(\d),\s+(\d{3})\s*$", r"\1,\2", s)                    # '3, 600'
        s = re.sub(r"(\s{2,}\d{1,2})\s(\d)\s*$", r"\1\2", s)               # '45 5' at the end
        s = re.sub(r"(?<=\w)\s*-\s*(?=[A-Za-zÀ-ÿ’'])", "-", s) if not re.match(r"^\s*(?:RED|WHITE|ROS|SPARK|ORANGE)", s) else s
        s = re.sub(r"‘\s+", "‘", re.sub(r"\s+’", "’", s))
        s = re.sub(r"\bA\s+ÿ", "Aÿ", s)
        s = re.sub(r"Fran\s+çois", "François", s)
        s = re.sub(r"\bS\s+A\s+VOIE\b", "SAVOIE", s)
        if not re.search(r"[a-z]", s):
            s = clean_space(s.replace("ITAL IAN", "ITALIAN").replace("S A VOIE", "SAVOIE"))
            s = re.sub(r"^(PINOT NOIR|CHARDONNAY|CABERNET SAUVIGNON)\s*-.*", r"\1", s)
            if re.fullmatch(r"NORTHERN|CENTRAL|SOUTHERN|PROVENCE & .*|RED RH[OÔ]NE VARIETIES|JURA & SAVOIE|.*SPARKLING|"
                            r"OTHER .*|ALSACE|BORDEAUX BLANC|LOIRE VALLEY|VIN DE FRANCE|SPAIN|PORTUGAL|GERMANY|AUSTRIA", s):
                s = f"OTHER {s}" if not s.startswith("OTHER") else s     # region page heads: not part of the wine name
        out.append(s)
    return out


_forgione_fix.raw_lines = True


def _despace_heads(lines: list[str]) -> list[str]:
    """'ITA LIA N WHIT E' -> 'ITALIAN WHITE' for all-caps head lines; '(disgorged' + '10/22)  695' rejoined."""
    out = []
    for s in lines:
        if out and re.match(r"^\s*\d{1,2}/\d{2}\)", s) and "(disg" in out[-1]:
            out[-1] = re.sub(r"\s*\(disg.*$", "", out[-1]) + "  " + re.sub(r"^\s*\d{1,2}/\d{2}\)", "", s)
            continue
        if not re.search(r"[a-z\d]", s) and re.search(r"\b[A-Z]{1,3} [A-Z]{1,3}\b", s):
            s = re.sub(r"\s+", "", s)
            for w in ("ITALIAN", "AMERICAN", "WHITE", "RED", "ROSÉ", "ORANGE", "BUBBLES", "BOTTLE"):
                s = s.replace(w, f" {w} ")
            s = clean_space(s)
        out.append(s)
    return out


def split_grape_first(body: str) -> tuple[str, str | None]:
    """'Carricante, Benanti “Pietramarina” Etna Bianco, Sicily' -> ('Carricante “Pietramarina” Etna Bianco', 'Benanti')."""
    parts = [x.strip() for x in body.split(",") if x.strip()]
    if len(parts) < 2:
        m = re.match(r"^(.*?(?:Riserva|Bianco|Rosso)?)\s+([A-Z][\w.’'-]+(?:\s+[A-Z][\w.’'-]+)*)$", body)
        return (m.group(1), m.group(2)) if m else (body, None)
    grape, rest = parts[0], parts[1:]
    q = re.search(r"\s*([“\"‘][^”\"’]+[”\"’])\s*", rest[0])
    if q:
        prod = rest[0][:q.start()].strip()
        wine_bits = [grape, q.group(1), rest[0][q.end():].strip()] + rest[1:]
    else:
        prod = rest[0]
        wine_bits = [grape] + rest[1:]
    wine_bits = [b for b in wine_bits if b and _n(b) not in BROAD | COUNTRIES and not re.fullmatch(
        r"(?i)sicily|tuscany|piedmont|campania|campagnia|veneto|friuli|lombardy|lombardia|abruzzo|marche|umbria|"
        r"alto[- ]adige|emilia-romagna|california|oregon|aosta|sonoma|napa valley", b)]
    m = re.search(r"\s+(?:Sicily|Tuscany|Piedmont|Campania|Campagnia|Veneto|Friuli|Lombardy|Abruzzo|Marche|Umbria|"
                  r"Alto[- ]Adige|California|Aosta)$", wine_bits[-1])
    if m and len(wine_bits) > 1:
        wine_bits[-1] = wine_bits[-1][:m.start()]
    REG = (r"\s+(?:Napa Valley|Friuli|Sicily|Tuscany|Piedmont|Campania|Veneto|Alto[- ]Adige|California|Sonoma|"
           r"Willamette Valley)$")
    if prod:
        prod = re.sub(REG, "", prod)
    return clean_space(" ".join(wine_bits)), prod or None


def _sansabino_split(body: str) -> tuple[str, str | None]:
    if "," not in body:                                # 'Pietradolce “Barbagalli” Sicily': producer “label”
        b = re.sub(r"\s+(?:Sicily|Tuscany|Piedmont)$", "", body)
        q = re.search(r"[“\"]([^”\"]+)[”\"]", b)
        if q and q.start() > 0:
            head = b[:q.start()].strip()
            if GRAPE_HEAD.match(head) or re.match(r"(?i)nerello|frappato|aglianico", head):
                return b, None
            return clean_space(q.group(0) + " " + b[q.end():]), head
        return b, None
    return split_grape_first(body)


def _noort_colour(h: str) -> str | None:
    """The Noortwyck heads its pages with grapes and regions, not colours."""
    t = _n(h)
    if re.search(r"champagne|sparkling|meunier", t):
        return "Sparkling"
    if re.search(r"skin contact", t):
        return "Orange"
    if re.fullmatch(r"rose", t):
        return "Rosé"
    if re.search(r"riesling|gruner|sauvignon blanc|chenin|whites|white burgundy|chablis|meursault|puligny|chassagne|"
                 r"appellations of burgundy|chardonnay", t):
        return "White"
    if re.search(r"beaujolais|^burgundy$|passetoutgrains|cote de nuits|cote de beaune|regions of burgundy|pinot noir|"
                 r"rhone|nebbiolo|reds|bordeaux|cabernet", t):
        return "Red"
    return None


def split_pipe_nosep(body: str) -> tuple[str, str | None]:
    """'Bosco del Merlo Prosecco Brut Millesimato | Veneto |' -> region columns after the pipe dropped."""
    return split_nosep(body.split("|")[0].strip())


def _pdf(split=split_pw, layout: bool | str = True, **kw):
    def fn(vid: str, raw: bytes) -> list[WineRow]:
        return _ny(vid, _bbox_lines(raw) if layout == "bbox" else _lines(raw, layout), split, **kw)
    return fn


REGION_IMPORTERS: dict = {}
REGION_FETCHERS: dict = {}


# ==================================================================================================
# per-list settings of the generic reader
# ==================================================================================================
SIMPLE = {
    # Le Coucou: '1126  Agrapart, 'Avizoise'  1996  1050' under 'WHITE | FRANCE | BURGUNDY' + 'CHABLIS'
    "b26_lecoucou": dict(sub=True, sticky=r"half", resume=r"^\w[\w ]+ \| [\w ]+ \| |around the world"),
}


def split_pw_dash(body: str) -> tuple[str, str | None]:
    """'Brovia, Blanc de Noirs, Anterse — Piemonte' -> region after the dash dropped."""
    return split_pw(re.split(r"\s+[—–]\s+", body)[0])


SIMPLE.update({
    # Altro Paradiso: 'Brovia, Blanc de Noirs, Anterse — Piemonte   2020   145'
    "b26_altroparadiso": dict(split=split_pw_dash, sweet_skip=True, start=r"^Italian Sparkling$", stop=r"^Magnums$"),
})
def _pages_title_first(raw: bytes, title_rx: str, layout: bool | str = "raw") -> list[str]:
    """pdftotext -raw prints the page title after the page's wines: move it back to the top of each page."""
    out: list[str] = []
    rx = re.compile(title_rx)
    for page in _pdf_text(raw, layout).split("\f"):
        lines = re.sub(r"[\x00-\x08\x0b-\x1f\x7f\u200b\u00ad\ufeff]", " ", _fix_ligs(page)).splitlines()
        titles = [x for x in lines if rx.search(x.strip())]
        out += titles + [x for x in lines if not rx.search(x.strip())]
    return out


def b26_onewhite(vid: str, raw: bytes) -> list[WineRow]:
    """One White Street: 'Producer, 'Label,' Appellation 2022 165' under page titles 'WHITE WINES OF FRANCE'
    (printed after the wines in the text layer); half bottles, glasses, magnums, sake, sweet / fortified
    wines and spirits skipped."""
    lines = _pages_title_first(raw, r"^(?:[A-Z][A-Z &'’,-]*(?:WINES?|BOT ?TLES|GL ?ASS|SPIRITS|FROM THE BAR)\b[A-Z &'’,-]*)$")
    return _ny(vid, lines, split_pw, bin_rx=None, sweet_skip=True, start=r"^SPARKLING WINES OF THE WORLD", sub=True,
               stop=r"^SPIRITS, BIT")


REGION_IMPORTERS["b26_onewhite"] = b26_onewhite

SIMPLE.update({
    # King: 'Pierre Morey, Les Tessons, Meursault 2021    375'
    "b26_king": dict(stop=r"^After-Dinner"),
    # Sartiano's: 'Bouchard Père & Fils, Corton-Charlemagne, 1998   1,190' (bottle pages only)
    "b26_sartianos": dict(start=r"^Wines By the Bottle", sweet_skip=True, sub=True, stop=r"^Spirits$"),
    # The Musket Room: '2021  Domaine des Croix, La Combe Bazin, Saint Romain   135'
    "b26_musket": dict(start=r"^Champagne$", sweet_skip=True, stop=r"^TEQUILA", bin_rx=None),
    # Corner Bar (Binwise): 'André Perret, Clos Chanson, Condrieu   2020   290'
    "b26_cornerbar": dict(start=r"^Rare Selections", champ_sticky=True),
    # San Carlo: 'Dal Forno Romano, Amarone della Valpolicella Monte Lodoletta  2016  895' + grapes line
    "b26_sancarlo": dict(start=r"CARTA DEI VINI", grapes_next=True, sweet_skip=True),
})
SIMPLE.update({
    # Minetta Tavern (word boxes: the dot leaders hide the prices from -layout): '1321} CHABLIS 1er Cru Vosgros Picq 2023 130.'
    "b26_minetta": dict(layout="bbox", split=split_caps, bin_rx=r"^\d{4}\s?\}\s*", start=r"^by the bottle",
                        sweet_skip=True, sec_default="Sparkling", stop=r"^Magnums$"),
})
def split_last_comma(body: str) -> tuple[str, str | None]:
    """'brunello di montalcino ‘vecchie vigne,’ siro pacenti' -> producer after the last comma."""
    m = re.match(r"^(.*?,[’']?)\s+([^,]+)$", body)
    if not m:
        return body, None
    return m.group(1).rstrip(",").replace(",’", "’").replace(",'", "'"), _strip_geo_tail(m.group(2))


def _strip_geo_tail(s: str) -> str:
    """'emidio pepe abruzzo' -> 'emidio pepe'; 'malvirà nv piemonte' -> 'malvirà'."""
    toks = s.split()
    changed = True
    while changed and len(toks) > 1:
        changed = False
        for k in range(min(4, len(toks) - 1), 0, -1):
            tail = _n(" ".join(toks[-k:]))
            if tail in BROAD or tail in COUNTRIES or tail in {"ca", "or", "napa valley", "sonoma", "sonoma coast", "nv", "valle d’aosta", "valle d'aosta", "emilia romagna",
                                                             "friuli-venezia giulia", "trentino", "piemonte", "sicilia"}:
                toks, changed = toks[:-k], True
                break
    return " ".join(toks)


SIMPLE.update({
    # Cecchi's: 'Hirsch 'San Andreas Fault' Sonoma Coast 2023   188' (no separator between producer and wine)
    "b26_cecchis": dict(split=split_nosep, start=r"^BOTTLES$", stop=r"^SPIRITS$", sweet_skip=True),
    # Lavagna: '276. Hilberg - Pasquero Nebbiolo d'Alba Superiore 2020   72'; the closing fridge list repeats wines
    "b26_lavagna": dict(split=split_nosep, bin_rx=r"^\d{1,4}\.\s*", start=r"CHAMPAGNE / FRIZZANTE", stop=r"WINES IN FRIDGE",
                        sticky=r"magnum", resume=r"^$"),
    # Marc Forgione: broken text layer -> rejoin '202 3', '45 5', '3, 600', 'Romanée - Conti'
    "b26_forgione": dict(split=split_nosep, pre=_forgione_fix, sub=True, start=r"^BY THE$|^SPARKLING WINE$", sweet_skip=True,
                         stop=r"^(?:ALTERNATIVE FORMATS|DESSERT|SWEET|FORTIFIED|LARGE FORMAT|MAGNUMS?|HALF BOTTLES?)\b"),
    # San Sabino: 'Grape, Producer “Label” Region YEAR  price'; letter-spaced page heads
    "b26_sansabino": dict(split=lambda b: _sansabino_split(b), pre=_despace_heads, start=r"^HALF BOTTLES$|^BUBBLES$",
                          sticky=r"^HALF BOTTLES$", resume=r"^BUBBLES$", sweet_skip=True,
                          stop=r"^(?:DESSERT|SWEET|LARGE FORMAT|MAGNUMS?|AMARI|SPIRITS|COGNAC|WHISK)"),
    # The Noortwyck (Binwise): left label column (colour or country), grape headers -> grapes
    "b26_noortwyck": dict(pre=_split_left_label, sweet_skip=True, start=r"^CHAMPAGNE$", colour_fn=lambda h: _noort_colour(h),
                          sub=True, stop=r"^SWEET WINES$"),
    # Portale: 'Producer Wine Appellation | Region | YEAR   price'
    "b26_portale": dict(split=split_pipe_nosep, start=r"^WINES BY THE BOTTLE|^SPARKLING$", sweet_skip=True, sub=True,
                        stop=r"^DESSERT WINE$", pipe_only=True, sub_rx=r"^(?:barolo|barbaresco|champagne)$"),
    # Anton's: '948 Patrick Piuze, Montmains 1er Cru 2025   215' under appellation headers; the bin precedes the name
    "b26_antons": dict(sub=True, sweet_skip=True, start=r"^CHAMPAGNE$"),
    # L'Artusi: 'brunello di montalcino ‘vecchie vigne,’ siro pacenti 2017    300' (lower case)
    "b26_lartusi": dict(split=split_last_comma, title=_lc_title, stop=r"^spirits$", bin_rx=None),
})
REGION_IMPORTERS.update({k: _pdf(**v) for k, v in SIMPLE.items()})


# ==================================================================================================
# HTML lists
# ==================================================================================================
def _html_lines(raw: bytes, drop=("script", "style", "noscript")) -> list[str]:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(raw.decode("utf-8", errors="replace"), "lxml")
    for t in soup(list(drop)):
        t.decompose()
    out = []
    for line in soup.get_text("\n").splitlines():
        line = re.sub(r"\s+", " ", line.replace("\u200b", "")).strip()
        if line:
            out.append(line)
    return out


APOS_YEAR = re.compile(r"\s*[’‘'`\\]+\s*(\d{2})\s*$|\s+((?:19|20)\d{2})\s*$|\s+(NV|N\.V\.)\s*$")
CHAMP_KW = re.compile(r"\s(?=(?:Blanc de|Blanc des|Brut|Extra|Grand Cru|1er|Premier|Rosé|R[ée]serve|Mill[ée]sim|Cuv[ée]e|Comtes|"
                      r"Clos|Collection|Vintage|Grande|La Grande|Dom |Cristal|Special|Spécial|Sp[ée]ciale|“|\"|Non Dos|Nature|Zero)\b)")
GRAPE_HEAD = re.compile(
    r"^(?:Pinot Noir|Pinot Gris|Pinot Blanc|Pinot Meunier|Gamay|Mondeuse|Ploussard|Poulsard|Trousseau|Savagnin|Chardonnay|"
    r"Sauvignon Blanc|Sauvignon|Chenin Blanc|Chenin|Cabernet Franc|Cabernet Sauvignon|Merlot|Syrah|Grenache|Malbec|"
    r"Riesling|Gewurztraminer|Sylvaner|Muscat|Viognier|Blend|Red Blend|Melon|Aligoté|Grenache-Syrah|Cinsault|Carignan|"
    r"Mourv[eè]dre|Tannat|Negrette|N[ée]grette|Fer Servadou|Côt|Jacquère|Altesse|Roussanne|Marsanne|Clairette|Rolle|"
    r"Vermentino|Picpoul|Ugni Blanc|Colombard|Gros Manseng|Petit Manseng|Semillon|Sémillon)\b", re.I)


QUALIF = re.compile(r"(?i)^(?:1er|1st|premier|grand cru|blanc|rouge|villages?|vieilles|francs|sec\b|demi|cuv[ée]e)")


def _year2(y: str | None) -> int | None:
    if not y:
        return None
    if len(y) == 4:
        return int(y)
    v = int(y)
    return 2000 + v if v <= 30 else 1900 + v


def split_mixed(text: str, sub: str | None, section: str) -> tuple[str, str | None, int | None]:
    """'“Lavaux-St-Jacques” Harmand-Geoffroy ’21' under 'Gevrey-Chambertin 1er Cru' ->
    ('Gevrey-Chambertin 1er Cru “Lavaux-St-Jacques”', 'Harmand-Geoffroy', 2021). Producer and wine are not
    separated on these lists: a quoted label splits them, a leading grape belongs to the wine, a Champagne
    house comes before 'Brut', 'Blanc de Blancs'...; otherwise the line is the producer and the wine is the
    appellation sub-header."""
    text = re.sub(r"\s*\((?:[^)]*(?:ml|cl|litre|liter|magnum)[^)]*)\)", "", text, flags=re.I).strip()
    vint = None
    m = APOS_YEAR.search(text)
    if m:
        vint = _year2(m.group(1) or m.group(2))
        text = text[:m.start()].strip()
    else:
        m = re.search(r"[’‘'`](\d{2})\b", text)
        if m:
            vint = _year2(m.group(1))
            text = (text[:m.start()] + text[m.end():]).strip()
    sub = _cap(sub) if sub else None
    q = re.search(r"[“\"]([^”\"]+)[”\"]", text)
    if q:
        before, label, after = text[:q.start()].strip(), q.group(0), text[q.end():].strip()
        if section == "Sparkling" and before and not GRAPE_HEAD.match(before):
            return clean_space(f"{label} {after}"), before, vint          # 'Pol Roger “Vinothèque” Brut'
        if after:
            head = before if before and not GRAPE_HEAD.match(before) and not QUALIF.match(before) else \
                " ".join(x for x in (sub, before) if x)
            return clean_space(f"{head} {label}"), after, vint
        return clean_space(" ".join(x for x in (sub, label) if x)), before or None, vint
    if section == "Sparkling":
        parts = CHAMP_KW.split(text, maxsplit=1)
        if len(parts) == 2:
            return clean_space(parts[1]), parts[0], vint
        return (sub or "Champagne"), text, vint
    g = GRAPE_HEAD.match(text)
    if g and text[g.end():].strip():
        return clean_space(" ".join(x for x in (sub, g.group(0)) if x)), text[g.end():].strip(), vint
    p = re.search(r"\s(?=(?:(?:Domaine|Dom\.|Ch[aâ]teau|Clos|Maison|Mas|Famille|Cave|Vignobles)\b|[A-Z]{1,2}&?[A-Z]?\s[A-Z]|[A-Z]\.\s?[A-Z]))", text)
    if p:
        head = text[:p.start()].strip()
        if QUALIF.match(head) and sub:
            head = f"{sub} {head}"
        return head, text[p.end():].strip(), vint
    if sub:
        return sub, text, vint
    return text, None, vint


BIN_LINE = re.compile(r"^\d{4,5}$")
PRICE_LINE = re.compile(r"^\$?\s?(\d{2,5}(?:,\d{3})?)(?:\.\d{2})?$")


def b26_balthazar_html(vid: str, raw: bytes) -> list[WineRow]:
    """Balthazar: bin line, wine line(s) «Appellation “Label” Producer ’23», price line; appellation and colour
    headers in between. The bottle list starts at 'Champagne / Non Vintage' (glasses, carafes and half
    bottles come before); magnums and other formats are marked inline and skipped (Paolo)."""
    lines = _html_lines(raw)
    rows: list[WineRow] = []
    started, section, sub, skip = False, "?", None, False
    i = 0
    while i < len(lines):
        s = lines[i]
        if not started:
            if s == "Champagne" and i + 1 < len(lines) and lines[i + 1] == "Non Vintage":
                started, section = True, "Sparkling"
            i += 1
            continue
        if s == "Staff Portal":
            break
        if BIN_LINE.match(s):
            j, text = i + 1, []
            while j < len(lines) and not PRICE_LINE.match(lines[j]) and not BIN_LINE.match(lines[j]) and len(text) < 3:
                text.append(lines[j])
                j += 1
            if j < len(lines) and PRICE_LINE.match(lines[j]):
                t = " ".join(text)
                price = float(PRICE_LINE.match(lines[j]).group(1).replace(",", ""))
                if not skip and not BAD_FMT.search(t) and not re.search(r"(?i)\(\d+ ?litre|0\.0%", t):
                    fmt = 620 if re.search(r"62 ?cl", t) else 750
                    wine, prod, vint = split_mixed(t, sub, section)
                    rows.append(_row(vid, section, wine, prod, t, price, vint, fmt=fmt))
                i = j + 1
                continue
            i = j
            continue
        if PRICE_LINE.match(s) or len(s) > 50:
            i += 1
            continue
        col = {"vin blanc": "White", "vin rouge": "Red", "vin reserve blanc": "White", "vin reserve rouge": "Red", "rosé": "Rosé", "sparkling": "Sparkling", "champagne": "Sparkling"}.get(s.lower())
        if col:
            section, sub, skip = col, None, False
        elif re.search(r"(?i)0\.0%|non.?alc|dessert|sweet|half", s):
            skip = True
        elif s.lower() not in ("non vintage", "vintage"):
            sub = s
        i += 1
    return _dedupe(rows)


REGION_IMPORTERS["b26_balthazar_html"] = b26_balthazar_html


# ==================================================================================================
# Babbo: 'bin  Producer Label grapes  YEAR  price' under appellation lines
# ==================================================================================================
GRAPES_TAIL = re.compile(r"\s((?:[a-zà-ÿ’'][\wà-ÿ’'.-]*(?:,\s*|\s+|\s*&\s*))*[a-zà-ÿ’'][\wà-ÿ’'.-]*)$")
GENERIC_WORDS = {_n(x) for x in (
    "cantina", "cantine", "tenuta", "tenute", "castello", "domaine", "azienda", "agricola", "fattoria", "podere",
    "i", "il", "la", "le", "lo", "cascina", "ca'", "ca’", "cà", "villa", "poderi", "vigneti", "terre", "san", "santa",
    "monte", "casa", "conti", "marchesi", "fratelli", "f.lli", "baron", "barone", "château", "chateau", "bodega",
    "weingut", "maison", "clos", "mas", "colle", "colli", "borgo", "case", "corte", "la", "del", "di", "de")}


def _neighbour_producers(texts: list[str], groups: list) -> list[str | None]:
    """Producer = the words a line shares with the neighbouring lines of the same block (lists that print
    'Producer Label' without a separator: 'Cantina Terlano Nova Domus' next to 'Cantina Terlano Rarita')."""
    out: list[str | None] = []
    n = len(texts)
    for i, t in enumerate(texts):
        w = t.split()
        best: list[str] = []
        for step in (-1, 1):
            j = i + step
            while 0 <= j < n and groups[j] == groups[i] and texts[j] == t:
                j += step
            if not (0 <= j < n and groups[j] == groups[i]):
                continue
            o = texts[j].split()
            k = 0
            while k < min(len(w), len(o)) and _n(w[k]) == _n(o[k]):
                k += 1
            if k > len(best):
                best = w[:k]
        if best and len(best) < len(w) + 1 and not all(_n(x) in GENERIC_WORDS for x in best):
            out.append(" ".join(best))
        else:
            out.append(None)
    return out


BABBO_BASE = {"BAROLO": "Barolo", "BARBARESCO": "Barbaresco", "CHIANTICLASSICO": "Chianti Classico",
              "BRUNELLODIMONTALCINO": "Brunello di Montalcino", "CHAMPAGNE": "Champagne", "TOSCANAIGT": "Toscana"}


def b26_babbo(vid: str, raw: bytes) -> list[WineRow]:
    """Babbo (pdftotext -raw): spaced page titles 'V I N I R O S S I | P I E M O N T E | B A R O L O', appellation
    or cru lines ('monvigliero', 'soave doc'), entries '29078 Zambon Vulcano durella NV 75'. Wine = appellation
    (+ cru) + label, grapes from the lower-case tail. Glass pours (BTG), the large-format pages and inline
    1.5 L bottles skipped (Paolo)."""
    lines = [clean_space(x) for x in _lines(raw, "raw")]
    ent = re.compile(rf"^(?:\d{{5}})\s+(?P<b>.+?)\s+(?P<y>{YEAR}|NV)\s+(?P<p>\d{{2,5}})$")
    items = []                                   # (section, wine-prefix, text, grapes, vintage, price, raw, group)
    section, base, sub, started, group = "?", None, None, False, 0
    for s in lines:
        if not s:
            continue
        spaced = bool(re.fullmatch(r"(?:[A-ZÀ-Ý’'&-]\s)+[A-ZÀ-Ý’'&-](?:\s\|\s(?:[A-ZÀ-Ý’'&-]\s)*[A-ZÀ-Ý’'&-])*", s))
        if spaced:
            packed = s.replace(" ", "")
            if packed.startswith("GRANDEFORMATO") and started:
                break
            if packed.startswith("VINIALBICCHIERE"):
                continue
            cols = {"VINISPUMANTI": "Sparkling", "VINIBIANCHI": "White", "VINIROSATI": "Rosé", "VINIROSSI": "Red",
                    "VINIDAMEDITAZIONE": "Sweet", "ROSE": "Sparkling"}
            for k, v in cols.items():
                if packed.startswith(k):
                    section, started, base, sub = v, True, None, None
                    group += 1
            tail = packed.split("|")[-1]
            if tail in BABBO_BASE:
                base, sub = BABBO_BASE[tail], None
                group += 1
            continue
        if not started:
            continue
        if s.startswith("BTG ") or re.fullmatch(r"\d{1,2}", s):
            continue
        m = ent.match(s)
        if m:
            if BAD_FMT.search(s):
                continue
            body = m.group("b")
            g = GRAPES_TAIL.search(body)
            grapes = None
            if g and g.start() > 0:
                grapes, body = g.group(1), body[:g.start()]
            if base == "Champagne" or not sub:
                prefix = base
            elif base and WINE_START.match(sub):
                prefix = sub                            # 'Rosso di Montalcino' on the Brunello pages
            else:
                prefix = " ".join(x for x in (base, sub) if x)
            y = m.group("y")
            items.append((section, prefix, body.strip(), grapes, int(y) if y.isdigit() else None,
                          float(m.group("p")), s, group))
            continue
        if re.search(r"\d", s) or len(s) > 60:
            continue
        group += 1
        t = re.sub(r"(?i)\s+\b(?:docg|doc|igt|igp|dop|uga)\b\.?$", "", s).strip()
        if re.match(r"(?i)comune e villag|comuni della|vdt$|montalcino (?:nord|sud)$", t) or _n(t) in BROAD | COUNTRIES:
            sub = None
            continue
        t = _lc_title(t) if t.lower() == t else _cap(t)
        if base and _n(t) == _n(base):
            sub = None
        else:
            sub = t
    prods = _neighbour_producers([x[2] for x in items], [x[7] for x in items])
    rows = []
    for (section, prefix, text, grapes, vint, price, rawl, _), prod in zip(items, prods):
        k = _known(text)
        if k and (not prod or len(k) < len(prod)) and text[len(k):].strip():
            prod = k
        if prod:
            label = text[len(prod):].strip()
        else:
            w, p = split_nosep(text)
            if p and w != text:
                label, prod = w, p
            else:
                label, prod = "", text
        wine = " ".join(x for x in (prefix, label) if x) or (grapes or "").title() or text
        rows.append(_row(vid, section, wine, prod, rawl, price, vint, grapes=grapes))
    return _dedupe(rows)


REGION_IMPORTERS["b26_babbo"] = b26_babbo


# ==================================================================================================
# Hearth: 'APPELLATION OR GRAPE   Label, Producer, 2023, Region, Country   95.'
# ==================================================================================================
def _despace(s: str) -> str:
    """'P I N O T N O I R Ottin' -> 'PINOTNOIR Ottin' is useless; keep letter-spaced caps runs readable by
    joining the single letters of each run ('P I N O T' -> 'PINOT') where pdftotext left word gaps (2+ spaces)."""
    return re.sub(r"\b(?:[A-ZÀ-Ý’'] ){2,}[A-ZÀ-Ý’']\b", lambda m: m.group(0).replace(" ", ""), s)


def b26_hearth(vid: str, raw: bytes) -> list[WineRow]:
    """Hearth: the bottle list starts at 'ORANGE, ROSÉ & CHILLED RED' (the holiday picks before repeat it). The
    caps head is the appellation / grape, the comma part before the vintage the producer; on the Champagne pages
    the caps head is the house. Magnum pages, after-dinner drinks and spirits skipped (Paolo)."""
    lines = [clean_space(x) for x in _lines(raw, True)]
    rows: list[WineRow] = []
    section, skip, started, champ = "?", False, False, False
    ent = re.compile(r"^(?P<head>(?:[A-ZÀ-Ý0-9’'&+.()!\-–]+\s?)+?)\s+(?P<rest>[^\s].*?)\s+(?P<p>\d{2,4})\s?\.\s*$")
    for s in lines:
        if not s:
            continue
        s = re.sub(r"\b(19|20)(\d) ?(\d)\b", r"\1\2\3", re.sub(r"\b((?:19|20)\d) (\d)\b", r"\1\2", s))
        if not started:
            started = s.startswith("ORANGE, ROSÉ & CHILLED RED")
            continue
        packed = s.replace(" ", "").upper()
        if packed.startswith("AFTERDINNER") or packed.startswith("SWEET&FORTIFIED"):
            break
        m = ent.match(s)
        if not m:
            if re.search(r"\d\s*\.?\s*$", s) or len(s) > 90:
                continue
            if "MAG" in packed and ("MAGNUM" in packed or packed.endswith("MAGS")) or \
                    re.match(r"SWEET|PORT&|FORTIFIED", packed):
                skip = True
                continue
            if packed.startswith("RESERVE,BYTHEBOTTLE"):
                skip = False
                continue
            champ = "CHAMPAGNE" in packed and "WHITE" not in packed
            if champ or "SPARKLING" in packed or "BUBBLES" in packed:
                section, skip = "Sparkling", False
            elif "ORANGE" in packed:
                section, skip = "Orange", False
            elif packed.startswith("ROS"):
                section, skip = "Rosé", False
            elif "RED" in packed and "REDWINEMAGS" not in packed:
                section, skip = "Red", False
            elif "WHITE" in packed:
                section, skip = "White", False
            continue
        if skip:
            continue
        head, rest, price = _despace(m.group("head")).strip(), m.group("rest"), float(m.group("p"))
        parts = [p.strip() for p in re.split(r"\s*,\s*", rest) if p.strip()]
        yi = next((i for i, p in enumerate(parts) if re.fullmatch(rf"{YEAR}|NV", p)), None)
        vint = int(parts[yi]) if yi is not None and parts[yi] != "NV" else None
        before = parts[:yi] if yi is not None else parts[:1]
        if not before:
            continue
        if champ:
            wine, prod = "Champagne " + ", ".join(before), _cap(head)
        else:
            prod = before[-1]
            wine = " ".join(x for x in (_cap(re.sub(r"\++$", "", head)), ", ".join(before[:-1])) if x)
        sec = section
        if re.search(r"(?i)\bros[ée]\b|rosato", head) and sec in ("White", "Red"):
            sec = "Rosé"
        rows.append(_row(vid, sec, wine, prod, s, price, vint))
    return _dedupe(rows)


REGION_IMPORTERS["b26_hearth"] = b26_hearth


# ==================================================================================================
# Emmett's on Grove: columns 'Producer | Label | YEAR | Appellation | price'
# ==================================================================================================
def b26_emmetts(vid: str, raw: bytes) -> list[WineRow]:
    """Emmett's on Grove (pdftotext -layout, columns split on wide gaps): '.' = no label. Bottle pages only
    (the glass pages come first); the large-format page (repeats), dessert wines and spirits skipped (Paolo)."""
    lines = _lines(raw, True)
    rows: list[WineRow] = []
    section, seen_glass, started = "?", False, False
    for s in lines:
        t = s.strip()
        if not t:
            continue
        if not started:
            if re.fullmatch(r"(?i)wine by the glass", t):
                seen_glass = True
            elif seen_glass and re.fullmatch(r"BY THE BOTTLE", t):
                started = True
            continue
        if re.match(r"(?i)large formats?$|dessert wines?$|spirits$", t):
            break
        f = re.split(r"\s{2,}", t)
        yi = next((i for i, x in enumerate(f) if re.fullmatch(rf"{YEAR}|NV", x)), None)
        if yi is None or not re.fullmatch(r"\d{1,2},\d{3}|\d{2,5}", f[-1]) or yi == 0:
            if len(f) == 1 and len(t) < 40 and not re.search(r"\d", t):
                col = _colour(t)
                if col and t.upper() != t or re.fullmatch(r"(?i)champagne|sparkling|ros[ée]|orange|white|red", t):
                    section = col or section
            continue
        if BAD_FMT.search(t):
            continue
        prod = re.sub(r"\s+\.$", "", f[0])
        label = " ".join(x for x in f[1:yi] if x != ".")
        app = " ".join(f[yi + 1:-1])
        y = f[yi]
        wine = " ".join(x for x in (app, label) if x and x != "VdF") or label or app
        if app == "VdF":
            wine = f"Vin de France {label}".strip()
        rows.append(_row(vid, section, wine, prod, t, float(f[-1].replace(",", "")), int(y) if y.isdigit() else None))
    return _dedupe(rows)


REGION_IMPORTERS["b26_emmetts"] = b26_emmetts


# ==================================================================================================
# HTML lists (BentoBox and similar): text line(s), then '$' and the price on their own lines
# ==================================================================================================
def _html_items(lines: list[str]):
    """Yields ('hdr', text) and ('wine', text, price): '$' + '140' lines (or '$140', '– · $88') close an entry."""
    buf: list[str] = []
    i = 0
    while i < len(lines):
        s = lines[i]
        price = None
        if s == "$" and i + 1 < len(lines) and re.fullmatch(r"[\d,]+(?:\.\d\d)?", lines[i + 1]):
            price, i = lines[i + 1], i + 1
        else:
            m = re.fullmatch(r"(?:(?:\$?\d+|–|-)\s*·\s*)?\$\s?([\d,]+)(?:\.\d\d)?", s)
            if m:
                price = m.group(1)
        if price is not None:
            if buf:
                yield ("wine", buf[-1], float(price.replace(",", "")))
            buf = []
        else:
            for b in buf:
                yield ("hdr", b)
            buf = [s]
        i += 1
    for b in buf:
        yield ("hdr", b)


def b26_lafayette(vid: str, raw: bytes) -> list[WineRow]:
    """Lafayette: 'bin | [grape |] Producer Appellation ‘Label’ YEAR' then '$' / price; colour and region headers.
    Magnums marked inline are skipped (Paolo)."""
    rows: list[WineRow] = []
    section, sub, started = "?", None, False
    for it in _html_items(_html_lines(raw)):
        if it[0] == "hdr":
            h = it[1]
            if h == "Wine List":
                started = True
            elif not started:
                continue
            elif re.fullmatch(r"(?i)reservations|order online", h):
                break
            col = _colour(h) or (_colour("Rosé") if re.match(r"(?i)vins blancs & ros", h) else None)
            if re.fullmatch(r"(?i)vins? blancs?(?: & ros[eé])?", h):
                section = "White"
            elif h == "Rosé" and section == "Sparkling":
                section = "Sparkling Rosé"
            elif col:
                section = col
            sub = None if col or re.match(r"(?i)vins? ", h) else _cap(h)
            continue
        if not started:
            continue
        t, price = it[1], it[2]
        t = re.sub(r"^\d{4}\s*\|?\s*", "", t)
        if BAD_FMT.search(t):
            continue
        grapes = None
        if t.count("|") == 1 and (GRAPE_HEAD.match(t) or re.match(r"(?i)ros[ée]\s*\|", t)) or t.count("|") >= 2:
            g, t = [x.strip() for x in t.split("|", 1)]
            grapes = g.rstrip("+ ")
        if "|" in t:                                   # 'Château Larcis Ducasse | St. Émilion'
            a, b = [x.strip() for x in t.split("|", 1)]
            t = f"{a}, {b}"
        t = t.strip(" ,")
        p = parse_entry(t + f"  {int(price)}")
        if not p:
            continue
        body, vint = p[0], p[1]
        if "," in body:
            prod, wine = [x.strip() for x in body.split(",", 1)]
        else:
            wine, prod = split_nosep(body)
            if wine == body and grapes:
                wine, prod = grapes, body
        if wine[:1] in "‘'\"“" or re.fullmatch(r"(?i)vv|v\.v\.", wine):
            wine = f"{grapes or sub or ''} {wine}".strip()
        rows.append(_row(vid, section, _cap(wine), _cap(prod) if prod else None, it[1], price, vint, grapes=grapes))
    return _dedupe(rows)


def b26_viacarota(vid: str, raw: bytes) -> list[WineRow]:
    """Via Carota enoteca: 'wine, label, producer - YEAR - region - $price' (lowercase) under 'spumanti / bianchi /
    rosati / rossi'; the closing 'bottiglione' (1.5 / 3 L) list is skipped (Paolo)."""
    rows: list[WineRow] = []
    section = None
    cols = {"spumanti": "Sparkling", "bianchi": "White", "rosati": "Rosé", "rossi": "Red", "orange": "Orange"}
    for s in _html_lines(raw):
        k = s.strip().lower()
        if k in cols:
            section = cols[k]
            continue
        if k.startswith("bottiglion") or k.startswith("dolci"):
            section = None
            continue
        m = re.match(r"^(.*?)\s*-?\s*\b((?:19|20)\d{2}|nv)\b\s*-\s*(?:(.*?)\s*-\s*)?\$(\d[\d,]*)\s*(\(.*\))?$", s, re.I)
        if not section or not m or (m.group(5) and re.search(r"litri|magnum", m.group(5), re.I)):
            continue
        body = m.group(1).strip(" ,-")
        parts = [x.strip() for x in body.split(",") if x.strip()]
        prod = parts[-1] if len(parts) > 1 else None
        wine = ", ".join(parts[:-1]) if len(parts) > 1 else body
        title = lambda x: _lc_title(x.lower())
        vint = int(m.group(2)) if m.group(2).isdigit() else None
        rows.append(_row(vid, section, title(wine), title(prod) if prod else None, s, float(m.group(4).replace(",", "")),
                         vint, region=title(m.group(3)) if m.group(3) else None))
    return _dedupe(rows)


REGION_IMPORTERS.update({"b26_lafayette": b26_lafayette, "b26_viacarota": b26_viacarota})


def split_commas_mixed(body: str) -> tuple[str, str | None]:
    """'Nebbiolo, Ca'Viola, Caviót, Barolo' / 'Louis Barroul ‘La Boisselée’, Côte Rôtie' / 'Etna Bianco, Graci ‘Muganazzi’':
    a first part that is a grape or an appellation is the wine and the next is the producer; otherwise the first
    part is the producer; a quoted label goes with the wine."""
    parts = _drop_geo([x.strip() for x in re.split(r"\s*,\s*", body) if x.strip()])
    if not parts:
        return body, None
    labels = []

    def unq(x: str) -> str:
        q = re.search(r"\s*(‘[^’]{2,}’|“[^”]{2,}”|'[^']{2,}'|\"[^\"]{2,}\")", x)
        if q and q.start() > 0:
            labels.append(q.group(1))
            return (x[:q.start()] + x[q.end():]).strip()
        return x
    first = parts[0]
    if (GRAPE_ONLY.fullmatch(first) or GRAPE_HEAD.match(first) or WINE_START.match(first) or
            re.match(r"(?i)supertuscan|etna|chianti|brunello|barbera|barolo|barbaresco|sparkling|ros[ée]\b", first)) and len(parts) > 1:
        g = GRAPE_HEAD.match(first)
        if g and first[g.end():].strip() and len(parts) >= 2 and not GRAPE_ONLY.fullmatch(first) and \
                not WINE_START.match(first[g.end():].strip()) and not re.match(r"\s*(?:blanc|bianco|rouge|rosso|ramato|grigio)\b", first[g.end():], re.I):
            prod = first[g.end():].strip()               # 'Viognier Miner Family Winery'
            return ", ".join([g.group(0)] + parts[1:]), prod
        prod = unq(parts[1])
        return clean_space(" ".join([first] + labels + parts[2:3])), prod
    prod = unq(first)
    return clean_space(" ".join(labels + parts[1:2])) or first, prod if parts[1:] or labels else None


def b26_indochine(vid: str, raw: bytes) -> list[WineRow]:
    """Indochine (BentoBox): 'Producer ‘Label’, Appellation, Region, YEAR' or 'Grape, Producer, …' then '$' / price,
    under 'Country - Colour' headers. Sake and dessert sections are skipped (Paolo)."""
    rows: list[WineRow] = []
    section, started, sub = None, False, None
    for it in _html_items(_html_lines(raw)):
        if it[0] == "hdr":
            h = it[1]
            sub = h if GRAPE_ONLY.fullmatch(h) else None
            if h == "Wines":
                started = True
            elif h == "powered by BentoBox" and started:
                break
            col = _colour(h)
            if started and col:
                section = col
            if started and re.search(r"(?i)sake|dessert|sweet|port\b|half", h):
                section = None
            continue
        if not started or not section:
            continue
        t, price = it[1], it[2]
        if BAD_FMT.search(t):
            continue
        m = re.search(r",?\s*\b((?:19|20)\d{2}|NV)\s*$", t)
        vint = int(m.group(1)) if m and m.group(1).isdigit() else None
        body = t[:m.start()] if m else t
        wine, prod = split_commas_mixed(body.strip(" ,"))
        if sub and not GRAPE_HEAD.match(wine):
            wine, prod = (f"{sub} {wine}", prod) if prod else (sub, wine)
        rows.append(_row(vid, section, _cap(wine), _cap(prod) if prod else None, t, price, vint))
    return _dedupe(rows)


REGION_IMPORTERS["b26_indochine"] = b26_indochine


def _champagne_rose_first(fn):
    """The rosé page that sits inside the opening Champagne section holds sparkling rosés."""
    def imp(vid: str, raw: bytes) -> list[WineRow]:
        rows, opening = fn(vid, raw), True
        for r in rows:
            if r.section not in ("Sparkling", "Rosé"):
                opening = False
            if opening and r.section == "Rosé":
                r.section = "Sparkling Rosé"
        return rows
    imp.__doc__ = fn.__doc__
    return imp


REGION_IMPORTERS["b26_antons"] = _champagne_rose_first(REGION_IMPORTERS["b26_antons"])


def b26_sttropez(vid: str, raw: bytes) -> list[WineRow]:
    """St Tropez: 'Wine, Producer, YEAR' [Bio / Sommelier] 'glass · bottle' under Whites / Reds / Rosé / Sparkling;
    glass-only wines, 187 ml, magnums and dessert wines are skipped (Paolo)."""
    lines = _html_lines(raw)
    rows: list[WineRow] = []
    section, started, last = None, False, None
    cols = {"Whites": "White", "Reds": "Red", "Rosé": "Rosé", "Sparkling & Champagnes": "Sparkling"}
    for s in lines:
        if s == "Glass · Bottle":
            started = True
            continue
        if s in cols:
            section = cols[s]
            continue
        if started and re.match(r"(?i)magnums|dessert wines", s):
            section = None
            continue
        if re.search(r"(?i)gratuity charge", s):
            break
        m = re.fullmatch(r"(?:\$\d+|–)\s*·\s*(?:\$(\d[\d,]*)|–)", s)
        if m:
            if section and last and m.group(1) and not BAD_FMT.search(last) and \
                    not re.search(r"\b187\s?ml|btl|st\.? tropez", last, re.I):        # house labels skipped (Paolo)
                y = re.search(r",?\s*\b((?:19|20)\d{2}|NV)\s*$", last)
                body = last[:y.start()] if y else last
                vint = int(y.group(1)) if y and y.group(1).isdigit() else None
                parts = [x.strip() for x in body.split(",") if x.strip()]
                wine, prod = parts[0], None
                if len(parts) > 1:
                    if WINE_START.match(parts[1]) or _n(parts[1]) in BROAD:
                        wine = f"{parts[0]} {parts[1]}"
                    else:
                        prod = parts[1]
                rows.append(_row(vid, section, wine, prod, last, float(m.group(1).replace(",", "")), vint))
            last = None
            continue
        if started and not re.fullmatch(r"(?:✦ Sommelier)?(?: · )?(?:Bio)?|Alcohol", s):
            last = s
    return _dedupe(rows)


REGION_IMPORTERS["b26_sttropez"] = b26_sttropez


def b26_odeon(vid: str, raw: bytes) -> list[WineRow]:
    """The Odeon: 'Wine' line, then '“Label”, Producer, Region YEAR Country (notes)', then '[Glass $ n] [Bottle] $ n';
    Champagne entries put the house first and the cuvée in the second line. Glasses, half bottles, beer and
    cocktails are skipped (Paolo)."""
    lines = _html_lines(raw)
    try:
        start = max(i for i, s in enumerate(lines) if s == "Wine" and i + 3 < len(lines) and lines[i + 3].endswith("France"))
    except ValueError:
        start = next(i for i, s in enumerate(lines) if s == "Wine")
    rows: list[WineRow] = []
    section, text, i = "White", [], start + 1
    while i < len(lines):
        s = lines[i]
        if re.match(r"(?i)cocktails|draught beer|reservations", s):
            break
        if s in ("Glass", "Half", "half", "Bottle", "$"):
            prices, label = {}, "Bottle"
            while i < len(lines) and lines[i] in ("Glass", "Half", "half", "Bottle", "$"):
                if lines[i] != "$":
                    label = lines[i].title()
                elif i + 1 < len(lines) and re.fullmatch(r"[\d,]+", lines[i + 1]):
                    prices[label] = float(lines[i + 1].replace(",", ""))
                    label = "Bottle"
                    i += 1
                i += 1
            if len(text) >= 2 and "Bottle" in prices:
                name, det = text[-2], text[-1]
                for h in text[:-2]:
                    if re.match(r"(?i)pinot noir & gamay|syrah|merlot|cabernet|red|other reds", h):
                        section = "Red"
                    elif re.match(r"(?i)champagne|sparkling", h):
                        section = "Sparkling"
                    elif re.fullmatch(r"(?i)ros[ée]", h):
                        section = "Rosé"
                    elif re.fullmatch(r"(?i)orange", h):
                        section = "Orange"
                if not re.search(r"(?i)non.?alcoholic|zero", name + det):
                    raw_t = f"{name} | {det}"
                    det2 = re.sub(r"\s*\((?:organic|natural|biodynamic|chilled|[^)]*)\)\s*", " ", det).strip()
                    m = re.search(r"\b((?:19|20)\d{2}|NV)\b", det2)
                    vint = int(m.group(1)) if m and m.group(1).isdigit() else None
                    if not vint:
                        m2 = re.search(r"\b((?:19|20)\d{2})\b", name)
                        vint = int(m2.group(1)) if m2 else None
                        name = re.sub(r"\s*\b(?:Vintage\s+)?(?:19|20)\d{2}\b", "", name).strip()
                    det_body = det2[:m.start()].strip(" ,") if m else det2
                    q = re.match(r"^[“\"”]([^”\"“]+)[”\"“],?\s*(.*)$", det_body)
                    label_q = f"“{q.group(1)}”" if q else ""
                    rest = q.group(2) if q else det_body
                    parts = [x.strip() for x in rest.split(",") if x.strip()]
                    if section == "Sparkling" and not label_q:
                        if parts:
                            prod, wine = name, parts[0]
                        else:
                            sp = CHAMP_KW.split(name, maxsplit=1)
                            prod, wine = (sp[0], sp[1]) if len(sp) == 2 else (name, name)
                    elif label_q and (not parts or _n(parts[0]) in BROAD | COUNTRIES):
                        prod, wine = label_q.strip("“”"), name       # '“Domaine La Ligiére”, Rhône'
                    else:
                        prod = parts[0] if parts else None
                        wine = f"{name} {label_q}".strip()
                    rows.append(_row(vid, section, wine, prod, raw_t, prices["Bottle"], vint))
            text = []
            continue
        if not re.fullmatch(r"[\d,]+", s):
            text.append(s)
        i += 1
    return _dedupe(rows)


REGION_IMPORTERS["b26_odeon"] = b26_odeon


PEASANT_ROW = re.compile(r"^\s*([A-ZÀ-Ý][A-ZÀ-Ý’'.+/&\- ]*?[A-ZÀ-Ý+])\s+([a-zà-ÿ\"“”’'0-9].*?)\s+((?:19|20)\d{2}|nv)\b(.*?)\s{2,}(\d{2,4})\s*$")


def b26_peasant(vid: str, raw: bytes) -> list[WineRow]:
    """Peasant: 'GRAPE  producer, “label”, appellation YEAR  price' (producer in lower case) under region blocks;
    each block lists whites, then reds, each by rising price, so the colour comes from the grape where known and
    otherwise from the price restarting; the 'Rosa e arancia' block is orange, then rosé. Vermouth and large
    formats are skipped (Paolo)."""
    from .winecat import name_cat
    rows: list[WineRow] = []
    block, section, last_p, started = None, "White", 0.0, False
    for s in _lines(raw, True):
        t = s.strip()
        if re.match(r"^[A-Z][A-Z’' ]+\s:", t) or re.fullmatch(r"ROSA e ARANCIA|SPARKLING|LARGE FORMAT", t):
            started = started or re.match(r"^VALLE D", t) is not None
            block = t.split(":")[0].strip()
            section = {"ROSA e ARANCIA": "Orange", "SPARKLING": "Sparkling"}.get(block, "White")
            last_p = 0.0
            continue
        if not started or block == "LARGE FORMAT":
            continue
        m = PEASANT_ROW.match(s)
        if not m:
            continue
        grape, body, y, tail, price = m.group(1), m.group(2), m.group(3), m.group(4), float(m.group(5))
        g0 = grape.rstrip("+ ")
        if all(len(x) <= 3 for x in g0.split()):
            g0 = g0.replace(" ", "")                                   # 'P E T N AT', 'SP UM ANTE'
        grape = {"PETNAT": "Pét-Nat"}.get(g0, g0.title())
        if price < last_p - 5 and block not in ("SPARKLING",):
            section = {"White": "Red", "Orange": "Rosé"}.get(section, section)
        last_p = price
        c = name_cat(grape)
        sec = section
        if block not in ("SPARKLING", "ROSA e ARANCIA") and c in ("w", "r"):
            sec = "White" if c == "w" else "Red"
        body = re.sub(r"[”\"]([^“”\"]*)”", r"“\1”", body.replace("\"", "“", 1)) if body.count("\"") == 1 else body
        parts = [x.strip() for x in re.split(r",\s*", body + tail) if x.strip()]
        prod = _lc_title(parts[0].lower()) if parts else None
        rest = " ".join(parts[1:]).strip()
        rest = re.sub(r"\s*-\s*piwi grape", "", rest).replace("”", "“", 1) if rest.startswith("”") else \
            re.sub(r"\s*-\s*piwi grape", "", rest)
        wine = clean_space(f"{grape} {_lc_title(rest.lower())}") if rest else grape
        rows.append(_row(vid, sec, wine, prod, s, price, int(y) if y.isdigit() else None, grapes=grape))
    return _dedupe(rows)


REGION_IMPORTERS["b26_peasant"] = b26_peasant
