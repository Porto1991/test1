"""Importers for Rome venues' own wine lists (Rome census).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``ROMA_IMPORTERS``. Sources that need more than one HTTP
request have a fetcher in ``ROMA_FETCHERS``: ``fn(list_url) -> bytes``
(same UA as fetch.py, robots.txt checked for every URL, >= 1.5 s between
requests, or the site's Crawl-delay when it asks for more).

Wine only: spirits, beer, cocktails, soft drinks and food are skipped.

Several Rome lists write the producer and the wine on one line with no
separator ("Angelo Gaja Sorì Tildìn Barbaresco DOP 2021 14%"). Those go
through ``ProducerSplitter``: producers that open several lines of the same
list are learnt from the list itself; for the others the producer is the
words before the first wine word (appellation, grape, style), with rules for
first names and estate words ("Domaine", "Tenuta"...). Rows split that way
carry the flag ``producer_guess``.
"""
from __future__ import annotations

import base64
import json
import re
import time
from collections import Counter
from urllib.parse import urljoin, urlparse

import requests

from .fetch import UA, allowed_by_robots, _robots
from .model import WineRow
from .shops import (PAUSE, _get, _is_not_wine, _is_region, _pdf_pages, _pdf_text, _row, _section_from_words,
                    _soup)
from .textutil import clean_space, parse_price, strip_accents

ZW_RX = re.compile(r"[​‌‍⁠﻿­]")


def _z(s: str) -> str:
    """Remove zero-width characters and normalise spaces."""
    return clean_space(ZW_RX.sub("", (s or "").replace("\xa0", " ")))


def _fmt_fix(s: str) -> str:
    """'(0,375 cl)' / '0,75 lt' written as litres with a wrong unit -> '375 ml'."""
    return re.sub(r"(?<![\d.,])0[.,](\d{1,3})\s*(?:cl|lt?|litri)\b",
                  lambda m: f"{int(m.group(1).ljust(3, '0'))} ml", s or "", flags=re.I)


def _lines(html: bytes | str) -> list[str]:
    s = _soup(html)
    for x in s(["script", "style", "svg", "noscript"]):
        x.decompose()
    return [t for t in (_z(x) for x in s.get_text("\n").split("\n")) if t]


# ==========================================================================
# Producer splitter for "Producer Wine ..." lines without a separator
# ==========================================================================
_WINE_WORDS = """
doc docg igt igp aoc aop dop vdf vdt vqprd dopc do
brut extra nature pas dose dosage dosaggio zero sec demi rose rosato rosso rossa bianco bianca blanc blancs noir noirs
cuvee grand gran premier premiere 1er millesime millesimato millesimata riserva reserve reserva superiore classico
metodo spumante frizzante vino vin vini sur lie rifermentato ancestrale col fondo
cremant prosecco franciacorta trento trentodoc alta langa cava valdobbiadene conegliano asolo
pinot chardonnay sauvignon riesling nebbiolo barbera sangiovese merlot cabernet syrah shiraz grenache garnacha gamay
chenin garganega glera trebbiano verdicchio vermentino malvasia falanghina fiano greco aglianico primitivo
montepulciano cesanese lagrein schiava vernatsch teroldego gewurztraminer traminer muller kerner sylvaner silvaner
ribolla friulano vitovska refosco schioppettino dolcetto grignolino arneis cortese timorasso lambrusco pignoletto
albana sagrantino grechetto pecorino passerina cannonau carignano nerello frappato nero grillo catarratto carricante
zibibbo moscato moscatel muscat petite petit arvine fumin cornalin zweigelt blaufrankisch tempranillo albarino
negroamaro nerello perricone piedirosso coda volpe verduzzo picolit marzemino rossese pigato ciliegiolo
sciacchetra passito recioto amarone ripasso valpolicella soave lugana custoza bardolino
barolo barbaresco roero langhe gavi chianti brunello bolgheri montalcino morellino vino nobile
etna collio isonzo carso friuli valtellina sforzato sfursat inferno grumello sassella
bourgogne chablis sancerre pouilly beaujolais marsannay meursault puligny chassagne pommard volnay gevrey
chambolle vosne nuits morey saint st champagne alsace riesling vouvray saumur muscadet cotes cote chateauneuf
condrieu hermitage crozes cornas jura arbois bordeaux pauillac margaux pomerol medoc sauternes
taurasi irpinia vulture cirò ciro salice salento castel castelli frascati bellone cannellino
""".split()
WINE_WORDS = set(_WINE_WORDS)

HOUSE_WORDS = {
    "domaine", "dom.", "dom", "chateau", "champagne", "maison", "cantina", "cantine", "tenuta", "tenute", "fattoria",
    "podere", "poderi", "cascina", "castello", "agricola", "az.", "azienda", "weingut", "bodega", "bodegas",
    "masseria", "villa", "vigneti", "vignai", "famiglia", "clos", "mas", "cave", "abbazia", "feudo", "feudi",
    "baglio", "borgo", "casa", "ca'", "ca’", "cà", "terre", "marchesi", "conte", "conti", "principe", "fratelli",
    "f.lli", "fll", "weinbau", "weinhof", "quinta", "herdade", "monastero", "colle", "colli", "corte",
    "poggio", "santa", "san", "sant'", "sant’", "monte",
}
PARTICLES = {"di", "de", "del", "della", "dei", "degli", "delle", "des", "du", "d'", "d’", "da", "dal", "e", "&",
             "et", "von", "van", "der", "la", "le", "les", "lo", "il", "i", "l'", "l’", "y", "do", "dos"}
FIRST_NAMES = set("""
alessandro alessandra alberto alois andrea angelo angela anna antonio antoine alain alexandre aurelien aurelie
bruno carlo carolina cedric charles christophe claude damiano daniele davide didier dominique edi elena elisabetta
emidio emilien emmanuel enrico eric erik ettore fabio federico filippo francesco franco francois franck franz frank
gaspare gael georges giacomo giampiero gianni giorgio giovanni giulio giuseppe guido guy henri herve jacques jean
jerome josko julian laura laurent leon lorenzo luca luigi luisa manuel marco maria marie mario marthe massimo
matteo maurice pia michele michel mitja moritz nathalie nicolas nino olivier paolo pascal patrick peter philippe pierre
piero pietro raffaele riccardo roberto robert roger sandro saskia sergio simone stefano stephan stephane sylvain
sylvie thierry thomas tony valentina valter vincenzo vincent walter
""".split())


def _k(tok: str) -> str:
    return strip_accents(tok.lower()).strip("“”\"«»,.;:()")


