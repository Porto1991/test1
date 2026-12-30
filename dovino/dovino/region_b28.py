"""Importers for Paolo's list of 30/12/2026, batch 28: New York venues (census 1786-1829, group newyork-3).

Sources are in sources_b28.json (ids ``n<census>_<slug>``). Prices are USD bottle prices as printed
(the sources carry "currency": "USD").

Most lists are PDFs or HTML pages with one wine per line and the bottle price at the end. ``_eng`` reads such
lines: it strips bin numbers and "$", follows the headers (a colour or grape header sets the colour, any
other short header is a sub-section such as a region), drops the sections Paolo asked to skip (by the glass,
half bottles, magnums and large formats, dessert / fortified wines, sake, cocktails, beer, spirits...) and
hands the line to a per-list splitter that returns (wine, producer). Every importer has the usual signature
``fn(venue_id, raw) -> list[WineRow]`` and is registered under a ``b28_`` name.
"""
from __future__ import annotations

import re

from .model import WineRow
from .region_b04 import COUNTRIES, REGIONS, REGION_RX, PRODUCER_RX, _n, _cap
from .shops import _pdf_text, _soup
from .textutil import clean_space

YEAR = r"(?:19[2-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<![\d$])({YEAR})(?!\d)")

SKIP_RX = re.compile(
    r"by the glass|\bglass(?:es)?\b|coravin|\bquartino|carafe|half[- ]?bottles?|\bhalf\b|halves|demi|\b375 ?ml|\b37\.5|"
    r"\b500 ?ml|\b187 ?ml|magnum|large[- ]formats?|big bottles|\b1\.5 ?l|\b3 ?l\b|jeroboam|formats?\b|"
    r"dessert|sweet|sticki|fortified|\bports?\b|porto\b|sherr|madeira|after dinner|"
    r"non[- ]?alc|alcohol[- ]free|zero[- ]proof|spirit[- ]free|\bn/a\b|beers?\b|lager|\bales?\b|cider|cocktail|spirits?\b|\bgin\b|whisk|"
    r"vodka|tequila|mezcal|\brum\b|brandy|cognac|armagnac|calvados|liqueur|cordial|digestiv|aperitiv|\bamar[oi]\b|"
    r"mocktail|\bsak[eé]\b|\bsoju\b|draft|draught|on tap|vermouth|vermut|bourbon|scotch|rye\b|agave|mixed drinks|"
    r"martini|spritz|soft drinks|juice|soda|coffee|\btea\b|water",
    re.I)
COLOUR_WORDS = [
    ("Sparkling", re.compile(r"champagne|sparkling|bubbl|fizz|cr[eé]mant|p[eé]tillant|p[eé]t[- ]nat|spumant|\bcava\b|"
                             r"franciacorta|prosecco|lambrusco|frizzant|espumoso", re.I)),
    ("Orange", re.compile(r"\borange\b|skin[- ]contact|on skins?|\bamber\b|macerat|ramato", re.I)),
    ("Rosé", re.compile(r"\bros[eé]s?\b|\brosato\b|\brosado\b|\bpink\b", re.I)),
    ("White", re.compile(r"\bwhites?\b|\bblancs?\b|\bbianch?[io]\b|\bblanco\b|\bweiss", re.I)),
    ("Red", re.compile(r"\breds?\b|\brouges?\b|\bross[io]\b|\btintos?\b", re.I)),
]
GRAPES_W = (r"chardonnay|sauvignon blanc|riesling|pinot gri[sg]i?o?|pinot blanc|pinot bianco|chenin|viognier|albari[nñ]o|"
            r"gr[uü]ner|gew[uü]rz|vermentino|assyrtiko|semillon|s[eé]millon|friulano|verdicchio|fiano|greco|falanghina|"
            r"arneis|godello|verdejo|moschofilero|malagousia|savatiano|roditis|furmint|white burgundy|"
            r"other whites|aromatic whites|white blends?")
GRAPES_R = (r"pinot noir|pinot nero|cabernet|merlot|syrah|shiraz|grenache|garnacha|tempranillo|malbec|zinfandel|"
            r"nebbiolo|sangiovese|barolo|barbaresco|brunello|super tuscan|chianti|amarone|aglianico|primitivo|"
            r"nero d.avola|xinomavro|agiorgitiko|mavrodaphne|gamay|"
            r"carmen[eè]re|petite sirah|mourv[eè]dre|cabernet franc|meritage|red blends?|other reds|"
            r"interesting reds|big reds")
GRAPE_W_RX = re.compile(GRAPES_W, re.I)
GRAPE_R_RX = re.compile(GRAPES_R, re.I)

PRICE_END = re.compile(r"(?<![\w.,'’‘`])\$?\s?(\d{1,2},\d{3}|\d{1,5})(?:\.(\d{2}))?\s*$")
TAIL_JUNK = " \t~/|–—-.·…_*,:;\u200b"
VINT_RX = re.compile(rf"(?<![\w$])(?:({YEAR})|[‘'’`] ?(\d{{2}}))(?![\w])|\bN\.?\s?V\.?\b|\bM\.?V\b|\bNon[- ]Vintage\b", re.I)


def _clean(s: str) -> str:
    s = s.replace("\u200b", "").replace("\xa0", " ").replace("\t", " ")
    return clean_space(s)


def split_price(s: str, max_prices: int = 3) -> tuple[str, list[float]]:
    """'Name 2022 $ 125 / 250' -> ('Name 2022', [125, 250]). A trailing year is a vintage, not a price."""
    prices: list[float] = []
    while len(prices) < max_prices:
        s = s.rstrip(TAIL_JUNK)
        m = PRICE_END.search(s)
        if not m:
            break
        tok = m.group(1).replace(",", "")
        if "$" not in m.group(0) and "," not in m.group(1) and re.fullmatch(YEAR, tok):
            break
        prices.insert(0, float(tok + ("." + m.group(2) if m.group(2) else "")))
        s = s[:m.start()]
    return s.rstrip(TAIL_JUNK), prices


def take_vintage(body: str) -> tuple[str, int | None]:
    """Remove the vintage (2019, '19, NV) from a wine line; return (rest, year)."""
    y = None
    for m in VINT_RX.finditer(body):
        if m.group(1):
            y = int(m.group(1))
        elif m.group(2):
            v = int(m.group(2))
            y = 2000 + v if v <= 30 else 1900 + v
        body = body[:m.start()] + " " + body[m.end():]
        break
    return _tidy(body), y


def _tidy(s: str | None) -> str:
    s = re.sub(r"(?:\s*\.){2,}", " ", s or "")
    s = re.sub(r"\s*\*+\s*", " ", s)
    s = re.sub(r"\(\s*\)", " ", s)
    s = re.sub(r"\s+,", ",", s)
    s = re.sub(r",\s*,", ",", s)
    return clean_space(re.sub(r"^[\s,;:–—\-|·•/]+|[\s,;:–—\-|·•/]+$", "", s))


def _parts(s: str) -> list[str]:
    out, buf, q = [], "", False
    for ch in s:                                   # split on commas outside quotes
        if ch in "\"“”":
            q = not q if ch == '"' else (ch == "“")
        if ch == "," and not q:
            out.append(buf)
            buf = ""
        else:
            buf += ch
    out.append(buf)
    return [p.strip() for p in out if p.strip()]


def _is_geo(p: str) -> bool:
    k = _n(p)
    return k in COUNTRIES or k in REGIONS or bool(REGION_RX.search(p)) and not PRODUCER_RX.search(p)


def _drop_geo(parts: list[str], keep: int = 1) -> tuple[list[str], list[str]]:
    geo = []
    while len(parts) > keep and _is_geo(parts[-1]):
        geo.insert(0, parts.pop())
    return parts, geo


GRAPE_NAME_RX = re.compile(
    r"\b(?:chardonnay|sauvignon blanc|sauvignon|riesling|pinot gri[sg]i?o?|pinot blanc|pinot bianco|pinot meunier|meunier|"
    r"chenin blanc|chenin|viognier|albari[nñ]o|alvarinho|gr[uü]ner veltliner|gew[uü]rz?traminer|vermentino|assyrtiko|"
    r"asyrtiko|s[eé]millon|friulano|verdicchio|fiano|falanghina|arneis|godello|verdejo|moschofilero|malagousia|furmint|"
    r"marsanne|roussanne|picpoul|aligot[eé]|muscat|moscato|torront[eé]s|pinot noir|pinot nero|cabernet sauvignon|"
    r"cabernet franc|cabernet|merlot|syrah|shiraz|grenache|garnacha|tempranillo|malbec|zinfandel|nebbiolo|sangiovese|"
    r"aglianico|primitivo|nero d.avola|xinomavro|agiorgitiko|gamay|carmen[eè]re|petite? sirah|petit verdot|"
    r"mourv[eè]dre|carignan[e]?|cinsault|barbera|dolcetto|corvina|rondinella|molinara|touriga nacional|mencia|timorasso|grillo|nascetta|catarratto|nerello mascalese|frappato|lagrein|teroldego|carricante|kerner|sylvaner|silvaner|"
    r"xarel[- ]?lo|macabeo|parellada|blaufr[aä]nkisch|zweigelt|tannat|pinotage|chasselas|trousseau|poulsard|savagnin)s?\b",
    re.I)


def _grapes_of(h: str | None) -> str | None:
    if not h:
        return None
    g = [m.group(0) for m in GRAPE_NAME_RX.finditer(h)]
    return ", ".join(dict.fromkeys(_cap(x.title()) for x in g)) or None


COUNTRY_HDR = COUNTRIES - {"california", "oregon", "washington", "sicily", "sardinia", "corsica", "tasmania", "crete"}


def _colour(h: str) -> str | None:
    h = re.sub(r"(?i)c[oô]tes? des blancs|blancs? de (?:blanc|noir)s?|\bblanc de\b|(?<=\w)-blanc", " ", h)
    for name, rx in COLOUR_WORDS:
        if rx.search(h):
            return name
    if GRAPE_W_RX.search(h) and not GRAPE_R_RX.search(h):
        return "White"
    if GRAPE_R_RX.search(h):
        return "Red"
    return None


# ==========================================================================
# splitters: body (vintage and price removed) + context -> (wine, producer)
# ==========================================================================

CLASS_RX = re.compile(r"(?i)^(?:\d\w*|premier|grand|1er|2[ie]+me|3[ie]+me|4[ie]+me|5[ie]+me|cru|class[eé]|bourgeois|"
                      r"exceptionnel|superieur|sup[eé]rieur|\s)+$")


def _lead_grapes(parts: list[str], ctx: dict) -> list[str]:
    """Leading grape names ('Pinot Noir, Chardonnay, Producer, …') go to ctx['grapes_line']."""
    g = []
    while len(parts) > 1 and GRAPE_NAME_RX.fullmatch(parts[0].strip()):
        g.append(parts.pop(0))
    if g:
        ctx["grapes_line"] = ", ".join(g)
    return parts


