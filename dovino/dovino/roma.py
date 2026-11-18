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

from .fetch import UA, TIMEOUT, allowed_by_robots, _robots
from .model import WineRow
from .shops import (LITRE_RX, _is_region, NON_WINE_SECTION_RX, PAUSE, Blocked, _get, _is_not_wine, _norm, _pdf_pages,
                    _pdf_text, _row, _section_from_words, _soup)
from .textutil import clean_space, find_vintage, parse_price, strip_accents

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
                            r"SIGNATURE|SPRITZ|FOOD|DOLCI$|DESSERT)", flat) and not part.rstrip().endswith(","):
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


ROMA_IMPORTERS = {
    "card_menu_pdf": card_menu_pdf,
    "cartavinidigitale": cartavinidigitale,
    "wix_paragraph_menu": wix_paragraph_menu,
    "bullet_card_pdf": bullet_card_pdf,
    "upper_name_pdf": upper_name_pdf,
    "colosseo_html": colosseo_html,
    "vinificio_html": vinificio_html,
    "line_list_pdf": line_list_pdf,
}