def _is_wine_word(tok: str) -> bool:
    t = _k(tok)
    return (t in WINE_WORDS or bool(re.fullmatch(r"(?:19|20)\d{2}|\d+(?:[.,]\d+)?%?|\d+cl|\d+ml", t))
            or tok[:1] in "“\"«'‘(")


class ProducerSplitter:
    """Split 'Producer Wine…' lines. Built once per list from all its lines."""

    def __init__(self, texts: list[str]):
        self.counts: Counter = Counter()
        for t in texts:
            toks = t.split()
            for n in range(1, min(6, len(toks)) + 1):
                self.counts[self._key(toks[:n])] += 1
        self.known: set[str] = set()          # producers learnt from repeated prefixes
        for t in texts:
            p = self._repeated_prefix(t.split())
            if p:
                self.known.add(_k(" ".join(p)))

    @staticmethod
    def _key(toks: list[str]) -> str:
        return " ".join(_k(t) for t in toks)

    def _repeated_prefix(self, toks: list[str]) -> list[str] | None:
        if not toks or _is_wine_word(toks[0]) and _k(toks[0]) not in HOUSE_WORDS:
            return None
        c1 = self.counts[self._key(toks[:1])]
        n = 1
        if _k(toks[0]) in FIRST_NAMES | HOUSE_WORDS | PARTICLES:
            if len(toks) < 2:
                return None
            n = 2
            while n < len(toks) and _k(toks[n - 1]) in PARTICLES:
                n += 1
            c1 = self.counts[self._key(toks[:n])]
        if c1 < 2:
            return None
        while n < min(len(toks), 5) and self.counts[self._key(toks[:n + 1])] == c1 \
                and not _is_wine_word(toks[n]):
            n += 1
        if _k(toks[n - 1]) in PARTICLES:
            return None
        return toks[:n]

    def split(self, text: str) -> tuple[str, str | None, bool]:
        """-> (wine, producer, guessed)."""
        toks = text.split()
        if len(toks) < 2:
            return text, None, False
        p = self._repeated_prefix(toks)
        if p and len(p) < len(toks):
            return " ".join(toks[len(p):]), " ".join(p), False
        # known producer at the end ('Pinot Grigio Doc Cormons')
        for n in (3, 2, 1):
            if len(toks) > n and _k(" ".join(toks[-n:])) in self.known:
                return " ".join(toks[:-n]), " ".join(toks[-n:]), False
        if _is_wine_word(toks[0]) and _k(toks[0]) not in HOUSE_WORDS:
            return text, None, False
        first_marker = next((i for i, t in enumerate(toks) if i > 0 and _is_wine_word(t)), len(toks))
        k0 = _k(toks[0])
        if k0 in HOUSE_WORDS or k0 in FIRST_NAMES:
            # 'Tenuta di Valgiano', 'Domaine des Gandines', 'Angelo Gaja'
            n = 2
            while n < len(toks) - 1 and (_k(toks[n - 1]) in PARTICLES or _k(toks[n - 1]) in HOUSE_WORDS
                                         or (k0 in HOUSE_WORDS and n == 2 and _k(toks[1]) in FIRST_NAMES)):
                n += 1
            if k0 in FIRST_NAMES and n < first_marker and _k(toks[n]) in FIRST_NAMES | PARTICLES:
                n += 1                                   # 'Marie Le Brun', 'Jean Marc Vincent'
                while n < len(toks) - 1 and _k(toks[n - 1]) in PARTICLES:
                    n += 1
            n = min(n, max(first_marker, 2))
        elif "-" in toks[0].strip("-") and first_marker > 1:
            n = 1                                        # 'Laurent-Perrier', 'Egly-Ouriet'
        else:
            n = min(first_marker, 2) if first_marker > 2 else first_marker
        while 0 < n < len(toks) - 1 and _k(toks[n - 1]) in PARTICLES:
            n += 1                                       # 'Furlani & Ferrara'
        n = max(1, min(n, len(toks) - 1))
        return " ".join(toks[n:]), " ".join(toks[:n]), True


def _guess_row(r: WineRow, guessed: bool) -> WineRow:
    if guessed and r.producer:
        r.flags.append("producer_guess")
    return r


# ==========================================================================
# 1. Vinificio: custom WordPress catalogue, cards per producer
# ==========================================================================
def vinificio_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """.wine-card: origin 'ITALIA · PIEMONTE', producer, then .wine-line items
    (name, price, grapes, type BOLLA/BIANCO/.../MAGNUM). No vintages online."""
    s = _soup(raw)
    rows = []
    for card in s.select(".wine-card"):
        prod_el = card.select_one(".wine-card-produttore-main")
        if not prod_el:
            continue
        producer = _z(prod_el.get_text())
        org = card.select_one(".origine-label")
        origin = _z(org.get_text()) if org else ""
        region = origin.split("·")[-1].strip().title() if origin else None
        for line in card.select(".wine-line"):
            name_el = line.select_one(".wine-line-nome")
            if not name_el:
                continue
            name = _z(name_el.get_text())
            pe = line.select_one(".wine-line-prezzo")
            price = parse_price(pe.get_text()) if pe else None
            te = line.select_one(".wine-line-tipo")
            typ = _z(te.get_text()) if te else ""
            meta = line.select_one(".wine-line-meta")
            grapes = _z(meta.get_text(" ").split("•")[0]) if meta else None
            magnum = typ == "MAGNUM" or re.search(r"\bMGM\b", name)
            wine = _z(re.sub(r"\bMGM\b", "", name)) or name
            section = {"BOLLA": "Bollicine", "BIANCO": "Bianchi", "ROSSO": "Rossi", "ROSATO": "Rosati",
                       "ORANGE": "Orange", "MAGNUM": "Magnum"}.get(typ, typ.title())
            rows.append(_row(venue_id, section, wine, producer.title() if producer.isupper() else producer,
                             f"{origin} | {producer} | {name} | {pe.get_text() if pe else ''} | {grapes} | {typ}",
                             price=price, fmt=1500 if magnum else None, region=region, grapes=grapes or None))
    return rows


# ==========================================================================
# 2. Text PDFs with one wine per line: 'Producer Wine … 12%   30,00€'
#    (Menabò). Centred upper-case lines are sections, flush-left ones regions.
# ==========================================================================
PRICE_TAIL = re.compile(r"^(?P<body>\S.*?)\s+(?:€\s*)?(?P<price>\d{1,3}(?:\.\d{3})*(?:,\d{2})?|\d{1,4}(?:\.\d{2})?)\s*(?:€|euro)?\s*$", re.I)
ABV_RX = re.compile(r"\s*(?<![\d.,])\d{1,2}(?:[.,]\d{1,2})?\s*%(?:\s*vol\.?)?", re.I)
SKIP_SECTION_RX = re.compile(r"birr|beer|drink|cocktail|liquor|distillat|amar[io]\b|spirit|grapp|whisk|rum\b|gin\b|"
                             r"analcol|soft|caff|acqua|bevande|food|cucina|menu\b|dessert menu", re.I)