def _fallback_wine(ctx: dict, geo: list[str]) -> str | None:
    sub = ctx.get("sub")
    if sub and not _colour(sub) and not re.search(r"(?i)united states|international|other|^usa$", sub):
        return _cap(sub)
    g = (_grapes_of(ctx.get("chead")) or "").split(",")[0] or None
    if geo:
        return f"{g}, {geo[0]}" if g else geo[0]
    return g


APPELLATION_RX = re.compile(
    r"(?i)^(?:chablis|sancerre|pouilly|meursault|puligny|chassagne|corton|ch[aâ]teauneuf|gigondas|vacqueyras|c[oô]te|"
    r"c[oô]tes|hermitage|crozes|cornas|condrieu|saint[- ]joseph|st\.? joseph|barolo|barbaresco|brunello|rosso di|"
    r"chianti|amarone|valpolicella|bolgheri|vino nobile|montepulciano|etna|taurasi|soave|gavi|langhe|rioja|ribera|"
    r"priorat|bordeaux|bourgogne|burgundy|pauillac|margaux|pomerol|saint[- ][eé]milion|st\.? [eé]milion|"
    r"saint[- ]julien|st\.? julien|saint[- ]est[eè]phe|pessac|graves|sauternes|haut[- ]m[eé]doc|m[eé]doc|"
    r"gevrey|chambolle|vosne|nuits|morey|vougeot|clos de vougeot|pommard|volnay|beaune|santenay|savigny|aloxe|"
    r"marsannay|fixin|mercurey|givry|rully|macon|m[aâ]con|saint[- ]v[eé]ran|vouvray|savenni[eè]res|chinon|"
    r"bourgueil|muscadet|morgon|fleurie|moulin|brouilly|juli[eé]nas|chiroubles|bandol|cahors|madiran|"
    r"champagne|prosecco|cava|franciacorta|montrachet|bâtard|batard|echezeaux|[eé]ch[eé]zeaux|richebourg|"
    r"la t[aâ]che|romanée|musigny|chambertin|grands? cru|1er cru|premier cru)\b")


def _swap_appellation(parts: list[str]) -> list[str]:
    """'Chablis 1er Cru, Domaine X, Label' (appellation first) -> 'Domaine X, Chablis 1er Cru, Label'."""
    if len(parts) >= 2 and APPELLATION_RX.match(parts[0]) and not APPELLATION_RX.match(parts[1]) \
            and not PRODUCER_RX.search(parts[0]):
        return [parts[1], parts[0]] + parts[2:]
    return parts


def sp_pw(body: str, ctx: dict) -> tuple[str, str | None]:
    """'Producer, "Label", Region, Country' -> wine = label (+ appellation), producer."""
    parts, geo = _drop_geo(_swap_appellation(_lead_grapes(_parts(body), ctx)))
    prod = parts[0]
    rest = [p for p in parts[1:] if not GRAPE_NAME_RX.fullmatch(p)]
    if not rest or CLASS_RX.match(", ".join(rest)):
        base = _fallback_wine(ctx, geo) or ctx.get("grapes_line") or prod
        return (f"{base} {', '.join(rest)}" if rest else base), prod
    wine = ", ".join(rest)
    base = _hdr_base(ctx, wine)
    if base and not APPELLATION_RX.search(wine) and not HDR_BASE_RX.search(wine) and not GRAPE_NAME_RX.search(wine):
        wine = f"{base} {wine}"
    return wine, prod


def sp_wp(body: str, ctx: dict) -> tuple[str, str | None]:
    """'Wine, (Label,) Producer, Region' -> wine, producer (the last non-geographic part)."""
    parts, geo = _drop_geo(_parts(body))
    if len(parts) == 1:
        m = re.match(r"(?i)^((?:ch[aâ]teau|clos|domaine|vieux ch[aâ]teau)\s+[^,]+?)(?:\s+\d\w*\s+(?:grand\s+)?cru.*)?$", parts[0])
        return parts[0], (m.group(1) if m else None)
    if re.match(r"(?i)^(?:ch[aâ]teau|ch\.)\s", parts[0]) and not PRODUCER_RX.search(parts[-1]):
        return ", ".join(parts), parts[0]
    return ", ".join(parts[:-1]), parts[-1]


def sp_dash(body: str, ctx: dict) -> tuple[str, str | None]:
    """'APPELLATION - Label - Producer' -> 'Appellation Label', producer (last dash part)."""
    parts = [p.strip() for p in re.split(r"\s+[-–—]\s+", body) if p.strip()]
    if len(parts) == 1:
        return sp_wp(body, ctx)
    return " ".join(_cap(p) for p in parts[:-1]), parts[-1]


# ==========================================================================
# generic line engine
# ==========================================================================

SMALL_WORDS = {"de", "du", "la", "le", "les", "des", "di", "del", "della", "d", "von", "van", "y", "et", "e", "da", "dos",
               "das", "der", "and", "&", "of", "the", "en", "sur", "lès", "les", "au", "aux", "l"}


def _prose(s: str) -> bool:
    """A description sentence rather than a producer / wine name."""
    words = re.findall(r"[^\W\d_][\w'’-]*", s)
    low = [w for w in words if w[0].islower() and w.lower() not in SMALL_WORDS]
    return len(low) >= 2 or len(words) > 9


def _section_like(h: str) -> bool:
    """A section title (colour, country, region, appellation, grape, format) rather than a producer's name."""
    k = _n(h)
    if PRODUCER_RX.match(h) and not SKIP_RX.search(h):
        return False
    return bool(_colour(h) or SKIP_RX.search(h) or k in COUNTRIES or k in REGIONS or GRAPE_NAME_RX.search(h)
                or APPELLATION_RX.match(h) and not PRODUCER_RX.match(h) or h.upper() == h and len(h) > 3
                or re.search(r"(?i)\bwines?\b|^(?:montagne de reims|vall[eé]e de la marne|c[oô]te des blancs|"
                             r"c[oô]te des bar|aube|piedmont|piemonte|tuscany|toscana|veneto|sicily|sicilia|"
                             r"campania|friuli|alto adige|lombardia|loire|jura|savoie|alsace|beaujolais|"
                             r"maconnais|m[aâ]connais|chablis|c[oô]te de nuits|c[oô]te de beaune|napa|sonoma|"
                             r"bordeaux|burgundy|rh[oô]ne|champagne|italy|france|spain|germany|austria|"
                             r"portugal|greece|california|oregon|washington|new york|super tuscans?|"
                             r"other|others|miscellaneous|grand cru|premier cru|1er cru)\b", h))


def sp_prodhdr(body: str, ctx: dict) -> tuple[str, str | None]:
    """Producer printed as a header above its wines (Sistina, Eli's Table)."""
    prod = ctx["state"].get("prod")
    parts, geo = _drop_geo(_parts(body))
    wine = ", ".join(parts)
    if not prod:
        return sp_wp(body, ctx)
    return wine, prod


def _is_header(s: str, maxlen: int) -> bool:
    if not s or len(s) > maxlen or re.search(r"[,;]$", s):
        return False
    if re.search(r"\d{3,}", s) and not re.search(r"(?i)\b(?:375|500|187|1\.5|750)\s?ml|\b1\.5 ?l", s):
        return False
    if re.match(r"^[a-z(\"“]|^(?:NV|MV|N\.V\.)\s", s):
        return False
    return True


def _eng(vid: str, lines: list[str], split=sp_pw, *, min_price: float = 30, max_price: float = 60000,
         start: str | None = None, stop: str | None = None, skip_extra: str | None = None,
         noskip: str | None = None, header_len: int = 48, bin_rx: str = r"^[A-Z]?\d{2,6}[A-Za-z]?\s+(?=\S)",
         price_pick=lambda p: p[-1], join: bool = True, colour_resets_skip: bool = True,
         header_filter=None, line_map=None, keep_formats: bool = False, skip_names: str | None = None,
         section_fixed: str | None = None, prod_headers: bool = False, skip_prose: bool = True,
         section_map=None) -> list[WineRow]:
    rows: list[WineRow] = []
    state: dict = {}
    colour, chead, sub, grape, skip = None, "", None, None, False
    started = start is None
    pending = ""
    skip_x = re.compile(skip_extra, re.I) if skip_extra else None
    noskip_x = re.compile(noskip, re.I) if noskip else None
    for raw_line in lines:
        s = _clean(raw_line)
        if line_map:
            s = line_map(s)
        if not s:
            continue
        if not started:
            started = bool(re.search(start, s, re.I))
            if not started:
                continue
        if stop and re.search(stop, s, re.I):
            break
        s2 = re.sub(bin_rx, "", s) if bin_rx else s
        had_bin = s2 != s
        s2 = re.sub(r"^BIN\s*#?\s*", "", s2, flags=re.I)
        body, prices = split_price(s2)
        if not prices:
            h = re.sub(r"(?i)\s*\(?\bcontinued\b\)?\s*…?", "", re.sub(r"^MAIN ", "", s2)).strip(" :*-–")
            if _is_header(h, header_len) and (header_filter is None or header_filter(h)) \
                    and not pending.endswith(",") and not had_bin:
                pending = ""
                if prod_headers and not _section_like(h):
                    state["prod"] = re.sub(r"\s+[-–]\s*[^-–]+$", "", h).strip()
                    continue
                state["prod"] = None if prod_headers else state.get("prod")
                is_skip = bool(SKIP_RX.search(h) or skip_x and skip_x.search(h))
                if noskip_x and noskip_x.search(h):
                    is_skip = False
                c = _colour(h)
                if is_skip:
                    skip = True
                    if c:
                        colour, chead, sub = c, h, None
                elif c:
                    colour, chead, sub = c, h, None
                    grape = h if (GRAPE_W_RX.search(h) or GRAPE_R_RX.search(h)) else None
                    if colour_resets_skip:
                        skip = False
                else:
                    if _n(h) in COUNTRY_HDR or re.fullmatch(r"(?i)united states|usa|domestic|imported|international|"
                                                         r"rest of the world|other countries|new world|old world", h):
                        chead, grape = colour or "", None
                    sub = h
                continue
            if join == "bin":
                pending = s2 if had_bin else (pending + " " + s2).strip() if pending and len(pending) < 120 else ""
            elif join:
                pending = (pending + " " + s2).strip() if len(pending) < 200 else s2
            else:
                state["line"] = None if _prose(s2) else s2
            continue
        if pending:
            body = pending + " " + body
            pending = ""
        if skip:
            continue
        price = price_pick(prices)
        if price is None or price < min_price or price > max_price:
            continue
        if not join and skip_prose and _prose(body):
            continue
        low = body.lower()
        if not keep_formats and re.search(r"magnum|\bmag\b|\b1\.5 ?l|1500 ?ml|\b3 ?l\b|jeroboam|\bhalf\b|\b375 ?ml|\b\d(?:\.\d)? ?lit(?:re|er)s?\b|"
                                          r"\b37\.5|\b500 ?ml|\b187 ?ml|rehoboam|methuselah", low):
            continue
        if skip_names and re.search(skip_names, body, re.I):
            continue
        body, vint = take_vintage(body)
        body = _tidy(body)
        if len(body) < 3:
            continue
        ctx = {"colour": colour, "chead": chead, "sub": sub, "grape": grape, "state": state}
        out = split(body, ctx)
        wine, prod = out[0], out[1]
        wine, prod = _tidy(wine), (_tidy(prod) or None) if prod else None
        if not wine:
            continue
        sec = section_fixed or " — ".join(x for x in (_cap(chead) if chead else colour, _cap(sub) if sub else None) if x) \
            or (colour or "")
        if colour and not _colour(sec) and not section_fixed:
            sec = f"{colour} — {sec}"
        if section_map:
            sec = section_map(sec, wine)
        rows.append(_row(vid, sec, wine, prod, s, price, vint, ctx.get("grapes_line") or _grapes_of(chead)))
        state["line"] = None
    return _dedupe(rows)