def _strip_abv(s: str) -> str:
    return clean_space(ABV_RX.sub(" ", s))


def line_list_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Generic text PDF: one wine per line ending with a price.

    'Producer | Wine' or 'Producer Wine' (split by ProducerSplitter). Sections
    with 'calice'/'glass' give glass prices; beer/drinks/spirits are skipped
    (a 'VINI DOLCI' sub-section inside spirits is kept)."""
    text = _pdf_text(raw)
    items = []
    section, sub = "", None
    for line in text.splitlines():
        line = ZW_RX.sub("", line).rstrip()
        s = line.strip()
        if not s:
            continue
        m = PRICE_TAIL.match(s)
        if m and not re.fullmatch(r"\d+", s):
            items.append((section, sub, m.group("body"), parse_price(m.group("price")), s))
            continue
        letters = [c for c in s if c.isalpha()]
        if letters and sum(c.isupper() for c in letters) >= 0.8 * len(letters) and len(s) < 60:
            indent = len(line) - len(line.lstrip())
            if indent >= 15:
                section, sub = s.title(), None
            else:
                sub = s.title()
    bodies = [b.split("|")[0].strip() if "|" in b else b for _, _, b, _, _ in items]
    splitter = ProducerSplitter([b for b in bodies])
    rows = []
    for sec, sub, body, price, raw_line in items:
        if SKIP_SECTION_RX.search(sec) and not (sub and re.search(r"vin[io]|dolc|passit", sub, re.I)):
            continue
        if sub and SKIP_SECTION_RX.search(sub):
            continue
        if _is_not_wine(body):
            continue
        glass = bool(re.search(r"calice|glass|mescita", sec, re.I))
        body_n = _strip_abv(body)
        if "|" in body_n:
            producer, wine = [x.strip() for x in body_n.split("|", 1)]
            guessed = False
        else:
            wine, producer, guessed = splitter.split(body_n)
        sect = sub if (glass or SKIP_SECTION_RX.search(sec)) and sub else sec
        rows.append(_guess_row(_row(venue_id, sect, wine, producer, raw_line,
                                    price=None if glass else price, glass=price if glass else None,
                                    vintage_src=body, region=None if glass else sub), guessed))
    return rows


# ==========================================================================
# 3. Enoteca Colosseo: WordPress page, one wine per <p>/line:
#    'Producer Wine (grapes) 13,00 euro [TERMINATO]', regions in upper case,
#    colour in brackets '(ROSSI)'. Sold-out lines (TERMINATO) are skipped.
# ==========================================================================
COLOSSEO_PRICE = re.compile(r"(?<![\d,.])(\d{1,4}(?:[,.]\s?\d{2})?)\s*euro\b|(?<![\d,])(\d{1,4},\d{2})(?!\d)", re.I)


def colosseo_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _lines(raw)
    try:
        lines = lines[lines.index("Wine List") + 1:]
    except ValueError:
        pass
    items, region, colour = [], None, None
    for ln in lines:
        if ln in ("Back To Top",):
            break
        m = COLOSSEO_PRICE.search(ln)
        if not m:
            if re.fullmatch(r"\((ROSSI|BIANCHI|ROSATI|ROSÈ|ROSE)\)", ln, re.I):
                colour = ln.strip("()").title()
            elif ln.isupper() and len(ln) < 40:
                region, colour = ln.title(), None
            continue
        if re.search(r"TERMINATO", ln[m.end():]) or re.match(r"annata", ln, re.I):
            continue
        body = ln[:m.start()].strip()
        price = parse_price((m.group(1) or m.group(2)).replace(" ", ""))
        items.append((region, colour, body, price, ln))
    def core(b):  # producer + wine without '(grapes)' and quoted labels
        return clean_space(re.sub(r"\(.*?\)", " ", b))
    splitter = ProducerSplitter([core(b) for _, _, b, _, _ in items])
    rows = []
    for region, colour, body, price, ln in items:
        grapes = re.search(r"\(([^)]*)\)", body)
        name = clean_space(re.sub(r"\s*\([^)]*\)", " ", body).replace("“", " “").replace("”", "” "))
        wine, producer, guessed = splitter.split(name)
        sec = colour or _section_from_words(region or "", name)
        if region and re.match(r"(SPUMANT|METODO|FRANCIACORTA|CHAMPAGNE|PASSITI)", region, re.I):
            sec = region
            region_ = None
        else:
            region_ = region
        rows.append(_guess_row(_row(venue_id, sec, wine, producer, ln, price=price, region=region_,
                                    grapes=grapes.group(1).strip() if grapes else None, fmt_src=body), guessed))
    return rows


# ==========================================================================
# 4. Mazzo: text PDF, blocks of 3 lines
#    'WINE IN CAPITALS Producer (2022)      39€' / 'grapes - 12,5% vol' / 'place,region'
# ==========================================================================
UPPER_LINE = re.compile(r"^(?P<body>\S.*?)\s*(?:\((?P<year>[\d/]{4,12})\))?\s+(?P<price>\d{1,4}(?:[.,]\d{2})?)\s*€\s*$")


def upper_name_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [_z(l) for l in _pdf_text(raw).splitlines()]
    lines = [l for l in lines if l]
    rows, section = [], ""
    for i, ln in enumerate(lines):
        m = UPPER_LINE.match(ln)
        if not m:
            if ln.isupper() and len(ln) < 30 and not re.search(r"ULTIM[AE] BOTTIGLI", ln):
                section = ln.title()
            continue
        toks = m.group("body").split()
        k = 0
        while k < len(toks) and not re.search(r"[a-zà-ÿ]", toks[k]):
            k += 1
        wine = " ".join(toks[:k]) or m.group("body")
        producer = " ".join(toks[k:]) or None
        year = m.group("year") or ""
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        grapes = None
        region = None
        j = i + 1
        while j < min(i + 3, len(lines)) and not UPPER_LINE.match(lines[j]):
            g = re.match(r"^(.*?)\s*-\s*\d{1,2}(?:[.,]\d)?\s*%\s*vol", lines[j])
            if g:
                grapes = g.group(1)
                if j + 1 < len(lines) and "," in lines[j + 1] and not UPPER_LINE.match(lines[j + 1]):
                    region = lines[j + 1].split(",")[-1].strip()
                break
            j += 1
        if re.fullmatch(r"\d{4}", year):
            wine_v = f"{wine} {year}"
        else:
            wine_v = wine
        r = _row(venue_id, section, wine_v.title() if wine_v.isupper() else wine_v, producer, ln + " | " + nxt,
                 price=parse_price(m.group("price")), region=region, grapes=grapes)
        if year and not year.isdigit():
            r.flags.append(f"vintage_text:{year}")
        rows.append(r)
    return rows


# ==========================================================================
# 5. Sentori: text PDF, left column 'DENOMINAZIONE Label • Producer [• zone]'
#    + detail line 'grapes • ageing • Alc. 13%', right column region and
#    '€ 26' (often on the line between the two).
# ==========================================================================
DETAIL_WORDS = re.compile(r"\balc\b|%|\bmesi\b|barrique|tonneau|botti\b|anfora|lieviti|biologic|biodinamic|vendemmia|"
                          r"affinamento|acciaio", re.I)


def _split_cols(line: str, min_col: int = 55) -> tuple[str, str]:
    for m in re.finditer(r"\s{3,}", line):
        if m.end() >= min_col:
            return line[:m.start()], line[m.end():]
    if len(line) - len(line.lstrip()) >= min_col:
        return "", line.strip()
    return line, ""


EXTRA_ZONES = {"borgogna", "loira", "rodano", "alsazia", "california", "marlborough", "bordeaux", "bourgogne",
               "mosella", "mosel", "rioja", "napa", "oregon", "c. du rhone", "rhone"}


def bullet_card_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [ZW_RX.sub("", l).rstrip() for l in _pdf_text(raw).splitlines()]
    items, cur, section, sub = [], None, "", None
    for line in lines:
        if not line.strip():
            continue
        left, right = _split_cols(line)
        indent = len(left) - len(left.lstrip())
        lt = left.strip()
        if not lt and not right:
            continue
        if lt and indent >= 15 and "€" not in line:
            if lt.isupper():
                section, sub = lt.title(), None
            else:
                sub = lt
            cur = None
            continue
        first = lt.split()[0] if lt else ""
        if lt and indent <= 3 and re.fullmatch(r"[A-ZÀ-Ý’'\-.]{2,}", first.rstrip(",")) and first.upper() != "ALC.":
            cur = {"section": section, "sub": sub, "title": lt, "detail": [], "right": [], "raw": [line.strip()]}
            items.append(cur)
            if right:
                cur["right"].append(right)
            continue
        if cur is None:
            continue
        if lt:
            cur["detail"].append(lt)
        if right:
            cur["right"].append(right)
        cur["raw"].append(line.strip())
    rows = []
    for it in items:
        rt = " ".join(it["right"])
        pm = re.search(r"€\s*(\d{1,4}(?:[.,]\d{1,2})?)", rt)
        if not pm:
            continue
        title = it["title"]
        if SKIP_SECTION_RX.search(it["section"]) or _is_not_wine(title):
            continue
        segs = [re.split(r"\s+-\s+|\s+\d{1,3}\s*%", x)[0].strip() for x in title.split("•")]
        segs = [x for x in segs if x and not DETAIL_WORDS.search(x)] or [title]
        producer = None
        if len(segs) >= 3 and (_is_region(segs[-1]) or _k(segs[-1]) in EXTRA_ZONES):
            segs = segs[:-1]                     # '… • Louis Moreau • Borgogna'
        if len(segs) >= 2:
            wine, producer = " ".join(segs[:-1]), segs[-1]
        else:
            wine = title
            dsegs = [x.strip() for x in " ".join(it["detail"]).split("•")]
            first = [x.strip() for x in (it["detail"][0] if it["detail"] else "").split("•") if x.strip()]
            for i, x in enumerate(dsegs):
                if re.search(r"\balc\b", x, re.I) and i + 1 < len(dsegs) and dsegs[i + 1] \
                        and not DETAIL_WORDS.search(dsegs[i + 1]):
                    producer = dsegs[i + 1]           # 'Valdobbiadene Brut • Glera • Alc. 11% • Montelvini'
                    wine = f"{title} {dsegs[0]}"
                    break
            else:
                if len(first) >= 2 and not any(DETAIL_WORDS.search(x) for x in first):
                    producer = first[-1]              # 'Castelgiocondo • M. Frescobaldi'
                    wine = f"{title} {' '.join(first[:-1])}"
        region = clean_space(re.sub(r"€\s*[\d.,]+", " ", rt)) or None
        rows.append(_row(venue_id, it["section"], wine, producer, " | ".join(it["raw"]),
                         price=parse_price(pm.group(1)), region=region, fmt_src=title,
                         grapes=next((x.strip() for x in " ".join(it["detail"]).split("•")[:1] if x.strip()), None)))
    return rows


# ==========================================================================
# 6. Wix rich-text menus (Piano C): paragraphs grouped by blank paragraphs,
#    'Denominazione "Label" € 37' then '(grapes) Producer'.
# ==========================================================================
WIX_ITEM = re.compile(r"^(?P<name>.+?)\s*€\s*(?P<price>\d{1,4}(?:[.,]\d{1,2})?)\s*(?:\((?P<grapes>[^)]*)\))?\s*(?P<prod>.*)$")


def wix_paragraph_menu(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    blocks, cur, section = [], [], ""
    for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6"]):
        if el.find(["p", "h1", "h2", "h3", "h4", "h5", "h6"]):
            continue
        t = _z(el.get_text(""))
        if el.name != "p" or not t:
            if cur:
                blocks.append((section, cur))
                cur = []
        if not t:
            continue
        if el.name != "p":
            head = _z(el.get_text("\n").split("\n")[0])
            if head.isupper() and "€" not in head:
                section = head.title()
            continue
        cur.append(t)
    if cur:
        blocks.append((section, cur))
    rows = []
    for section, lines in blocks:
        text = clean_space(" ".join(lines))
        text = re.sub(r"€\s+(?=\d)", "€ ", text)
        m = WIX_ITEM.match(text)
        if not m or not section or SKIP_SECTION_RX.search(section):
            continue
        name = m.group("name").strip()
        if _is_not_wine(name):
            continue
        producer = clean_space(m.group("prod")) or None
        glass = bool(re.search(r"calice|glass", section, re.I))
        price = parse_price(m.group("price"))
        rows.append(_row(venue_id, section, name, producer, text, price=None if glass else price,
                         glass=price if glass else None, grapes=(m.group("grapes") or "").strip() or None,
                         fmt_src=_fmt_fix(name)))
    return rows


# ==========================================================================
# 7. cartavinidigitale.it (platform, WordPress + WPBakery tabs): one tab per
#    section; each wine is <p>Wine</p><p>Producer<br>€ 45</p><ul>Denominazione,
#    Uve, Gradazione, Olfatto, Gusto</ul>. Serves every venue on the platform.
# ==========================================================================
def cartavinidigitale(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows, seen = [], set()
    for panel in soup.select(".vc_tta-panel"):
        t = panel.select_one(".vc_tta-title-text")
        section = _z(t.get_text()).title() if t else ""
        if not section or SKIP_SECTION_RX.search(section):
            continue
        for ul in panel.select("ul"):
            attrs = {}
            for li in ul.find_all("li"):
                lt = _z(li.get_text(""))
                if ":" in lt:
                    k, v = lt.split(":", 1)
                    attrs[_k(k)] = clean_space(v)
            if not ({"uve", "denominazione", "gradazione alcolica"} & set(attrs)):
                continue
            ps = []
            for sib in ul.find_previous_siblings():
                if sib.name == "ul" or sib.name == "hr":
                    break
                if sib.name == "p" and _z(sib.get_text(" ")):
                    ps.append(sib)
            ps.reverse()
            price_i = next((i for i, x in enumerate(ps) if "€" in x.get_text()), None)
            if price_i is None or price_i == 0 and len(ps) < 1:
                continue
            pp = [_z(x) for x in ps[price_i].get_text("\n").split("\n") if _z(x)]
            price_txt = next((x for x in pp if "€" in x), "")
            prod_lines = [x for x in pp if "€" not in x]
            if any(re.search(r"non disponibile|esaurito", x, re.I) for x in prod_lines):
                continue                                         # sold out
            region = None
            if price_i > 0:
                wine = clean_space(" ".join(_z(x.get_text(" ")) for x in ps[:price_i]))
                producer = prod_lines[0] if prod_lines else None
                region = " ".join(prod_lines[1:]) or None
            else:                                   # wine and producer in one paragraph
                wine = prod_lines[0] if prod_lines else ""
                producer = " ".join(prod_lines[1:]) or None
            if not wine or _is_not_wine(wine):
                continue
            price = parse_price(price_txt)
            den = attrs.get("denominazione") or ""
            key = (section, wine, producer, price)
            if key in seen:
                continue
            seen.add(key)
            glass = bool(re.search(r"calice|glass", section, re.I))
            fmt = 1500 if re.search(r"magnum", section, re.I) else None
            rows.append(_row(venue_id, section, wine, producer, f"{wine} | {producer} | {price_txt} | {den} | {attrs.get('uve', '')}",
                             price=None if glass else price, glass=price if glass else None, fmt=fmt,
                             grapes=attrs.get("uve") or None, fmt_src=_fmt_fix(wine), region=region))
    return rows


# ==========================================================================
# 8. Two-column "card" menus (Astemio, Quartino - same designer):
#    'PRODUCER,' / 'WINE NAME  25€' / 'Region - 13% alc. vol.' / 'grapes'.
#    Wine pages have headers 'Selezione Vini Rossi in Mescita / in Bottiglia';
#    food, drinks and spirits pages are skipped.
# ==========================================================================
CARD_REGION = re.compile(r"^(?P<region>.+?)\s*-\s*\d{1,2}(?:[.,]\d{1,2})?\s*%?\s*a\s?l\s?c", re.I)
CARD_PRICE = re.compile(r"(?<![\d,])(\d{1,4}(?:,\d{2})?)\s*€")


def _two_cols(line: str, min_col: int = 70) -> list[str]:
    for m in re.finditer(r"\s{3,}(?=\S)", line):
        if m.end() >= min_col and not re.match(r"\d{1,4}(?:,\d{2})?\s*€", line[m.end():]):
            return [line[:m.start()], line[m.end():]]
    return [line, ""]


def _despace(s: str) -> str:
    """'ARGIOLA S,' -> 'ARGIOLAS,' (letter-spacing artefacts of the PDF)."""
    s = re.sub(r"(?<=[A-ZÀ-Ý]{2}) (?=[B-DF-HJ-NP-TW-Z]\b,?)", "", s)
    return clean_space(s)


def card_menu_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for page in range(1, _pdf_pages(raw) + 1):
        text = _pdf_text(raw, first=page, last=page)
        cols: list[list[tuple[int, str]]] = [[], []]
        heads: list[list[tuple[int, str | None, bool]]] = [[], []]
        for n, line in enumerate(text.splitlines()):
            if not line.strip():
                continue
            line = ZW_RX.sub("", line)
            parts = _two_cols(line)
            wide = not parts[1].strip() and (len(line) - len(line.lstrip()) >= 10 or not heads[1])
            for i, part in enumerate(parts):
                if not part.strip():
                    continue
                flat = re.sub(r"\s", "", part).upper()
                targets = (0, 1) if wide else (i,)
                if "SELEZIONE" in flat:
                    if "VINI" in flat or "BOLLICINE" in flat or "CHAMPAGNE" in flat:
                        colour = next((w for w in ("ROSSI", "BIANCHI", "ROSATI", "BOLLICINE", "CHAMPAGNE",
                                                   "DOLCI", "ORANGE") if w in flat), "")
                        origin = next((w for w in ("ITALIANE", "FRANCESI", "ESTERE") if w in flat), "")
                        h = (n, clean_space(f"{colour.title()} {origin.title()}") or "Vini",
                             "MESCITA" in flat or "GLASS" in flat)
                    else:
                        h = (n, None, False)
                    for t in targets:
                        heads[t].append(h)
                    continue
                if re.fullmatch(r"(IN)?MESCITA|.*\(GLASS\)", flat) or re.fullmatch(r"(IN)?BOTTIGLIA|.*\(BOTTLE\)", flat):
                    if "MESCITA" in flat or "GLASS" in flat:
                        for t in (0, 1):
                            if heads[t] and heads[t][-1][0] >= n - 3 and (t == i or wide or not parts[1 - i].strip()):
                                heads[t][-1] = (heads[t][-1][0], heads[t][-1][1], True)
                    continue
                if re.match(r"(BAR|COCKTAIL|GINTONIC|GIN$|RUM|VODKA|WHISK|VERMOUTH|AMAR|GRAPP|TEQUILA|COGNAC|"
                            r"SIGNATURE|SPRITZ|FOOD|DOLCI$|DESSERT)", flat) and not part.rstrip().endswith(",") \
                        and "€" not in part and not CARD_REGION.match(part):
                    for t in targets:
                        heads[t].append((n, None, False))
                    continue
                cols[i].append((n, part.strip()))

        def sect_at(c, n):
            h = [x for x in heads[c] if x[0] <= n]
            return (h[-1][1], h[-1][2]) if h else (None, False)

        for c, colp in enumerate(cols):
            col = [t for _, t in colp]
            i = 0
            while i < len(col):
                ln = col[i]
                section, glass = sect_at(c, colp[i][0])
                if section and re.match(r"^[^a-z]*,\s*(?:\d{1,4}(?:,\d{2})?\s*€)?\s*$", ln) and ln[0].isalpha():
                    block = [ln]
                    j = i + 1
                    region_m = None
                    while j < len(col) and j < i + 6:
                        region_m = CARD_REGION.match(col[j])
                        if region_m:
                            break
                        block.append(col[j])
                        j += 1
                    if not region_m:
                        i += 1
                        continue
                    grapes = col[j + 1] if j + 1 < len(col) and not col[j + 1].rstrip().endswith(",") else None
                    btxt = " ".join(block)
                    pm = CARD_PRICE.search(btxt)
                    producer = _despace(CARD_PRICE.sub("", block[0]).strip().rstrip(","))
                    wine = _despace(CARD_PRICE.sub("", " ".join(block[1:])))
                    price = parse_price(pm.group(1)) if pm else None
                    if wine and not _is_not_wine(wine):
                        rows.append(_row(venue_id, section, wine.title(), producer.title(),
                                         " | ".join(block + [col[j]]), price=None if glass else price,
                                         glass=price if glass else None,
                                         region=_despace(region_m.group("region")), grapes=grapes))
                    i = j + 1
                    continue
                i += 1
    return rows


# ==========================================================================
# 9. Cantina e Cucina: one-page two-column PDF,
#    'Wine Producer [2018] - Region 12,5%   € 24,00' (price sometimes on the
#    next line). Producer = last name-like word(s) before ' - Region'.
# ==========================================================================
CC_ITEM = re.compile(r"(?P<body>[A-ZÀ-Ý][^€]*?)\s+-\s+(?P<region>[A-Za-zÀ-ÿ'’ ]+?)\s+(?:0[.,]75\s+)?"
                     r"(?P<abv>\d{1,2}(?:[.,]\d)?\s?%)(?:\s*\(\d+\))?(?:\s*€\s*(?P<price>\d{1,4}(?:,\d{2})?))?")


def _producer_from_end(name: str) -> tuple[str, str | None]:
    toks = name.split()
    tail = []
    while toks and not toks[-1][:1].isupper():          # 'Lambrusco Panzon sparkling&sweet'
        tail.insert(0, toks.pop())
    if tail and toks:
        w, p = _producer_from_end(" ".join(toks))
        return clean_space(f"{w} {' '.join(tail)}"), p
    if len(toks) < 2:
        return name, None
    n = 1
    while n < len(toks) - 1 and (_k(toks[-n - 1]) in HOUSE_WORDS | PARTICLES | FIRST_NAMES):
        n += 1
    if _is_wine_word(toks[-1]):
        return name, None
    return " ".join(toks[:-n]), " ".join(toks[-n:])


def dash_region_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [ZW_RX.sub("", l).rstrip() for l in _pdf_text(raw).splitlines()]
    rows = []
    heads: dict[int, tuple[str, bool]] = {}           # side (0 left, 1 right) -> (section, glass)
    pending: list[tuple[int, int, dict, str]] = []    # items waiting for a price on a later line
    for li, line in enumerate(lines):
        if not line.strip():
            continue
        for hm in re.finditer(r"(?:(?:TOP\s+)?VINI\s+\w+|\w+ al Bicchiere|Bere per dimenticare|Birr\w+[^\n]*?|Amari|"
                              r"Espresso|Moscato d’Asti)(?=\s{2,}|\s*\(|$)", line):
            side = 0 if hm.start() < 100 else 1
            h = hm.group(0)
            if re.search(r"vin|bicchiere", h, re.I) and not re.search(r"birr", h, re.I):
                heads[side] = (h.title(), "bicchiere" in h.lower())
            else:
                heads[side] = ("", False)
        for m in CC_ITEM.finditer(line):
            side = 0 if m.start() < 100 else 1
            sec, glass = heads.get(side, ("", False))
            if not sec:
                continue
            d = {"body": m.group("body"), "region": m.group("region"), "sec": sec, "glass": glass,
                 "raw": m.group(0)}
            if m.group("price"):
                d["price"] = parse_price(m.group("price"))
                rows.append(d)
            else:
                pending.append((li, m.start(), d, ""))
        for pm in re.finditer(r"€\s*(\d{1,4},\d{2})", line):
            # a lone price for an item written on a line above in the same column
            before = line[:pm.start()]
            if CC_ITEM.search(before[max(0, pm.start() - 80):]):
                continue
            for k, (pli, pcol, d, _) in enumerate(pending):
                if pli < li <= pli + 3 and abs(pcol - pm.start()) < 90 and (pcol < 100) == (pm.start() < 130):
                    d["price"] = parse_price(pm.group(1))
                    rows.append(d)
                    pending.pop(k)
                    break
    out = []
    for d in rows:
        body = re.sub(r"^Vino della Casa\s+", "", d["body"]).strip()
        wine, producer = _producer_from_end(re.sub(r"\s+(?:19|20)\d{2}$", "", body))
        yr = re.search(r"(?:19|20)\d{2}$", body)
        r = _row(venue_id, d["sec"], wine + (f" {yr.group(0)}" if yr else ""), producer, d["raw"],
                 price=None if d["glass"] else d.get("price"), glass=d.get("price") if d["glass"] else None,
                 region=d["region"].strip())
        out.append(_guess_row(r, bool(producer)))
    return out


# ==========================================================================
# 10. Il Locale: WordPress plugin 'il-locale-carta-vini' with a public REST
#     endpoint /wp-json/ilcv/v1/wines (JSON: nome, cantina, annata, prezzo,
#     prezzo_calice, stato). The fetcher reads the endpoint from the page.
# ==========================================================================
def _sleep_for(url: str) -> None:
    """Wait PAUSE seconds, or the site's Crawl-delay when it asks for more."""
    p = urlparse(url)
    rp = _robots.get(f"{p.scheme}://{p.netloc}")
    delay = None
    try:
        delay = rp.crawl_delay(UA) if rp else None
    except Exception:
        delay = None
    time.sleep(max(PAUSE, float(delay or 0)))