def _row(vid, section, wine, producer, raw, price, vintage, grapes=None, fmt=750) -> WineRow:
    flags = [] if producer else ["producer_missing"]
    if price is None:
        flags.append("price_missing")
    return WineRow(venue_id=vid, section=section or "", wine=_cap(wine), producer=_cap(producer) if producer else None,
                   vintage=vintage, format_ml=fmt, price_bottle=price, grapes=_cap(grapes) if grapes else None,
                   raw=clean_space(raw)[:400], flags=flags)


def _dedupe(rows: list[WineRow]) -> list[WineRow]:
    seen, out = set(), []
    for r in rows:
        k = (_n(r.wine), _n(r.producer or ""), r.vintage, r.price_bottle)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def _plines(raw: bytes, layout="raw") -> list[str]:
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", _pdf_text(raw, layout)).splitlines()


def _hlines(raw: bytes, root_sel: str | None = None) -> list[str]:
    soup = _soup(raw)
    for t in soup(["script", "style", "noscript", "svg", "header", "footer", "nav"]):
        t.decompose()
    root = soup.select_one(root_sel) if root_sel else soup
    if root is None:
        return []
    for br in root.find_all("br"):
        br.replace_with("\n")
    txt = root.get_text("\n")
    return [x for x in (clean_space(l) for l in txt.splitlines()) if x]


def _pdf(split=sp_pw, layout="raw", **kw):
    def fn(vid: str, raw: bytes) -> list[WineRow]:
        return _eng(vid, _plines(raw, layout), split, **kw)
    return fn


REGION_IMPORTERS: dict = {}
REGION_FETCHERS: dict = {}


def _despace(s: str) -> str:
    """'S A U V I G N O N B L A N C' -> 'SAUVIGNON BLANC' (letter-spaced headers)."""
    if re.fullmatch(r"(?:[A-ZÀ-Ý&] )+[A-ZÀ-Ý&]", s):
        return s.replace(" ", "")
    return s


REGION_IMPORTERS["b28_patroon_pdf"] = _pdf(sp_pw, start=r"^SPARKLING WINES$", line_map=_despace)


def sp_benoit(body: str, ctx: dict) -> tuple[str, str | None]:
    """Champagne: 'Producer - Label - Brut'; still wines: 'APPELLATION - Label - Producer'."""
    body = re.sub(r"(?i)\s*\b750 ?ml\b", "", body)
    parts = [p.strip() for p in re.split(r"\s+[-–—]\s+", body) if p.strip()]
    if ctx.get("colour") == "Sparkling" and not re.match(r"^[A-ZÀ-Ý' ]{4,}$", parts[0]):
        prod, rest = parts[0], parts[1:]
        return ("Champagne " + " ".join(rest)) if rest else "Champagne", prod
    if len(parts) == 1:
        return _cap(parts[0]), None
    return " ".join(_cap(p) for p in parts[:-1]), parts[-1]


REGION_IMPORTERS["b28_benoit_pdf"] = _pdf(sp_benoit, min_price=40, header_len=40,
                                          line_map=lambda s: "" if re.fullmatch(r"[/\- \d]+", s) else s)
REGION_IMPORTERS["b28_bobbyvans_pdf"] = _pdf(sp_pw, header_len=60, bin_rx=r"^\d{1,4}\s+", skip_names=r"\bsplit\b", line_map=lambda s: re.sub(r", (\d{2}) (\d+)$", r", '\1 \2", s.replace("Reisling", "Riesling")))


def sp_spark_pw(body: str, ctx: dict) -> tuple[str, str | None]:
    """Sparkling 'Producer, Cuvée'; still wines 'Wine, (Label,) Producer'."""
    return sp_pw(body, ctx) if ctx.get("colour") == "Sparkling" else sp_wp(body, ctx)


REGION_IMPORTERS["b28_caviarrusse_pdf"] = _pdf(sp_spark_pw, bin_rx=None, start=r"^Wine List$", stop=r"^Liquors & Spirits",
                                               line_map=lambda s: re.sub(r"\s*\bcontinued\b", "", s, flags=re.I))


GEO_TAIL = re.compile(r"(?i)\s*(?:\(\*\)\s*)+$|,?\s*[^,]*\s*[-–—]\s*(?:fr|ita?|esp|ca|usa|ny|or|wa|arg\.?|ch|chile|aus|nz|por|"
                      r"italy|france|spain|portugal|california|argentina|australia|germany|austria|brazil|uruguay|"
                      r"greece|oregon|washington|new york|canada|south africa)\.?\s*(?:\(\*\)\s*)*$")


def sp_plataforma(body: str, ctx: dict) -> tuple[str, str | None]:
    body = GEO_TAIL.sub("", body)
    body = re.sub(r",(?=\S)", ", ", body)
    return sp_pw(body, ctx)


REGION_IMPORTERS["b28_plataforma_pdf"] = _pdf(
    sp_plataforma, layout=True, start=r"^Champagnes & Sparkling Wines$", bin_rx=r"^\d{2,5}\s+",
    line_map=lambda s: "" if re.match(r"(?i)^bin\s*#", s) else s)


LEAD_GRAPE = re.compile(rf"^\s*(?:{GRAPE_NAME_RX.pattern}|blend|ros[eé]|\d+%)[\s,&]*(?:and\s+)?", re.I)


def _strip_lead_grapes(body: str, ctx: dict) -> str:
    """'Sauvignon Blanc, Sémillon Château X, …' -> 'Château X, …' (grapes kept in ctx)."""
    g = []
    while True:
        m = LEAD_GRAPE.match(body)
        if not m or len(body) - m.end() < 3:
            break
        g.append(m.group(0).strip(" ,&"))
        body = body[m.end():]
    if g:
        ctx["grapes_line"] = ", ".join(x for x in g if x and not x.endswith("%"))
    return body


SPARK_LEAD = re.compile(r"(?i)^(?:champagne(?: ros[eé])?|prosecco(?: superiore)?(?: ros[eé])?|cava(?: ros[eé])?|"
                        r"cr[eé]mant d[eu]'? ?\w+(?: ros[eé])?|franciacorta|sparkling(?: ros[eé]| wine)?|lambrusco|"
                        r"trento doc|pet[- ]nat)\s+")


def sp_grape_pw(body: str, ctx: dict) -> tuple[str, str | None]:
    """'Grape(s) Producer, "Label", Appellation' (grapes first, producer after); 'Champagne Producer, Cuvée'."""
    m = SPARK_LEAD.match(body)
    if m:
        w, p = sp_pw(body[m.end():], ctx)
        return f"{m.group(0).strip()} {w}" if w != p else m.group(0).strip(), p
    return sp_pw(_strip_lead_grapes(body, ctx), ctx)


REGION_IMPORTERS["b28_docks_pdf"] = _pdf(sp_grape_pw, bin_rx=r"^\d{1,4}\s+", start=r"^Rosé Wines$", skip_extra=r"^pg\.|certified|biodynamic",
                                         line_map=lambda s: "" if re.match(r"(?i)^(?:certified|biodynamic)", s) else
                                         re.sub(r"(?i)\s*\bcontinued\b", "", s))


QUOTED = re.compile(r"[\"“”]([^\"“”]+)[\"“”]")


def sp_quoted(body: str, ctx: dict) -> tuple[str, str | None]:
    """'Producer "Label" (Region)': the label is in quotes; without one, a grape header names the wine."""
    region = None
    m = re.search(r"\(([^)]*)\)\s*$", body)
    if m:
        region, body = m.group(1).strip(), body[:m.start()].strip()
    q = QUOTED.search(body)
    g = (_grapes_of(ctx.get("chead")) or "").split(",")[0] or None
    if q:
        prod = body[:q.start()].strip(" ,")
        wine = (q.group(1) + " " + body[q.end():]).strip(" ,")
        if prod:
            return wine, prod
        return wine, None
    if g and ctx.get("colour") != "Sparkling":
        return (f"{g}, {region}" if region else g), body
    sub = ctx.get("sub")
    if sub and APPELLATION_RX.match(sub) and not ctx.get("colour") == "Sparkling":
        return _cap(sub), body
    return body, None


REGION_IMPORTERS["b28_gallaghers_pdf"] = _pdf(sp_quoted, start=r"^MOCKTAILS$", stop=r"^SPIRITS$|^MAGNUM BOTTLES$")


def _dots(s: str) -> str:
    """Dot leaders: 'Name 2023.  .  .  . 85' -> 'Name 2023 85'."""
    s = re.sub(r"(?:\s*\.(?=[\s.]|\d)){2,}\s*", " ", s)
    s = re.sub(rf"(?<=\d{{4}})\.(?=\s*\d)|(?<=\bNV)\.(?=\s*\d)", " ", s)
    return clean_space(s)


def sp_apw(body: str, ctx: dict) -> tuple[str, str | None]:
    """'APPELLATION (or grape), Producer, Label, Region' -> 'Appellation Label', producer."""
    parts, geo = _drop_geo(_parts(body))
    if len(parts) == 1:
        return _cap(parts[0]), None
    if ctx.get("colour") == "Sparkling" and not SPARK_LEAD.match(parts[0] + " ") and not APPELLATION_RX.match(parts[0]) \
            and not re.match(r"(?i)^(?:sparkling|ros[eé]|cr[eé]mant|prosecco|cava|champagne)", parts[0]):
        return ", ".join(parts[1:]), parts[0]                       # champagne houses: 'Producer, Cuvée'
    wine = _cap(parts[0]) + (", " + ", ".join(parts[2:]) if len(parts) > 2 else "")
    return wine, parts[1]


GREEK_GEO = {_n(x) for x in (
    "naoussa", "amyndeon", "amyntaio", "nemea", "mantinia", "santorini", "cote de meliton", "cotes de meliton",
    "slopes of meliton", "mount athos", "crete", "paros", "rhodes", "kefalonia", "drama", "macedonia", "attica",
    "peloponnese", "epanomi", "goumenissa", "rapsani", "thessaloniki", "florina", "kavala", "achaia", "arcadia", "ilia",
    "laconia", "patras", "samos", "limnos", "lemnos", "corfu", "evia", "tyrnavos", "zitsa", "metsovo", "monemvasia",
    "chalkidiki", "halkidiki", "thrace", "thessaly", "epirus", "ioannina", "fthiotida", "heraklion", "chania",
    "sitia", "peza", "archanes", "dafnes", "cyclades", "tinos", "naxos", "ikaria", "chios", "lesvos", "pella",
    "imathia", "kozani", "velvento", "siatista", "serres", "pangeon", "aegean", "korinthos", "corinth", "argos",
    "aigialeia", "messinia", "volos", "larissa", "karditsa", "meteora", "attiki", "markopoulo", "spata", "koropi",
    "kalavryta", "mesogia", "greece", "pdo naoussa", "pdo nemea", "pdo santorini",
)}


def sp_greek(body: str, ctx: dict) -> tuple[str, str | None]:
    """'Grape(s), (Label,) Producer, Region' (Molyvos): grapes lead, the producer is the last non-geographic part."""
    body = body.replace(" | ", ", ")
    parts = _parts(_strip_lead_grapes(body, ctx))
    grapes = ctx.get("grapes_line")
    sub = _n(ctx.get("sub") or "")
    geo = []
    while len(parts) > 1 and (_n(parts[-1]) in GREEK_GEO or _is_geo(parts[-1]) or _n(parts[-1]) == sub or
                              re.search(r"(?i)\b(?:pdo|pgi|mount|slopes|island|valley|plateau|highlands)\b", parts[-1])):
        geo.insert(0, parts.pop())
    kw = [i for i, p in enumerate(parts) if PRODUCER_RX.search(p) or re.search(r"(?i)\bktima\b|\bkt\.|winery|estate", p)]
    i = kw[-1] if kw else len(parts) - 1
    prod = parts[i]
    label = [p for j, p in enumerate(parts) if j != i]
    wine = ", ".join(x for x in [grapes] + label if x) or (geo[0] if geo else prod)
    if not label and geo and grapes:
        wine = f"{grapes}, {geo[0]}"
    return wine, prod


def sp_pipe(body: str, ctx: dict) -> tuple[str, str | None]:
    """'Producer | Label | Village' under appellation headers; 'Grape | Producer | Region' (Oceana)."""
    parts = [p.strip() for p in re.split(r"\s*\|\s*", body) if p.strip()]
    if len(parts) >= 3 and not re.match(r"(?i)^(?:1er|premier|grand|cru|brut|extra|rose|ros[eé]|blanc)", parts[-1]):
        parts = parts[:-1]
    if re.search(r",\s*[A-Z][a-z]+$", parts[-1]) and len(parts) > 1:
        parts[-1] = re.sub(r",\s*[A-Z][\w ]+$", "", parts[-1])        # 'Geyserville | Sonoma, California'
    first = parts[0]
    if len(parts) >= 2 and (GRAPE_NAME_RX.match(first) or APPELLATION_RX.match(first)
                            or re.search(r"(?i)\b(?:d'alba|d’alba|d'asti|d’asti|riserva|classico|blanc|rosso|bianco)$", first)):
        return ", ".join([first] + parts[2:]), parts[1]
    base = None
    first_label = _n(parts[1]) if len(parts) > 1 else ""
    for h in (ctx.get("sub"), ctx.get("chead")):
        if h and (APPELLATION_RX.match(h) or GRAPE_NAME_RX.fullmatch(h.strip()) or
                  re.search(r"(?i)montrachet|montalcino|chianti|super tuscan|bolgheri|marsannay|fixin|aligot|"
                            r"pernand|rully|mercurey|saint-romain|saint-aubin|meursault|nuits|rioja", h)):
            base = _cap(h)
            break
    if base and first_label.startswith(_n(base).split()[0]):
        base = None
    label = parts[1:]
    wine = " ".join(x for x in [base, ", ".join(label)] if x)
    return wine or first, first


REGION_IMPORTERS["b28_lerock_pdf"] = _pdf(sp_apw, line_map=_dots)
REGION_IMPORTERS["b28_molyvos_pdf"] = _pdf(sp_greek, start=r"^Traditional Wine of Greece: Retsina$",
                                           line_map=lambda s: re.sub(r"\s+Page\s*\d+$", "", s))
REGION_IMPORTERS["b28_oceana_pdf"] = _pdf(sp_pipe, start=r"^CHAMPAGNE$", bin_rx=r"^\d{3,5}\s+")


def _is_type(p: str) -> bool:
    return bool(GRAPE_NAME_RX.match(p) or APPELLATION_RX.match(p) or SPARK_LEAD.match(p + " ") or _colour(p)
                or re.search(r"(?i)^(?:vouvray|rioja|ribera|toro|bordeaux|super tuscan|valpolicella|ribolla|"
                             r"white|red|meritage|red blend|white blend)\b", p))


def sp_type_or_pw(body: str, ctx: dict) -> tuple[str, str | None]:
    """'TYPE, Producer, Label' when the first part is a grape / appellation, else 'Producer, Label' (Legasea)."""
    parts = _parts(body)
    if len(parts) > 1 and _is_type(parts[0]):
        return sp_apw(body, ctx)
    return sp_pw(body, ctx)


REGION_IMPORTERS["b28_legasea_pdf"] = _pdf(sp_type_or_pw, start=r"^BY THE BOTTLE$", stop=r"^DessertWines",
                                           line_map=lambda s: re.sub(r"(?<=[a-zé])(?=[A-Z])", " ", s)
                                           if re.fullmatch(r"[A-Za-zÀ-ÿ&]+", s) else s)


HDR_BASE_RX = re.compile(r"(?i)montrachet|montalcino|chianti|super tuscan|bolgheri|marsannay|fixin|aligot|pernand|rully|"
                         r"mercurey|saint-romain|saint-aubin|meursault|nuits|rioja|barolo|barbaresco|amarone|"
                         r"chablis|sancerre|pouilly|chinon|vouvray|savenni|champagne|cava|prosecco|franciacorta|"
                         r"etna|taurasi|soave|valpolicella|langhe|roero|gattinara|ch[aâ]teauneuf|gigondas|c[oô]te|"
                         r"hermitage|cornas|condrieu|bandol|beaujolais|morgon|fleurie|pomerol|pauillac|margaux|"
                         r"[eé]milion|julien|est[eè]phe|pessac|sauternes|graves|m[eé]doc|priorat|ribera|toro|"
                         r"bierzo|r[ií]as baixas|vinho verde|douro|alentejo|tokaj|mosel|wachau")


def _hdr_base(ctx: dict, label: str = "") -> str | None:
    for k, h in enumerate((ctx.get("sub"), ctx.get("chead"))):
        if not h:
            continue
        if k == 1 and ctx.get("sub") and not GRAPE_NAME_RX.fullmatch(re.sub(r"(?i)\s*\bwines?\b", "", h).strip()):
            continue
        if re.search(r"(?i)super tuscan", h):
            continue
        h2 = re.sub(r"(?i)\b(?:wines?|continued)\b", "", h).strip()
        if re.search(r"[,&/:]", h2) or len(h2.split()) > 4:
            continue
        if GRAPE_NAME_RX.fullmatch(h2) or HDR_BASE_RX.search(h2) and len(h2) < 40 and not re.search(
                r"(?i)^(?:united states|france|italy|spain|california|oregon|burgundy|bordeaux|loire|rh[oô]ne)", h2):
            b = _cap(h2)
            if label and _n(label).startswith(_n(b).split()[0]):
                return None
            return b
    return None


def sp_hdr_pw(body: str, ctx: dict) -> tuple[str, str | None]:
    """'Producer, Label' under appellation / grape headers -> 'Appellation Label', producer."""
    parts, geo = _drop_geo(_parts(body))
    g = [p for p in parts[1:] if GRAPE_NAME_RX.fullmatch(p)]
    if g and len(parts) - len(g) >= 1:
        ctx["grapes_line"] = ", ".join(g)
        parts = [parts[0]] + [p for p in parts[1:] if p not in g]
    if len(parts) >= 2 and (APPELLATION_RX.match(parts[0]) or HDR_BASE_RX.match(parts[0])) \
            and not PRODUCER_RX.match(parts[0]):
        return ", ".join(parts[:-1]), parts[-1]
    prod, label = parts[0], ", ".join(parts[1:])
    m = None if label else QUOTED.search(prod)
    if m:
        prod, label = prod[:m.start()].strip(), m.group(1)
    base = _hdr_base(ctx, label)
    wine = " ".join(x for x in (base, label) if x) or (geo[0] if geo else prod)
    return wine, prod


REGION_IMPORTERS["b28_peak_pdf"] = _pdf(sp_hdr_pw, start=r"^AFTER DINNER BY THE GLASS$", stop=r"^DESSERT WINE$",
                                        bin_rx=r"^\d{1,6}\s+")


AVA_TAIL = re.compile(
    r"(?i)\s(?:napa valley|sonoma(?: county| coast| mountain)?|russian river valley|santa cruz mountains|"
    r"stag[’']s leap district|alexander valley|knights valley|paso robles|willamette valley|columbia valley|"
    r"walla walla(?: valley)?|oakville|rutherford|st\.? helena|howell mountain|spring mountain|mount veeder|"
    r"carneros|anderson valley|santa rita hills|sta\.? rita hills|santa barbara(?: county)?|dundee hills|"
    r"eola[- ]amity hills|red mountain|dry creek(?: valley)?|chalk hill|calistoga|coombsville|diamond mountain|"
    r"atlas peak|central coast|california|oregon|washington|finger lakes|long island|north fork)$")