def ilcv_fetch(list_url: str) -> bytes:
    s = requests.Session()
    html = _get(list_url, s).text
    m = re.search(r'data-rest-url="([^"]+)"', html)
    rest = m.group(1) if m else urljoin(list_url, "/wp-json/ilcv/v1/")
    mode = (re.search(r'data-mode="([^"]+)"', html) or [None, "ristorante"])[1]
    items, page = [], 1
    while page <= 30:
        url = f"{rest}wines?mode={mode}&page={page}&per_page=100"
        _sleep_for(url)
        r = _get(url, s)
        r.raise_for_status()
        d = r.json()
        items += d.get("items") or []
        if not d.get("items") or len(items) >= int(d.get("total") or 0):
            break
        page += 1
    return json.dumps({"items": items}, ensure_ascii=False).encode()


def ilcv_json(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for it in json.loads(raw).get("items", []):
        if it.get("stato") in ("sold_out", "unavailable", "soldout"):
            continue
        name = clean_space(it.get("nome") or "")
        cat = clean_space(it.get("categoria") or "")
        if not name or _is_not_wine(name, cat):
            continue
        annata = str(it.get("annata") or "")
        glass = it.get("prezzo_calice") if it.get("calice_disponibile") else None
        fmt_txt = it.get("formato") or ""
        r = _row(venue_id, cat, name + (f" {annata}" if annata and annata not in name else ""),
                 it.get("cantina"), f'{name} | {it.get("cantina")} | {annata} | {fmt_txt} | {it.get("prezzo")} | '
                                    f'calice {it.get("prezzo_calice")} | {it.get("stato")}',
                 price=it.get("prezzo"), glass=glass, region=it.get("regione") or None,
                 fmt_src=_fmt_fix(f"{fmt_txt} {name}"))
        if it.get("stato") == "last_bottles":
            r.flags.append("last_bottles")
        rows.append(r)
    return rows


# ==========================================================================
# 11. Several PDFs linked from one page (NOSTRO: by-the-glass list + sparkling
#     list). The fetcher finds the links on the page each time, so renamed
#     uploads are picked up; the importer parses each PDF.
# ==========================================================================
def linked_pdfs_fetch(list_url: str, pattern: str = r"carta|vini|bolle|wine") -> bytes:
    s = requests.Session()
    html = _get(list_url, s).text
    rx = re.compile(pattern, re.I)
    urls = []
    for href in re.findall(r'href="([^"]+\.pdf)"', html, re.I):
        u = urljoin(list_url, href)
        if rx.search(u.rsplit("/", 1)[-1]) and u not in urls:
            urls.append(u)
    pdfs = []
    for u in urls:
        _sleep_for(u)
        r = _get(u, s)
        r.raise_for_status()
        pdfs.append({"url": u, "b64": base64.b64encode(r.content).decode()})
    return json.dumps({"pdfs": pdfs}).encode()


def _pdf_blobs(raw: bytes) -> list[bytes]:
    if raw[:4] == b"%PDF":
        return [raw]
    try:
        return [base64.b64decode(p["b64"]) for p in json.loads(raw)["pdfs"]]
    except (ValueError, KeyError, TypeError):
        return []


EMOJI_RX = re.compile(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")
NOSTRO_PAIR = re.compile(r"(?:^|\s)(\d{1,2})\s+(\d{2,3})\s*$|\bn\.?d\.?\s*$")
NOSTRO_PRICE = re.compile(r"\s{2,}(?:(\d{1,4})\s*€|nsd|n\.d\.)\s*$")


def nostro_pdfs(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for pdf in _pdf_blobs(raw):
        lines = [EMOJI_RX.sub("", ZW_RX.sub("", l)).rstrip() for l in _pdf_text(pdf).splitlines()]
        lines = [l for l in lines if l.strip()]
        text = "\n".join(lines)
        if "mescita" in text.lower():
            section = ""
            for i, ln in enumerate(lines):
                t = clean_space(ln)
                h = re.match(r"^(Bollicine|Bianchi|Rosati|Rossi|Orange|Macerati|Dolci|Passiti)\s*/", t)
                if h:
                    section = h.group(1)
                    continue
                parts = [x.strip() for x in re.split(r"\s*–\s*", t) if x.strip()]
                if len(parts) < 2 or not parts[1][:1].isupper() or DETAIL_WORDS.search(parts[1]) \
                        or re.search(r"gr/l|%", parts[0]):
                    continue
                glass = bottle = None
                for nxt in lines[i:i + 4]:
                    pm = NOSTRO_PAIR.search(nxt)
                    if pm:
                        if pm.group(1):
                            glass, bottle = float(pm.group(1)), float(pm.group(2))
                        break
                parts[-1] = NOSTRO_PAIR.sub("", parts[-1]).strip()
                wine = parts[0]
                producer = parts[1] if len(parts) >= 3 or "," not in parts[1] else None
                region = parts[2] if len(parts) >= 3 else (parts[1] if producer is None else None)
                rows.append(_row(venue_id, f"{section} (calice)" if section else "Calice", wine, producer, t,
                                 price=bottle, glass=glass, region=region))
        else:
            section, sub = "", None
            for ln in lines:
                t = clean_space(ln)
                pm = NOSTRO_PRICE.search(ln)
                if not pm:
                    if len(t) < 45 and not re.search(r"\d|–|,", t) and "BOLLE" not in t:
                        if re.search(r"metodo|champagne", t, re.I) and not sub:
                            section = t
                        elif re.search(r"metodo", t, re.I):
                            section, sub = t, None
                        else:
                            sub = t
                    continue
                body = clean_space(ln[:pm.start()])
                if "–" in body:
                    zone, body = [x.strip() for x in body.split("–", 1)]
                else:
                    zone = None
                if "," in body:
                    producer, wine = [x.strip() for x in body.split(",", 1)]
                else:
                    wine, producer, guessed = ProducerSplitter([]).split(body)
                price = float(pm.group(1)) if pm.group(1) else None
                r = _row(venue_id, section or "Bollicine", wine, producer, t, price=price, region=zone or sub)
                if price is None:
                    r.flags.append("not_available")
                rows.append(r)
    return rows


# ==========================================================================
# 12. Vineria Bonelli: server-rendered list, one <a class="cv-wine-row"> per
#     wine: <h3>wine</h3><p>Producer · 2016 · Territory</p>. No prices are
#     published ("prezzi non esposti in questa versione pubblica").
# ==========================================================================
def bonelli_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for a in soup.select("a.cv-wine-row"):
        h = a.find("h3")
        p = a.select_one(".cv-wine-main > p") or a.find("p")
        if not h:
            continue
        wine = _z(h.get_text(" "))
        meta = [x.strip() for x in _z(p.get_text(" ")).split("·")] if p else []
        producer = meta[0] if meta else None
        year = meta[1] if len(meta) > 1 else ""
        terr = meta[2] if len(meta) > 2 and "aggiornamento" not in meta[2] else None
        color = (a.get("data-color") or "").strip()
        if _is_not_wine(wine) or re.search(r"distillat|liquor|birr", color, re.I):
            continue
        side = a.select_one(".cv-wine-side span")
        grapes = _z(side.get_text()) if side else None
        if grapes and (grapes.lower() in {"rosso", "bianco", "spumante", "rosato", "dolce", "bianco dolce"}
                       or "aggiornamento" in grapes):
            grapes = None
        rows.append(_row(venue_id, color.title() or "Vini", wine + (f" {year}" if re.fullmatch(r"\d{4}", year) else ""),
                         producer, f"{wine} | {' · '.join(meta)} | {color} | {a.get('href')}",
                         region=terr, grapes=grapes, fmt_src=_fmt_fix(wine)))
    return rows


# ==========================================================================
# 13. Bernabei (Magento/Hyvä shop, three Rome shops sharing one online
#     catalogue): listing pages '?p=N' (allowed by robots.txt, Crawl-delay 10
#     honoured). Tiles: producer, title with vintage, '75 cl / 13,5%', price.
# ==========================================================================
def magento_pages_fetch(list_url: str, max_pages: int = 250) -> bytes:
    s = requests.Session()
    pages, seen = [], set()
    for page in range(1, max_pages + 1):
        url = list_url if page == 1 else f"{list_url}{'&' if '?' in list_url else '?'}p={page}"
        if page > 1:
            if not allowed_by_robots(url):
                break                  # robots.txt (as fetch.py reads it) forbids the next page
            _sleep_for(url)
        r = _get(url, s)
        if r.status_code == 404:
            break
        r.raise_for_status()
        ids = set(re.findall(r'data-sku="([^"]+)"', r.text))
        if not ids or ids <= seen:
            break                      # past the last page Magento repeats the last one
        seen |= ids
        pages.append({"url": url, "html": r.text})
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def _pages_html(raw: bytes) -> list[str]:
    try:
        return [p["html"] for p in json.loads(raw)["pages"]]
    except (ValueError, KeyError, TypeError):
        return [raw.decode("utf-8", errors="replace")]


def magento_tiles(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, seen = [], set()
    for html in _pages_html(raw):
        soup = _soup(html)
        for form in soup.select("form.product-item"):
            sku = form.get("data-sku")
            if sku in seen:
                continue
            seen.add(sku)
            a = form.select_one("div.line-clamp-2 a")
            if not a:
                continue
            title = _z(a.get_text(" "))
            box = a.find_parent("div", class_="line-clamp-2")
            prev = box.find_previous_sibling("div") if box else None
            producer = _z(prev.get_text(" ")) if prev else None
            info = box.find_next_sibling("div") if box else None
            info_t = _z(info.get_text(" ")) if info else ""
            reg = form.select_one("span.text-primary-light")
            region = _z(reg.get_text()) if reg else None
            pr = form.find(string=re.compile(r"\d+,\d{2}\s*€"))
            price = parse_price(str(pr)) if pr else None
            if _is_not_wine(title) or re.search(r"\b(?:gin|rum|whisk|grappa|amaro|vodka|cognac)\b", info_t, re.I):
                continue
            wine = title
            if producer:
                w = clean_space(re.sub(r"\s*\b" + re.escape(producer) + r"\b\s*", " ", title, flags=re.I))
                wine = w or title
            rows.append(_row(venue_id, _section_from_words(title), wine, producer,
                             f"{sku} | {title} | {producer} | {info_t} | {region} | {price}",
                             price=price, vintage_src=title, fmt_src=f"{info_t} {title}",
                             region=region.split(",")[-1].strip() if region else None))
    return rows


# ==========================================================================
# 14. Wix Restaurants "Menus" widget (Crash): data-hook="section.container"
#     with section.name and items (item.name / item.description / item.price).
#     Crash describes wines as 'Name' + 'Producer - Region'.
# ==========================================================================
def wix_restaurant_menu(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for sec in soup.select('[data-hook="section.container"]'):
        sn = sec.select_one('[data-hook="section.name"]')
        section = _z(sn.get_text()) if sn else ""
        if not re.search(r"vin[oi]|bollicin|champagne|spumant|calice|wine", section, re.I) \
                or re.search(r"cocktail|birr|sake|analcol", section, re.I):
            continue
        glass = bool(re.search(r"calice|glass", section, re.I))
        for it in sec.select('[data-hook="item.root"]'):
            ne = it.select_one('[data-hook="item.name"]')
            de = it.select_one('[data-hook="item.description"]')
            pe = it.select_one('[data-hook="item.price"]')
            name = _z(ne.get_text()) if ne else ""
            desc = _z(de.get_text(" ")) if de else ""
            if not name or _is_not_wine(name, desc):
                continue
            if re.search(r"liquor|distillat|amar", section, re.I) and not any(
                    _k(t) in WINE_WORDS or _k(t) in {"porto", "marsala", "madeira", "sherry", "tawny", "colheita"}
                    for t in re.split(r"[\s,]+", name)):
                continue                                 # mixed 'Vini dolci e liquori': keep the wines only
            parts = [x.strip() for x in re.split(r"\s+[-–]\s+|,\s+", desc, maxsplit=1)]
            producer, region = (parts[0], parts[1] if len(parts) > 1 else None) if desc else (None, None)
            if "," in name:                     # 'Recioto della Valpolicella, Musella, 2017' / 'Sauternes, Chateau Gallien'
                segs = [x.strip() for x in name.split(",") if x.strip()]
                yrs = [x for x in segs[1:] if re.fullmatch(r"(?:19|20)\d{2}", x)]
                others = [x for x in segs[1:] if x not in yrs]
                if others:
                    name = " ".join([segs[0]] + yrs)
                    producer, region = others[0], desc or None
            price = parse_price(pe.get_text()) if pe else None
            rows.append(_row(venue_id, section.title(), name, producer, f"{name} | {desc} | {pe.get_text() if pe else ''}",
                             price=None if glass else price, glass=price if glass else None, region=region))
    return rows


ROMA_IMPORTERS = {
    "wix_restaurant_menu": wix_restaurant_menu,
    "magento_tiles": magento_tiles,
    "bonelli_html": bonelli_html,
    "nostro_pdfs": nostro_pdfs,
    "ilcv_json": ilcv_json,
    "dash_region_pdf": dash_region_pdf,
    "card_menu_pdf": card_menu_pdf,
    "cartavinidigitale": cartavinidigitale,
    "wix_paragraph_menu": wix_paragraph_menu,
    "bullet_card_pdf": bullet_card_pdf,
    "upper_name_pdf": upper_name_pdf,
    "colosseo_html": colosseo_html,
    "vinificio_html": vinificio_html,
    "line_list_pdf": line_list_pdf,
}

# Sources that need more than one request (key = "fetcher" in sources_roma.json).
ROMA_FETCHERS = {
    "ilcv": ilcv_fetch,
    "linked_pdfs": linked_pdfs_fetch,
    "magento_pages": magento_pages_fetch,
}