def sp_quality(body: str, ctx: dict) -> tuple[str, str | None]:
    """Quality Bistro / Quality Italian: 'Producer “Label” Appellation'; a line opening with a label or an
    appellation belongs to the producer above (printed on its own line or on the previous wine)."""
    st = ctx["state"]
    line = st.get("line")
    if line:
        q = QUOTED.search(line)
        st["prod"] = line[:q.start()].strip(" ,") if q and q.start() > 0 else line.strip(" ,")
        if q and q.start() > 0:
            body = line[q.start():] + " " + body
    q = QUOTED.search(body)
    base = _hdr_base(ctx)
    if re.match(r"^[\"“”]", body) or APPELLATION_RX.match(body) and st.get("prod") and not q:
        prod = st.get("prod")
        wine = body
    elif "," in body.split("“")[0]:
        prod, wine = body.split(",", 1)
    elif q:
        prod, wine = body[:q.start()], body[q.start():]
    else:
        m = AVA_TAIL.search(body)
        if m and m.start() > 2:
            prod, wine = body[:m.start()], m.group(0)
        else:
            prod, wine = body, base or ctx.get("sub") or ""
        g = (_grapes_of(ctx.get("chead")) or "").split(",")[0]
        if g and not base:
            wine = f"{g} {wine}".strip()
    prod = _tidy(prod)
    st["prod"] = prod
    wine = _tidy(wine.replace("“", "").replace("”", "").replace('"', ""))
    if base and wine and not HDR_BASE_RX.search(wine) and not APPELLATION_RX.search(wine) \
            and not GRAPE_NAME_RX.search(wine) and ctx.get("colour") != "Sparkling":
        wine = f"{base} {wine}"
    return wine or base or (prod or ""), prod


def _quality(**kw):
    return _pdf(sp_quality, join=False, header_filter=lambda h: h.upper() == h and not re.search(r"\d", h),
                line_map=lambda s: clean_space(("MAIN " if re.search(r"\.{8,}", s) else "") + re.sub(r"\.{3,}", " ", s)), **kw)


REGION_IMPORTERS["b28_qualitybistro_pdf"] = _quality(start=r"^MAIN CHAMPAGNE$")
REGION_IMPORTERS["b28_qualityitalian_pdf"] = _quality(stop=r"^MAGNUM \(1\.5L\)")


WINE_WORD = re.compile(rf"(?i)\s{GRAPE_NAME_RX.pattern}|\s(?:brut|prosecco|cr[eé]mant|cava|sekt|blanc de|"
                       r"ros[eé]\b|rosso|bianco|red blend|white blend|bordeaux blend|estate red|champagne|"
                       r"chianti|barolo|barbaresco|brunello|rioja|amarone|moscato|malbec|meritage)")


def sp_prod_label(body: str, ctx: dict) -> tuple[str, str | None]:
    """'Producer ‘Label’ Grape, Region, Country' / 'Producer Grape, Region' (Queensyard, Ribbon...)."""
    parts, geo = _drop_geo(_parts(body))
    first, others = parts[0], [p for p in parts[1:] if not re.match(r"(?i)liter|lot \d", p)]
    q = re.search(r"[‘'\"“]", first)
    if q and q.start() > 0:
        prod, wine = first[:q.start()], first[q.start():]
    else:
        m = WINE_WORD.search(first)
        if m:
            prod, wine = first[:m.start()], first[m.start():]
        else:
            prod, wine = first, ""
    wine = ", ".join(x for x in [wine.strip()] + others if x)
    if not wine:
        wine = (_grapes_of(ctx.get("chead")) or "").split(",")[0] or (geo[0] if geo else prod)
    wine = re.sub(r"[‘’'\"“”]", "", wine).strip(" ,")
    return wine, prod.strip(" ,")


def _despace2(s: str) -> str:
    if re.fullmatch(r"(?:[A-ZÀ-Ý&] |- )+[A-ZÀ-Ý&]", s):
        return re.sub(r"(?<=\S) (?=\S)", "", s).replace("-", " - ")
    return s


REGION_IMPORTERS["b28_queensyard_pdf"] = _pdf(sp_prod_label, layout=True, bin_rx=r"^\d{3}\s*-\s*", line_map=_despace2,
                                              stop=r"Automatic Gratuity")

REGION_IMPORTERS["b28_sistina_pdf"] = _pdf(
    sp_prodhdr, prod_headers=True, start=r"^Champagne$",
    line_map=lambda s: "" if re.search(r"(?i)^bin wine vintage|S I S T I N A|^sistina / new york|^contents$", s) else s)
REGION_IMPORTERS["b28_elis_pdf"] = _pdf(
    sp_prodhdr, prod_headers=True, skip_names=r"(?i)\b(?:cidre|poire|cider)\b", bin_rx=None,
    line_map=lambda s: re.sub(r"\s*\b(?:[Cc]ellar(?: \d)?|Up|Bin ?\d+)(?=\s*(?:\d{4}|NV)\s+\$)", " ", s))


def sp_polo(body: str, ctx: dict) -> tuple[str, str | None]:
    """'Producer, Label, Style, Village' (champagne: the last part is the village) / 'Producer, Grape, Label, Region'."""
    parts = _parts(body)
    if ctx.get("colour") == "Sparkling" and len(parts) >= 3:
        body = ", ".join(parts[:-1])
    return sp_pw(body, ctx)


REGION_IMPORTERS["b28_polobar_pdf"] = _pdf(sp_polo, start=r"^NON-VINTAGE BLENDS$",
                                           line_map=lambda s: re.sub(r"\s\d{1,2}\.\d{2}(?=\s+[\d,]+$)", "", s))


def sp_tda(body: str, ctx: dict) -> tuple[str, str | None]:
    """'TYPE, Producer Label (Region) CC' (Trattoria dell'Arte): the upper-case words are the wine."""
    body = re.sub(r"\s*\([^)]*\)\s*(?:[A-Z]{2}\b)?\.?", " ", body).strip(" ,.")
    m = re.match(r"^((?:[A-ZÀ-Ý0-9'’&.\-]{2,}|DI|DE|DEL|D')(?:[\s,]+(?:[A-ZÀ-Ý'’&.\-]{2,}|DI|DE|DEL|D'|E))*)[\s,]+(.*)$", body)
    if not m:
        return sp_wp(body, ctx)
    return _cap(m.group(1).strip(" ,")), m.group(2).strip(" ,") or None


def _tda_line(s: str) -> str:
    if s.strip() == "GLS QT BTL":
        return "RED"
    s = re.sub(r"\s+GLS(?: QT)? BTL$", "", s)
    if s.strip() in ("BTL", "GLS BTL"):
        return ""
    s = _dots(s)
    s = re.sub(r"(?<=[A-Z]{2})(?=\d)", " ", s)
    s = re.sub(r"\s*\|\s*", " ", s)
    return clean_space(s)


REGION_IMPORTERS["b28_trattoria_pdf"] = _pdf(sp_tda, start=r"^RED$", stop=r"^SWEET WINES",
                                             skip_names=r"(?i)non-alcoholic|\b200 ?ml\b", line_map=_tda_line)


ARMANI_APP = re.compile(rf"^(?P<app>.+?),\s*(?P<y>{YEAR}|NV)\.?(?:\s*[-–]\s*(?P<style>.*))?$")


def b28_armani_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """Armani/Ristorante: four-line entries without prices ('Producer, Label' / 'Appellation, 2019 – style' /
    'Region, Country' / '(grapes)'). Dessert wines, half bottles and magnums skipped (Paolo)."""
    lines = [_clean(x) for x in _plines(raw)]
    lines = [x for x in lines if x and not re.fullmatch(r"\d{1,3}", x)]
    rows: list[WineRow] = []
    section, skip = "", False
    start = next((i for i, x in enumerate(lines) if x == "Sparkling"), 0)
    for i in range(start, len(lines)):
        s = lines[i]
        m = re.fullmatch(r"(?i)(sparkling|champagne|rest of the world and ros[eé]|gaja|"
                         r"(?:white|red) wines?\s*[-–]\s*[\w ]+|dessert wines?|ros[eé])(?:\s+cont\.?)?", s)
        if m:
            section, skip = s, bool(re.match(r"(?i)dessert", s))
            continue
        am = ARMANI_APP.match(s)
        if not am or i == 0 or skip:
            continue
        head = lines[i - 1]
        if ARMANI_APP.match(head) or re.search(r"(?i)italy|france|usa|united states", head) and "," in head and \
                len(head.split(",")) == 2 and len(head) < 30:
            continue
        if re.search(r"(?i)magnum|\b1\.5 ?l|375|half|jeroboam|\b3 ?l\b", s + " " + head):
            continue
        prod, _, label = head.partition(",")
        grapes = None
        for j in (i + 1, i + 2):
            if j < len(lines) and re.fullmatch(r"\(.+\)", lines[j]):
                grapes = lines[j].strip("()")
        app = am.group("app")
        style = (am.group("style") or "").strip(" .")
        wine = ", ".join(x for x in (app, label.strip(), style) if x)
        y = am.group("y")
        sec = section
        rows.append(WineRow(venue_id=vid, section=sec, wine=wine, producer=prod.strip() or None,
                            vintage=int(y) if y.isdigit() else None, format_ml=750, price_bottle=None,
                            grapes=grapes, raw=f"{head} | {s}"[:400], flags=["price_missing"]))
    return _dedupe(rows)


REGION_IMPORTERS["b28_armani_pdf"] = b28_armani_pdf


def b28_sparks_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """Sparks Steak House: 'BIN Wine Producer YEAR' without prices; reds first, then whites from 'CHARDONNAY',
    then sparkling. Producer left to producer_from_name; magnums skipped (Paolo)."""
    rows: list[WineRow] = []
    colour, head = "Red", ""
    for s in (_clean(x) for x in _plines(raw)):
        m = re.match(rf"^[A-Z]?\d{{3}}\s+(.+?)(?:\s+({YEAR}|NV))?$", s)
        if not m:
            if re.fullmatch(r"[A-Za-z ,&’']{4,48}", s) and not re.fullmatch(r"[A-Z]", s):
                if re.match(r"(?i)chardonnay$", s):
                    colour = "White"
                elif re.match(r"(?i)sparkling", s):
                    colour = "Sparkling"
                head = s
            continue
        name = m.group(1)
        if re.search(r"(?i)magnum|\b1\.5 ?l|jeroboam|\b375|half", name):
            continue
        name = re.sub(r"\bl(ER)\b", r"1\1", name)
        wine = _tidy(name)
        sec = head if _colour(head) and _colour(head) == colour else f"{colour} — {_cap(head)}" if head else colour
        y = m.group(2)
        rows.append(WineRow(venue_id=vid, section=sec, wine=wine, producer=None,
                            vintage=int(y) if y and y.isdigit() else None, format_ml=750, price_bottle=None,
                            grapes=_grapes_of(head), raw=s[:400], flags=["producer_missing", "price_missing"]))
    return _dedupe(rows)


REGION_IMPORTERS["b28_sparks_pdf"] = b28_sparks_pdf


WINE_VOCAB = set("""prosecco di valdobbiadene superiore brut rosé rose sauvignon blanc pinot grigio gris gavi vermentino
chardonnay soave classico etna bianco rosso fiano avellino roero arneis greco tufo cabernet noir nero montepulciano
d'abruzzo d’abruzzo amarone della valpolicella aglianico primitivo salento langhe nebbiolo dolcetto d'alba d’alba
barbera d'asti d’asti barbaresco barolo brunello montalcino chianti riserva bolgheri toscana igt doc docg lambrusco
franciacorta trento ripasso sangiovese merlot syrah lugana verdicchio falanghina d'avola d’avola frappato cerasuolo
vittoria taurasi vino nobile morellino scansano sagrantino montefalco lagrein teroldego ribolla gialla friulano
timorasso cannonau carignano sulcis rosato metodo extra dry gran selezione super tuscan supertuscan kerner
gewurztraminer gewürztraminer riesling müller thurgau grillo catarratto insolia zibibbo pecorino passerina trebbiano
valtellina sforzato ghemme gattinara freisa grignolino ruchè pelaverga nascetta erbaluce caluso cortese moscato asti
brachetto malvasia vernaccia orvieto grechetto cesanese colli orientali bourgogne rouge rioja reserva crianza
crozes-hermitage châteauneuf-du-pape chateauneuf-du-pape bordeaux supérieur superieur saint-émilion grand cru
priorat champagne blancs de noirs bandol orange assyrtiko sancerre anjou chablis côtes côte du rhône rhone patrimonio
viré-clessé muscadet grüner gruner veltliner albariño albarino malbec zinfandel blend chilled coteaux varois en
provence pa'ro tempranillo garnacha mencia cava crémant cremant pét-nat petnat sparkling white red wine premier 1er
cuvée vouvray pouilly-fumé pouilly-fuissé fuissé fumé mâcon macon beaujolais morgon fleurie meursault""".split())


def sp_vocab(body: str, ctx: dict) -> tuple[str, str | None]:
    """'Wine-type words, Producer “Label”, Region': the leading words found in WINE_VOCAB make the wine."""
    body = re.sub(r"\s*\([^)]*\)\s*(?:[A-Z]{2,3}\b)?", " ", body).strip(" ,.")
    words = body.split()
    k = 0
    while k < len(words) - 1 and words[k].lower().strip(",") in WINE_VOCAB:
        k += 1
        if words[k - 1].endswith(","):
            break
    if k == 0:
        return sp_pw(body, ctx)
    wine, rest = " ".join(words[:k]).strip(","), " ".join(words[k:])
    q = re.search(r"[‘'\"“]([^‘’'\"“”]+)[’'\"”]", rest)
    label = ""
    if q:
        label, rest = q.group(1).strip(" ,"), (rest[:q.start()] + " " + rest[q.end():])
    parts, geo = _drop_geo(_parts(rest))
    prod = parts[0] if parts else ""
    prod = re.sub(r"\s+(?:veneto|toscana|piemonte|friuli|sicilia|campania|alto adige|abruzzo|puglia|lombardia|"
                  r"umbria|marche|sardegna|lazio|trentino|emilia[- ]romagna|liguria|basilicata|calabria|"
                  r"champagne|toscana igt)$", "", prod, flags=re.I)
    m = re.search(r"\s(?=[A-Z][a-z])", prod) if prod[:1].islower() else None
    if m:
        prod = prod[:m.start()]                      # 'domaine vallot Rhone Valley' -> 'domaine vallot'
    if wine.lower() == wine:
        wine = wine.title().replace("'S", "'s").replace("’S", "’s")
    wine = " ".join(x for x in (wine, label) if x)
    prod = _strip_geo_tail(prod.strip(" ,"))
    if prod and prod.lower() == prod:
        prod = prod.title().replace("'S", "'s").replace("’S", "’s")
    return wine, (prod or None)


def _strip_geo_tail(p: str) -> str:
    """'Dunites San Luis Obispo County' -> 'Dunites' (a region glued to the producer)."""
    words = p.split()
    for k in range(min(4, len(words) - 1), 0, -1):
        tail = " ".join(words[-k:])
        if _n(tail) in REGIONS or _n(tail) in COUNTRIES or _n(tail) in GREEK_GEO or re.fullmatch(r"(?i)(?:SP|FR|IT|CA|OR|NZ|AT|GR|AR|NY|WA|US|"
                                                                  r"rh[oô]ne valley|loire valley|kremstal|r[ií]as|san luis obispo county|"
                                                                  r"friuli-venezia giulia|sicily|north coast)", tail):
            return " ".join(words[:-k])
        if AVA_TAIL.search(" " + tail) and AVA_TAIL.search(" " + tail).start() == 0:
            return " ".join(words[:-k])
    return p


REGION_IMPORTERS["b28_pecora_pdf"] = _pdf(sp_vocab, min_price=35,
                                          line_map=lambda s: re.sub(r"\s*15cl 25cl 75cl", "", _dots(s)))
REGION_IMPORTERS["b28_smith_pdf"] = _pdf(sp_vocab, join=False, skip_prose=False, min_price=35, section_fixed="Wines by the bottle",
                                         skip_names=r"(?i)half bottle|^hugo\b",
                                         line_map=lambda s: clean_space(re.sub(r"\s*\|\s*", " ", s)))


def _fiorello_line(s: str) -> str:
    m = re.match(r"^((?:[A-ZÀ-Ý&+] ?)+?)\s+\d+\s*OZ\b", s)
    if m:
        return m.group(1).replace(" ", "")
    return _tda_line(s)


REGION_IMPORTERS["b28_fiorello_pdf"] = _pdf(sp_tda, join="bin", min_price=35,
                                            skip_names=r"(?i)non-alcoholic|\b18[57] ?ml|\b200 ?ml", line_map=_fiorello_line)


def _hjoin(lines: list[str]) -> list[str]:
    """HTML menus print the name, the region and the price on separate lines: glue a price ('$', '120', '$ 120',
    '15 | 60') and a '(region)' line to the line above."""
    out: list[str] = []
    for s in lines:
        s = s.strip()
        if not s:
            continue
        if out and (re.fullmatch(r"\$|\$?\s?\d{1,2},?\d{0,3}(?:\.\d{2})?(?:\s*[/|]\s*\$?\s?\d[\d,]*(?:\.\d{2})?)*", s)
                    or re.fullmatch(r"\([^)]*\)", s) and not split_price(out[-1])[1]):
            out[-1] = (out[-1] + " " + s).replace("$ ", "$")
        else:
            out.append(s)
    return out


def _html(split=sp_wp, root: str | None = None, **kw):
    def fn(vid: str, raw: bytes) -> list[WineRow]:
        return _eng(vid, _hjoin(_hlines(raw, root)), split, **kw)
    return fn


def sp_wp_hdr(body: str, ctx: dict) -> tuple[str, str | None]:
    """'Wine, Producer' under appellation headers ('Albe, G.D. Vajra' under BAROLO -> 'Barolo Albe')."""
    body = re.sub(r"\s*\([^)]*\)\s*$", "", body)
    parts, geo = _drop_geo(_parts(body))
    base = _hdr_base(ctx)
    if len(parts) == 1:
        if base and not APPELLATION_RX.search(parts[0]) and not GRAPE_NAME_RX.search(parts[0]):
            return base, parts[0]
        return sp_wp(body, ctx)
    wine, prod = sp_wp(body, ctx)
    if base and not (APPELLATION_RX.search(wine) or HDR_BASE_RX.search(wine) or GRAPE_NAME_RX.search(wine)):
        wine = f"{base} {wine}"
    return wine, prod


def b28_becco_html(vid: str, raw: bytes) -> list[WineRow]:
    """Becco: the reserve list and the $45 list (fetched together by b28_becco_fetch; every wine of the
    second page costs $45, printed once at the top)."""
    rows = []
    for k, part in enumerate(raw.split(b"<!--b28-page-->")):
        lines = _hjoin(_hlines(part))
        if k == 1:
            lines = [x + " $45" if re.search(rf"\b(?:{YEAR}|NV)\b", x) and not split_price(x)[1] else x for x in lines]
        rows += _eng(vid, lines, sp_wp_hdr, start=r"^VINO FRIZZANTE|^RESERVE WINE LIST|^\\$45|WINE LIST",
                     stop=r"^(?:About|Hours|Contact|Location|Reservations)\\b")
    return _dedupe(rows)


def _multi_fetch(urls: list[str]) -> bytes:
    from .fetch import fetch
    parts = []
    for u in urls:
        fr = fetch(u, None)
        if fr.status != "new" or not fr.body:
            raise RuntimeError(f"fetch {u}: {fr.status} {fr.error or ''}")
        parts.append(fr.body)
    return b"<!--b28-page-->".join(parts)


def b28_becco_fetch(list_url: str) -> bytes:
    return _multi_fetch([list_url, "https://www.becco-nyc.com/menu/40-wine-list/"])


REGION_IMPORTERS["b28_becco_html"] = b28_becco_html
REGION_FETCHERS["b28_becco_fetch"] = b28_becco_fetch


def _bento_lines(raw: bytes, root: str | None = None, desc: bool = True) -> list[str]:
    """BentoBox menu pages: section headers and items ('name, description $bottle-price'), in page order."""
    soup = _soup(raw)
    base = soup.select_one(root) if root else soup
    if base is None:
        return []
    out: list[str] = []
    for el in base.find_all(True):
        cls = el.get("class") or []
        if "menu-section__header" in cls:
            for h in el.find_all(["h2", "h3", "h4", "p"]):
                t = clean_space(h.get_text(" "))
                if t and len(t) < 70:
                    out.append(t)
        elif "menu-item" in cls and el.name in ("li", "div", "section"):
            name_el = el.select_one(".menu-item__heading--name") or el.select_one(".menu-item__heading")
            name = clean_space(name_el.get_text(" ")) if name_el else ""
            d_el = el.select_one(".menu-item__details--description")
            d = clean_space(d_el.get_text(" ")) if d_el and desc else ""
            ptxt = clean_space(" ".join(p.get_text(" ") for p in el.select(".menu-item__details--price")))
            m = re.search(r"(?i)\b(?:bottle|btl|bt)\b[^$\d]*\$?\s?(\d[\d,]*(?:\.\d{2})?)", ptxt)
            prices = re.findall(r"\$\s?(\d[\d,]*(?:\.\d{2})?)", ptxt) or re.findall(r"(\d[\d,]*(?:\.\d{2})?)", ptxt)
            price = m.group(1) if m else (prices[-1] if prices else "")
            if re.search(r"(?i)\b(?:glass|gls)\b", ptxt) and not m:
                price = ""                                   # by the glass only
            if not name:
                continue
            line = name + (", " + d if d and len(d) < 90 else "")
            out.append(f"{line} ${price.replace(',', '')}" if price else line + " ::noprice")
    return out


IT_REGION_TAIL = re.compile(r"(?i)\s+(?:veneto|toscana|tuscany|piemonte|piedmont|friuli|sicilia|sicily|campania|alto adige|"
                            r"abruzzo|puglia|lombardia|umbria|marche|sardegna|lazio|trentino|emilia[- ]romagna|"
                            r"liguria|basilicata|calabria|california|france|italy|loire vall[ée]e|"
                            r"c[oô]tes de provence|napa(?: valley)?|sonoma|oregon|spain|argentina|chile)"
                            r"(?:\s+(?:france|italy|usa))?$")


def sp_type_comma(body: str, ctx: dict) -> tuple[str, str | None]:
    """'TYPE, PRODUCER LABEL REGION' (Bocca di Bacco)."""
    parts = _parts(body)
    if len(parts) == 1:
        return _cap(parts[0]), None
    prod = ", ".join(parts[1:])
    for _ in range(2):
        prod = IT_REGION_TAIL.sub("", prod)
    return _cap(parts[0]), _cap(prod.strip(" ,"))


def _bento(split=sp_wp, root: str | None = None, desc: bool = True, **kw):
    def fn(vid: str, raw: bytes) -> list[WineRow]:
        lines = [x for x in _bento_lines(raw, root, desc) if not x.endswith("::noprice")]
        return _eng(vid, lines, split, **kw)
    return fn


def _bocca_sec(sec: str, wine: str) -> str:
    if re.search(r"(?i)prosecco", wine):
        return "Spumante"
    if re.search(r"(?i)^ros[eé]", wine):
        return "Rosati"
    if re.search(r"(?i)reserve", sec):
        return "Reserve List"
    return "Bianchi" if re.search(r"(?i)bianchi", sec) else sec


REGION_IMPORTERS["b28_bocca_html"] = _bento(sp_type_comma, section_map=_bocca_sec)


def _bento_ld_lines(raw: bytes, menu_rx: str | None = None, desc: bool = True) -> list[str]:
    """BentoBox pages carry the menus as JSON-LD (Menu > MenuSection > MenuItem with offers 'Glass' / 'Bottle'):
    section names become headers and each item a line 'name, description $bottle-price'."""
    import json
    soup = _soup(raw)
    out: list[str] = []

    def price_of(offers) -> str | None:
        offers = offers if isinstance(offers, list) else [offers] if offers else []
        best = None
        for o in offers:
            d = (o.get("description") or "").lower()
            p = o.get("price")
            if not p:
                continue
            if re.search(r"bottle|btl|\bbt\b", d) and not re.search(r"half|1/2|375", d):
                return p
            if not d:
                best = best or p
        return best

    def walk(node, depth=0):
        if isinstance(node, list):
            for x in node:
                walk(x, depth)
            return
        if not isinstance(node, dict):
            return
        t = node.get("@type")
        if t == "Menu":
            if menu_rx and not re.search(menu_rx, node.get("name") or "", re.I):
                return
            out.append(clean_space(node.get("name") or ""))
            walk(node.get("hasMenuSection"), depth + 1)
        elif t == "MenuSection":
            out.append(clean_space(node.get("name") or ""))
            walk(node.get("hasMenuSection"), depth + 1)
            walk(node.get("hasMenuItem"), depth + 1)
        elif t == "MenuItem":
            name = clean_space(node.get("name") or "")
            d = clean_space(node.get("description") or "") if desc else ""
            d = "" if d in ("None", "null") else d
            p = price_of(node.get("offers"))
            line = name + (", " + d if d and len(d) < 120 else "")
            if p and name:
                out.append(f"{line} ${float(p):g}")
        else:
            for k in ("hasMenu", "@graph", "mainEntity"):
                if k in node:
                    walk(node[k], depth)

    for sc in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(sc.string or "")
        except ValueError:
            continue
        walk(data)
    return [x for x in out if x]


def _bentold(split=sp_wp, menu_rx: str | None = None, desc: bool = True, **kw):
    def fn(vid: str, raw: bytes) -> list[WineRow]:
        return _eng(vid, _bento_ld_lines(raw, menu_rx, desc), split, **kw)
    return fn
REGION_IMPORTERS["b28_bluefin_html"] = _bentold(sp_prod_label, min_price=40)
REGION_IMPORTERS["b28_tudorcity_html"] = _bentold(sp_wp_hdr, min_price=35)
REGION_IMPORTERS["b28_cafelux_html"] = _bentold(
    sp_type_or_pw, min_price=35, skip_names=r"(?i)1/2 bottle|non-alcoholic",
    line_map=lambda s: re.sub(r"\s*\|\s*Wines\b|\s*\((?:sustainable|organic|available chilled)\)|\s*\*\w+", "", s))
REGION_IMPORTERS["b28_ribbon_html"] = _bentold(sp_prod_label, menu_rx=r"^wine list$", min_price=35)


def sp_bond(body: str, ctx: dict) -> tuple[str, str | None]:
    """Bond 45: 'TYPE, Producer Label (Region) CC' or, under grape headers, 'PRODUCER, Label (Region) CC'."""
    body = re.sub(r"\s*\([^)]*\)\s*(?:[A-Z]{2}|France|Italy)?\s*$", "", body).strip(" ,.")
    body = re.sub(r"\s*\((?:ROSE|ROSÉ)\)", " Rosé", body)
    body = re.sub(r"^(CHAMPAGNE BRUT|RED BLEND)\s+(?=[A-Z][a-z])", r"\1, ", body)
    parts = [p.strip() for p in body.split(",", 1)]
    head = _cap(parts[0])
    rest = parts[1].strip() if len(parts) > 1 else ""
    if _is_type(head) or re.search(r"(?i)^(?:champagne|by ott|nobile|red blend|zinfandel|tempranillo)", head):
        if not rest:
            return head, None
        return head, rest
    base = _hdr_base(ctx) or ctx.get("chead") or ""
    base = re.sub(r"(?i)\s*\(.*\)|\s*\bother varietals\b", "", _cap(base)).strip()
    wine = " ".join(x for x in (base, rest) if x) or head
    return wine, head


REGION_IMPORTERS["b28_bond45_pdf"] = _pdf(
    sp_bond, start=r"^RED$", stop=r"^HALF BOTTLES", min_price=40,
    skip_names=r"(?i)non alcoholic|moscato|187ml|200ml|1\.5L|Damilano",
    line_map=lambda s: "" if "(1.5L)" in s else re.sub(r"\s+GLS(?: QT)? BTL$|^GLS BTL$", "", re.sub(r"(?<=\d{4})(?=[A-Z])", " ", re.sub(
        r"(?:\s*\.)+\s*(?=\d)", " ", re.sub(r"^\d{3}\s+", "", s)))))
def sp_prod_first(body: str, ctx: dict) -> tuple[str, str | None]:
    """'PRODUCER, Label Wine' -> wine 'Label Wine', producer."""
    parts = [p.strip() for p in body.split(",", 1)]
    if len(parts) == 1 or not parts[1]:
        return _cap(parts[0]), None
    wine = re.sub(r"(?i)^(?:friuli-venezia giulia|trentino-alto adige|piedmont|tuscany|puglia|veneto|sicily|"
                  r"napa valley|sonoma|california)\s+(?=\S)", "", parts[1]).strip()
    return wine, _cap(parts[0])


REGION_IMPORTERS["b28_cellini_html"] = _bentold(sp_prod_first, min_price=40, line_map=lambda s: re.sub(r"^\d+\)\s*", "", s))
REGION_IMPORTERS["b28_amelie_html"] = _bentold(
    sp_wp, menu_rx=r"^les vins$", min_price=40,
    line_map=lambda s: re.sub(r"\s*·\s*", ", ", re.sub(r"\.\s*(?:organic|biodynamic|sustainable|natural)\b", "", s)))
REGION_IMPORTERS["b28_boucherie_html"] = _bentold(sp_wp, menu_rx=r"^wine list$", min_price=40)


def _boucherie_lines(raw: bytes) -> list[str]:
    """La Grande Boucherie: JSON-LD 'Wine List' menu; headers are <FONT> items, items read
    '202 PRODUCER-or-APPELLATION $110' with the label, region and vintage in the description."""
    import json
    out: list[str] = []
    after_rose = False
    for sc in _soup(raw).find_all("script", type="application/ld+json"):
        try:
            d = json.loads(sc.string or "")
        except ValueError:
            continue
        if not isinstance(d, dict) or d.get("@type") != "Menu" or not re.match(r"(?i)wine list$", d.get("name") or ""):
            continue
        for sec in d.get("hasMenuSection") or []:
            sname = clean_space(sec.get("name") or "")
            if re.search(r"(?i)dessert|half|large|magnum|sake|by the glass", sname):
                continue
            vertical = re.search(r"(?i)vertical", sname)
            vprod = None
            if re.search(r"(?i)ros[eé]", sname):
                after_rose = True
            elif after_rose:
                out.append("Red Wine")
            elif sname == "France":
                out.append("White Wine")
            out.append(sname)
            items = sec.get("hasMenuItem") or []
            for it in items if isinstance(items, list) else [items]:
                if not isinstance(it, dict):
                    continue
                name = it.get("name") or ""
                desc = clean_space(it.get("description") or "")
                desc = "" if desc in ("None", "null") else desc
                if "<" in name:
                    h = clean_space(re.sub(r"<[^>]+>", "", name))
                    if vertical:
                        vprod = re.sub(r"(?i)^champagne\s+", "", h)
                    else:
                        out.append(h)
                    continue
                m = re.match(r"\s*\d{2,4}\s+(.*?)\s*\$\s?(\d[\d,]*)\s*$", name)
                if not m or re.search(r"(?i)\b(?:\d(?:\.\d)?\s?L|magnum|375\s?ml|half)\b", desc):
                    continue
                if vertical and vprod:
                    desc = f"{m.group(1)}, {desc}"
                    m = re.match(r"(.*)\$(.*)", f"{vprod} ${m.group(2)}")
                desc = re.sub(r"[‘’']\s?(\d{2})\s*$", lambda y: (" 19" if int(y.group(1)) > 30 else " 20") + y.group(1), desc)
                out.append(f"{clean_space(m.group(1))} || {desc} ${m.group(2).replace(',', '')}")
    return out


BOUCH_GEO = re.compile(r"(?i)^(?:loire valley|c[oô]tes de provence|bandol|toscana|tuscany|reims|a[ÿy]|"
                       r"montagne de reims|piemonte|napa valley|sonoma|.*macedonia|mt\. olympus|rapsani|pieria|"
                       r"thessaloniki|willamette valley|mendoza|barossa|mclaren vale|rioja|ribera del duero)$")


def sp_boucherie(body: str, ctx: dict) -> tuple[str, str | None]:
    head, _, desc = body.partition(" || ")
    head = _cap(head.strip())
    parts = [p.strip() for p in _parts(desc) if p.strip()]
    parts = [p for p in parts if not BOUCH_GEO.match(p) and not re.fullmatch(r"(?i)750ml|nv|[A-Z]{2}", p)]
    parts, _geo = _drop_geo(parts) if parts else (parts, None)
    pp = [p for p in parts if PRODUCER_RX.search(p)]
    if pp and not PRODUCER_RX.search(head) and not re.search(r"(?i)valley$|^c[oô]tes de provence$", head):
        prod = pp[-1]
        return " ".join([head] + [p for p in parts if p != prod]), prod
    if _is_type(head) or HDR_BASE_RX.search(head) or re.search(r"(?i)/|tignanello|valley|provence", head):
        prod = parts.pop() if parts else None
        wine = " ".join([head] + parts) if not re.search(r"(?i)valley$|^c[oô]tes de provence$", head) or not parts \
            else " ".join(parts)
        return wine, prod
    base = _hdr_base(ctx)
    wine = ", ".join(parts)
    if base and not (APPELLATION_RX.search(wine) or HDR_BASE_RX.search(wine)):
        wine = f"{base} {wine}".strip()
    return wine or base or head, head


def b28_boucherie_html(vid: str, raw: bytes) -> list[WineRow]:
    return _eng(vid, _boucherie_lines(raw), sp_boucherie, min_price=40)


REGION_IMPORTERS["b28_boucherie_html"] = b28_boucherie_html


def b28_carmines_html(vid: str, raw: bytes) -> list[WineRow]:
    """Carmine's: bottle lists ('BUBBLY / WHITE WINE / RED WINE BOTTLES'); each wine is
    'Type, Producer' | style | 'Region Vintage' | price on separate lines."""
    lines = _hlines(raw)
    out: list[str] = []
    cur: list[str] = []
    on = False
    for s in lines:
        if re.match(r"(?i)^bubbly bottles$", s):
            on = True
        if not on:
            continue
        if re.match(r"(?i)^join our list", s):
            break
        if re.fullmatch(r"(?i)(?:bubbly|white wine|red wine) bottles", s):
            out.append(s.title().replace("Bubbly", "Sparkling"))
            cur = []
            continue
        if re.fullmatch(r"(?i)favorite|vintages subject to change|photo", s):
            continue
        if re.fullmatch(r"\d{2,4}(?:\.\d{2})?", s):
            if cur:
                name = cur[0]
                tail = cur[2:] if len(cur) > 2 else cur[1:]
                out.append(", ".join([name] + tail) + f" ${s}")
            cur = []
            continue
        cur.append(s)
    return _eng(vid, out, sp_apw, min_price=40, skip_names=r"(?i)1\.5|moscato|sweet")


REGION_IMPORTERS["b28_carmines_html"] = b28_carmines_html


def _yy(s: str) -> str:
    """', 22 — $60' -> ' 2022 $60' (two-digit vintages)."""
    s = re.sub(r",\s*(\d{2})\s*[—–-]\s*\$", lambda m: f" {'19' if int(m.group(1)) > 30 else '20'}{m.group(1)} $", s)
    return re.sub(r",?\s*[—–]\s*\$", " $", s)


REGION_IMPORTERS["b28_cluba_html"] = _html(sp_hdr_pw, start=r"^WINE LIST$", stop=r"^BY THE GLASS$", min_price=40, line_map=_yy,
                                           skip_names=r"(?i)\b(?:1\.5|magnum|half|375)\b")


def b28_eastpole_html(vid: str, raw: bytes) -> list[WineRow]:
    """The East Pole: 'Wine type' | '$glass / $bottle' or '$bottle' | 'Producer, Place, Country'."""
    lines = _hlines(raw)
    try:
        i = lines.index("Wine List")
    except ValueError:
        return []
    out: list[str] = []
    k = i + 1
    while k < len(lines):
        s = lines[k]
        if k + 2 < len(lines) and re.fullmatch(r"\$\d+(?:\s*/\s*\$\d+)?", lines[k + 1]):
            price = re.findall(r"\d+", lines[k + 1])[-1]
            prod = re.split(r",", lines[k + 2])[0].strip()
            out.append(f"{s} | {prod} ${price}")
            k += 3
            continue
        if re.match(r"(?i)laurent|\d{3} ", s):
            break
        if s == "Fruit Forward":
            out.append("Red Wine")
        out.append(s)
        k += 1

    def split(body, ctx):
        w, _, p = body.partition(" | ")
        if re.match(r"(?i)^(?:willamette|napa|sonoma)", p):       # 'Ken Wright | Willamette Valley, OR'
            return "Pinot Noir", w
        return w, p
    return _eng(vid, out, split, min_price=40, skip_names=r"(?i)^N/A")


REGION_IMPORTERS["b28_eastpole_html"] = b28_eastpole_html


def _keuka_map_factory():
    st = {"white": False}

    def fn(s: str) -> str:
        if re.fullmatch(r"\(.*\)?", s) or s == "\u200b" or re.fullmatch(r"Ca[’'] Furlan Prosecco", s):
            return ""
        if s == "White":
            st["white"] = True
        if re.match(r"Rosé \d+/\d+$", s):
            s = "Ca’ Furlan Prosecco " + s
        if st["white"] and s in ("Classic", "Unusual grapes & blends"):
            s = "White Wines — " + s
        return re.sub(r"\s+\d{1,2}/(\d{2,3})$", r" $\1", s)
    return fn


def b28_keuka_html(vid: str, raw: bytes) -> list[WineRow]:
    """Keuka: 'Producer Wine Vintage glass/bottle' lines, place on the next line in brackets."""
    return _eng(vid, _hjoin(_hlines(raw)), lambda body, ctx: (body, None), start=r"^Drinks$", stop=r"^Flights$",
                min_price=40, line_map=_keuka_map_factory(),
                skip_names=r"(?i)non-alcoholic|sangria|pitcher|late harvest|kir royale|lychee")


REGION_IMPORTERS["b28_keuka_html"] = b28_keuka_html


def _marea_lines(raw: bytes) -> list[str]:
    """Binwise list: 'TYPE,' / 'LABEL' / 'PRODUCER (place) VINTAGE' / price on separate lines -> one line each."""
    out: list[str] = []
    buf: list[str] = []
    for s in _hlines(raw):
        if re.fullmatch(r"(?i)\d(?:\.\d)?\s?L|demi|\d{3,4}\s?ml|magnum", s):
            buf = []                                 # large format / half bottle: drop the wine
            continue
        if re.fullmatch(r"\d{2,5}", s):
            if buf:
                out.append(", ".join(x.rstrip(",") for x in buf) + f" ${s}")
            buf = []
            continue
        if buf and (buf[-1].endswith(",") or not re.search(r"(?:\b(?:19|20)\d{2}|\bNV)$", buf[-1])):
            buf.append(s)
            continue
        if s.endswith(",") or re.search(r"(?:\b(?:19|20)\d{2}|\bNV)$", s):
            buf = [s]
            continue
        buf = []
        out.append(s)
    return out


def b28_marea_html(vid: str, raw: bytes) -> list[WineRow]:
    return _eng(vid, _marea_lines(raw), sp_wp, start=r"^SPARKLING WINE$", stop=r"^(?:HALF BOTTLES|FORTIFIED AND SWEET WINE)$",
                min_price=40, line_map=lambda s: re.sub(r"\s*\((?:D\.|Base)\s*[^)]*\)", "", s))


REGION_IMPORTERS["b28_marea_html"] = b28_marea_html


def b28_monkeybar_html(vid: str, raw: bytes) -> list[WineRow]:
    """Monkey Bar: 'Producer, Label, Place, Country, Vintage,' / 'three, tasting, words' / bottle price."""
    out: list[str] = []
    buf = None
    skip = False
    for s in _hlines(raw):
        if re.fullmatch(r"(?i)(?:white|red) half bottles|tiny bubbles|magnums|large format", s):
            skip = True
        elif re.fullmatch(r"(?i)white burgundy|american pinot noir|champagne & sparkling", s):
            skip = False
        if skip:
            continue
        if s.endswith(","):
            buf = s.rstrip(",")
            continue
        if buf and re.fullmatch(r"\d{2,5}", s):
            out.append(f"{buf} ${s}")
            buf = None
            continue
        if buf and re.fullmatch(r"[a-zà-ÿ ,'’-]+", s):
            continue
        buf = None
        out.append(s)
    rows = _eng(vid, out, sp_pw, start=r"^Champagne & Sparkling$", stop=r"^(?:Magnums|Spirits)$", min_price=40)
    for r in rows:
        if r.producer and re.fullmatch(r"(?i)(?:left|right) bank bordeaux", r.wine):
            r.wine = r.producer
    return rows


REGION_IMPORTERS["b28_monkeybar_html"] = b28_monkeybar_html


def b28_caravaggio_html(vid: str, raw: bytes) -> list[WineRow]:
    """Caravaggio: sections 'Name / N / wines'; a producer line (and an optional CAPS sub-region) heads
    rows of Bin / Wine / Vintage / Price. Summary sections, half bottles, large formats and dessert are left out."""
    L = _hlines(raw)
    out: list[str] = []
    prod = None
    skip = True
    k = 0
    while k < len(L):
        s = L[k]
        if k + 2 < len(L) and L[k + 2] == "wines" and re.fullmatch(r"\d+", L[k + 1]):
            skip = bool(re.search(r"(?i)cellar selections|under \$|half bottles|large format|dessert|fortified", s))
            out.append(("Red — " if re.search(r"(?i)super tuscan", s) else "") + s.replace(" · ", " — ").replace("$", ""))
            prod = None
            k += 3
            continue
        if (k + 3 < len(L) and re.fullmatch(r"[A-Z]?\d{1,5}[A-Z]?", s) and re.fullmatch(r"(?:19|20)\d{2}|NV", L[k + 2])
                and re.fullmatch(r"\d{1,2},\d{3}|\d{2,5}", L[k + 3])):
            if not skip and prod:
                out.append(f"{L[k + 1]} || {prod} {L[k + 2]} ${L[k + 3].replace(',', '')}")
            k += 4
            continue
        if s.upper() == s or s in ("Open", "Close", ",", "Bin", "Wine", "Vintage", "Price"):
            k += 1
            continue
        prod = s
        k += 1

    def split(body, ctx):
        w, _, p = body.partition(" || ")
        return w, p
    rows = _eng(vid, out, split, min_price=40, join=False, skip_names=r"(?i)\bsake\b|junmai|375\s?ml|1\.5\s?L|magnum")
    for r in rows:
        if r.producer and re.search(r"(?i)growth|^bordeaux\b|cru class|^(?:st|saint)[- ]", r.producer):
            r.producer = r.wine.split(",")[0].strip()
    return rows


REGION_IMPORTERS["b28_caravaggio_html"] = b28_caravaggio_html
