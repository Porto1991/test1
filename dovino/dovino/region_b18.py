"""Importers for batch 18 of Paolo's list of December 2026: Valle d'Aosta
(Courmayeur, Cervinia, Pila, Aosta, Saint-Vincent), Turin and Piedmont.

Sources are in sources_b18.json (ids ``n<census>_<slug>``). Every importer has
the usual signature ``fn(venue_id, raw) -> list[WineRow]`` and is registered in
``REGION_IMPORTERS`` under a ``b18_`` name. Paolo's per-venue instructions
(skip glasses, Coravin, half bottles, magnums / large formats, spirits, beer,
loose wine) are applied in each importer; pipeline.keep_row removes the rest.
``section`` keeps the list's colour heading (Bianchi / Rossi / Bollicine...),
which drives the type filter.
"""
from __future__ import annotations

import re

from .model import WineRow
from .region_extra import _mk, _pdf_lines, _tidy
from .roma import ProducerSplitter, _is_wine_word, _k
from .shops import _soup
from .textutil import clean_space

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<!\d){YEAR}(?!\d)")
GLASS_RX = re.compile(r"calice|calici|al bicchiere|by the glass|coravin|\bin mescita\b", re.I)
SKIP_RX = re.compile(r"distillat|grapp|whisk|\brum\b|\bgin\b|vodka|cognac|armagnac|calvados|liquor|amari\b|"
                     r"birr|beer|bibite|analcol|alcohol free|\bsfus[oi]\b|caff[eè]|acqua|cocktail|aperitiv", re.I)
BIG_RX = re.compile(r"magnum|j[ée]roboam|r[ée]hoboam|mathusalem|balthazar|nabuc|salmanazar|grandi formati|"
                    r"\b1[.,]5\s*l|\b150\s*cl|\b3\s*l(?:t|itri)?\b|\b1500\s*ml|large formats?", re.I)
HALF_RX = re.compile(r"0[.,]375|cl\s*37[.,]5|0[.,]50+\b|\b500\s*ml|\b375\s*ml|\b37[.,]5\s*cl|mezz[ae] bottigli|1/2\s*b(?:ottiglia|t)|half bottles?|"
                     r"\b0[.,]5\s*l|\b0[.,]25|\b0[.,]20?\s*l|piccoli formati|small formats?", re.I)
PRICE_TAIL = re.compile(r"(?:€\s*)?(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:\.\d{2})?)\s*(?:€|euro)?\s*$")


def _colour(t: str) -> str | None:
    t = t.lower().replace("dolcetto", "")
    for words, name in [
        (("champagne",), "Champagne"),
        (("spumant", "bollicin", "bolle", "metodo classico", "franciacorta", "frizzant", "prosecco", "sparkling",
          "alta langa", "trento doc", "cremant", "crémant", "charmat"), "Bollicine"),
        (("rosat", "rosé", "rosè", "rose'", "rosè", "rosés"), "Rosati"),
        (("orange", "macerat", "anfora"), "Orange"),
        (("dolci", "dolce", "passit", "dessert", "meditazion", "muffat", "liquoros", "sweet", "moscato d"), "Dolci"),
        (("bianc", "white", "blanc"), "Bianchi"),
        (("ross", "red", "rouge"), "Rossi"),
    ]:
        if any(w in t for w in words):
            return name
    return None


def _p(s: str | None) -> float | None:
    """'1.250,00' / '45,00' / '45' / '45.00' -> float."""
    if not s:
        return None
    s = s.strip().replace("€", "").strip()
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?", s):
        s = s.replace(".", "")
    elif re.fullmatch(r"\d{1,3}(?:,\d{3})+,\d{2}", s):          # '1,400,00'
        s = s[:-3].replace(",", "") + s[-3:]
    s = s.replace(",", ".")
    try:
        v = float(s)
    except ValueError:
        return None
    return v if 5 <= v <= 20000 else None


def _cells(line: str) -> list[str]:
    return [c.strip() for c in re.split(r"\s{2,}", line.strip()) if c.strip()]


def _bad(*texts: str | None) -> bool:
    t = " ".join(x for x in texts if x)
    return bool(GLASS_RX.search(t) or SKIP_RX.search(t))


def _uniq(rows: list[WineRow]) -> list[WineRow]:
    seen, out = set(), []
    for r in rows:
        k = (r.wine.lower(), (r.producer or "").lower(), r.vintage, r.price_bottle)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


# ==========================================================================
# 900 Hotel Chalet Svizzero (Courmayeur): 'Wine [– 2013]   Producer   500,00€',
# a wrapped name on the next line, '(grapes)'; sub-headings '0,375 lt e 0,5 lt'
# and '1,5 lt e oltre' (skipped, as Paolo asks), then the next colour heading.
# ==========================================================================
def b18_svizzero_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, skip, last = "?", False, None
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s:
            last = None
            continue
        c = _cells(line)
        m = re.fullmatch(r"(\d+(?:\.\d{3})*,\d{2})\s*€?", c[-1]) if len(c) >= 3 else None
        if m:
            wine, prod = " ".join(c[:-2]), c[-2]
            last = [section, wine, prod, _p(m.group(1)), line, skip]
            rows.append(last)
            continue
        if s.startswith("("):
            last = None
            continue
        if last is not None and len(c) == 1:                  # wrapped name
            last[1] += " " + s
            last[4] += " " + s
            continue
        if re.search(r"0,375 lt|1,5 lt", s):
            skip = True
            continue
        col = _colour(s)
        if (col or "vetrina" in s.lower()) and len(c) == 1 and len(s) < 40:
            section, skip = s, False
        elif re.search(r"distillat|grappa", s, re.I):
            section, skip = s, True
    out = []
    for section, wine, prod, price, raw_line, skp in rows:
        if skp or BIG_RX.search(wine) or HALF_RX.search(wine) or _bad(section, wine):
            continue
        y = YEAR_RX.search(wine)
        wine = _tidy(re.sub(r"\s{2,}", " ", re.sub(rf"\s*[–-]?\s*{YEAR}\s*", " ", wine)))
        wine = _tidy(re.sub(r"\s*[–-]\s*R\.S\.\s*$", "", wine))
        out.append(_mk(venue_id, section, wine, prod, raw_line, price, year=y.group(0) if y else "-"))
    return _uniq(out)


# ==========================================================================
# 901 Lo Sciatore (Courmayeur): no prices. 'Producer [M] [biologico]' heading,
# 'Wine [light|steak]        2025 / s.a.', then one appellation/grape line.
# Half bottles and magnums (last pages) are left out, as Paolo asks.
# ==========================================================================
def b18_sciatore_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, producer, pending, after_wine, started = "?", None, None, False, False
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s or re.fullmatch(r"\d{1,2}", s) or "pag." in s:
            continue
        if re.match(r"(?i)mezze bottiglie|magnum|grandi formati|piccoli formati", s) and started:
            break
        m = re.fullmatch(rf"(.+?)\s{{3,}}({YEAR}|s\.\s?a\.)", s)
        if m:
            started = True
            if pending:
                producer, pending = pending, None
            wine = re.sub(r"\s+(?:light|steak)$", "", m.group(1).strip())
            if not _bad(section, wine) and not HALF_RX.search(wine) and not BIG_RX.search(wine):
                rows.append(_mk(venue_id, section, wine, producer, s, None, year=m.group(2)))
            after_wine = True
            continue
        if re.match(r"(?:Spumanti|Bianchi|Rosati|Rossi|Vini da dessert)\s*\|", s):
            section, after_wine, pending = s.split("|")[0].strip(), False, None
            started = True
            continue
        if after_wine:
            after_wine = False                                   # appellation / grapes
            continue
        if started:
            pending = re.sub(r"\s+M(?=\s|$|biolog|biodin|triple).*$|\s+(?:biologico|biodinamico|triple a)$", "", s, flags=re.I).strip()
    return _uniq(rows)


# ==========================================================================
# 902 Hotel La Grange (Entrèves): 'Wine   Producer   [2022]   €  39.00',
# grapes in brackets below; centred headings 'Vini Rossi' / 'Valle D'Aosta'.
# The last pages ('Bottiglie Grandi Formati') are left out, as Paolo asks.
# ==========================================================================
def b18_lagrange_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section = "?"
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s:
            continue
        if re.search(r"(?i)grandi formati", s):
            break
        m = re.fullmatch(r"(.+?)\s*€\s*(\d+[.,]\d{2})", s)
        if not m:
            if len(_cells(line)) == 1 and _colour(s) and len(s) < 40 and "(" not in s and "%" not in s:
                section = s
            continue
        c = _cells(m.group(1))
        if len(c) < 2:
            continue
        wine, prod, rest = c[0], c[1], " ".join(c[2:])
        if _bad(section, wine) or BIG_RX.search(s) or HALF_RX.search(s):
            continue
        y = YEAR_RX.findall(rest)
        rows.append(_mk(venue_id, section, wine, prod, s, _p(m.group(2)),
                        year=y[0] if len(y) == 1 and "dal" not in rest else "-"))
    return _uniq(rows)


# ==========================================================================
# 903 iH Gusto (Courmayeur): 'Producer Wine 2023      30€' (producer split by
# ProducerSplitter, learnt from the whole list), appellation / grapes lines
# below, upper-case colour headings 'VINI BIANCHI | WHITE WINES'.
# ==========================================================================
IHGUSTO_MULTI = ("Feudo S. Maurizio", "Guado al Melo", "Bruno Paillard", "Marjan Simcic", "Ada Nada", "I Fabbri",
                 "La Rasina", "Feudo Montoni")


def b18_ihgusto_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section = [], "?"
    for line in _pdf_lines(raw):
        s = line.strip()
        m = re.fullmatch(r"(.+?)\s{3,}(\d{2,4})\s*€", s)
        if not m:
            if s.isupper() and (_colour(s) or "OLTRE CONFIN" in s) and not re.search(r"\d", s):
                section = s.split("|")[0].strip()
            continue
        text = m.group(1)
        if _bad(section, text):
            continue
        y = YEAR_RX.search(text)
        text = _tidy(re.sub(r"\s{2,}", " ", YEAR_RX.sub(" ", text)))
        prod = next((p for p in IHGUSTO_MULTI if text.startswith(p + " ")), text.split()[0])
        rows.append(_mk(venue_id, section, text[len(prod):], prod, s, _p(m.group(2)),
                        year=y.group(0) if y else "-"))
    return _uniq(rows)


# ==========================================================================
# Lists grouped by producer: a producer line, then 'Wine   2018   10,00 €'
# (vintage or s.a., price), then `desc` lines (grapes) below each wine.
# Centred lines with a colour word are sections.
# ==========================================================================
SECTION_START = re.compile(r"(?i)\s*(?:vin[io]|bollicin|spumant|champagne|rossi|bianchi|ros[ée]s?|rosati|dolci|passiti|"
                           r"muffati|metodo|bolle|red|white|sparkling|sweet)")


def _producer_blocks(venue_id: str, lines: list[str], wine_rx: re.Pattern, desc: int = 1,
                     skip_section: re.Pattern | None = None, heading_indent: int = 8) -> list[WineRow]:
    rows: list[WineRow] = []
    section, producer, pending, after = "?", None, None, 0
    for line in lines:
        s = line.strip()
        if not s:
            continue
        m = wine_rx.fullmatch(s)
        if m:
            if pending:
                producer, pending = pending, None
            gd = m.groupdict()
            wine, year, price = gd["wine"].strip(), gd.get("year"), _p(gd.get("price"))
            if not (_bad(section, wine) or BIG_RX.search(wine) or HALF_RX.search(wine)
                    or (skip_section and skip_section.search(section))):
                rows.append(_mk(venue_id, section, wine, producer, f"{producer} | {s}", price,
                                year=year if year else "-"))
            after = desc
            continue
        indent = len(line) - len(line.lstrip())
        if indent >= heading_indent and len(s) < 50 and (SECTION_START.match(s) and _colour(s)
                                                         or (skip_section and skip_section.search(s))):
            section, pending, after = s, None, 0
            continue
        if after:
            after -= 1
            continue
        pending = s
    return _uniq(rows)


def b18_luge_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """907 La Luge (Cervinia): pages 4-65 (pages 2-3 are the glasses, 66+ the large formats)."""
    lines, on = [], False
    for line in _pdf_lines(raw):
        m = re.fullmatch(r"\s*Pagina\s+(\d+)\s*", line)
        if m:
            n = int(m.group(1))
            on = 4 <= n < 66
            continue
        if on:
            lines.append(line)
    rx = re.compile(rf"(?P<wine>.+?)\s{{2,}}(?P<year>{YEAR}|s\.a\.)\s+(?P<price>[\d.]+,\d{{2}})\s*€")
    return _producer_blocks(venue_id, lines, rx, desc=1)


# ==========================================================================
# 908 Les Neiges d'Antan (Cervinia): 'Wine • Producer • grapes (2020) - € 50,00'.
# Red wines are grouped under producer headings: 'Le Vigne • Barolo (2018) -
# € 160,00'. Several vintages share a line '(2014/2016/2017) - € 130,00 -
# 100,00' (one row per vintage when the counts match); formats listed as
# '0,75 l - 1,5 l' keep the 0.75 l price. Magnums and small formats are left out.
# ==========================================================================
IT_REGIONS = re.compile(r"(?i)^(?:valle d.\s?aosta|piemonte|lombardia|trentino.*|alto adige|friuli.*|veneto|liguria|"
                        r"emilia.*|toscana|umbria|marche|lazio|abruzzo|molise|campania|puglia|basilicata|calabria|"
                        r"sicilia|sardegna|altr[ei].*|francia|esteri|spagna|austria|germania)$")
NEIGES_NOT_PRODUCER = re.compile(r"(?i)metodo|classico|brut|dos[eéè]|dry|uve |vitigni|^\d|france|riserva")


def b18_neiges_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, producer = "?", None
    for line in _pdf_lines(raw):
        s = clean_space(line)
        if not s:
            continue
        m = re.fullmatch(r"(.+?)\s*-\s*(€\s*[\d.,]+(?:\s*-\s*€?\s*[\d.,]+)*)", s)
        if not m:
            if re.match(r"(?i)vini (?!rari)|bollicine|champagne", s) and len(s) < 45 and "•" not in s:
                section, producer = s, None
            elif IT_REGIONS.match(s):
                producer = None
            elif len(s) < 45:
                producer = s
            continue
        body = m.group(1)
        prices = [_p(x) for x in re.findall(r"[\d][\d.,]*", m.group(2))]
        if re.search(r"0,75\s*l", body):
            prices = prices[:1]                                  # one price per format: keep 0.75 l
        if BIG_RX.search(body) and not re.search(r"0,75", body) or re.search(r"0,375|0,50\b|50cl|0,5\b", body):
            continue
        ym = re.search(r"\(([^)]*)\)", body)
        years = YEAR_RX.findall(ym.group(1)) if ym else []
        body = _tidy(re.sub(r"\([^)]*\)", " ", body))
        body = re.sub(r"•?\s*0,75\s*l.*$", "", body).strip(" •")
        parts = [_tidy(x) for x in body.split("•") if _tidy(x)]
        if not parts or _bad(section, body):
            continue
        if producer:
            wine, prod = parts[0], producer
            if len(parts) > 1 and parts[1].lower() not in parts[0].lower() and "," not in parts[1]:
                wine = f"{parts[1]} {parts[0]}"
        else:
            cand = [x for x in parts[1:] if not NEIGES_NOT_PRODUCER.search(x) and not _colour(x)]
            wine, prod = parts[0], (cand[0] if cand else None)
            if re.match(r"(?i)chemin$|billecart|bellavista$|bollinger$", parts[0]) and len(parts) > 1:
                wine, prod = " ".join(parts[1:2]), parts[0]
        wine = _tidy(YEAR_RX.sub(" ", wine))
        if len(years) > 1 and len(prices) == len(years):
            pairs = list(zip(years, prices))
        elif years:
            pairs = [(y, prices[0]) for y in years]
        else:
            pairs = [("-", prices[0] if prices else None)]
        for y, pr in pairs:
            rows.append(_mk(venue_id, section, wine, prod, s, pr, year=y))
    return _uniq(rows)


def b18_roccenere_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """910 Rocce Nere (Cervinia): producer lines, then 'Wine [2015]      405€'; stops at the glasses."""
    lines = []
    for line in _pdf_lines(raw):
        if re.search(r"VINO AL CALICE|GRANDI FORMATI", line):
            break
        if "BOTTLE" in line or "WINE LIST" in line or "WI N E S" in line:
            continue
        toks = line.split()
        if len(toks) > 4 and sum(len(t) <= 2 for t in toks) >= 0.7 * len(toks):
            line = "        " + "".join(toks)                  # 'C a’ V i o l a' -> 'Ca’Viola'
        lines.append(line)
    rx = re.compile(r"(?P<wine>.+?)\s{3,}(?P<price>\d{2,5})€")
    rows = _producer_blocks(venue_id, lines, rx, desc=0)
    for r in rows:
        y = YEAR_RX.search(r.wine)
        r.vintage = int(y.group(0)) if y else None
        r.wine = _tidy(YEAR_RX.sub(" ", r.wine))
    return rows


# ==========================================================================
# 917 Grand Hotel Billia / 918 Brasserie du Casino (Saint-Vincent):
# 'Wine "Label" Producer      54,00 €' with the producer at the end. The
# producer is an 'azienda ...' tail, an upper-case tail ('LES CRÊTES'), a tail
# shared by several lines of the list ('Lo Triolet'), or the words after the
# closing quote. Lines with no producer found are left out (Paolo: about 30
# entries without producer); half bottles too.
# ==========================================================================
PARTICLES_T = {"di", "de", "du", "del", "dal", "della", "dei", "des", "la", "le", "lo", "l", "d", "e", "&", "et", "san",
               "st", "en", "von"}


def _cap_tok(t: str) -> bool:
    return bool(t) and (t[0].isupper() or _k(t) in PARTICLES_T) and not _is_wine_word(t) and not YEAR_RX.fullmatch(t)


TAIL_EXTRA = ("Cave du Mont Blanc", "Cave du Vin Blanc", "Istituto Agricole", "Institut Agricole Régional",
              "Moet & Chandon", "Barons de Rothschild")


def _tail_producer(text: str, known: set[str]) -> tuple[str, str | None]:
    for x in TAIL_EXTRA:
        i = text.lower().find(x.lower())
        if i > 0:
            return _tidy(text[:i] + " " + text[i + len(x):]), text[i:i + len(x)]
    m = re.search(r"(?i)\b(?:az\.?\s*agr\.?|azienda(?:\s+(?:vinicola|agricola))?|cantina|cantine|soc\.?\s*agr\.?)\s+(.+)$", text)
    if m and len(m.group(1).split()) <= 5:
        head = text[:m.start()].strip(" -–")
        if re.fullmatch(r"[A-Z]\w+", head) and not m.group(1)[:1].isupper():
            return m.group(1), head                                  # 'Rostagno azienda agricola 31 lune…' 
        kw = text[m.start():m.start(1)].strip()
        prod = m.group(1) if re.match(r"(?i)az|azienda|soc", kw) else f"{kw} {m.group(1)}"
        return head, prod
    toks = text.split()
    for n in range(min(5, len(toks) - 1), 0, -1):
        if " ".join(_k(t) for t in toks[-n:]) in known:
            return " ".join(toks[:-n]), " ".join(toks[-n:])
    n = 0
    while n < len(toks) - 1 and toks[-1 - n].isupper() and len(re.sub(r"\W", "", toks[-1 - n])) >= 1 \
            and not _is_wine_word(toks[-1 - n]) and not re.fullmatch(r"(?:DOCG?|IGT|AOC|IGP|DOP|VDT|D\.O\.C\.?G?\.?)", toks[-1 - n]):
        n += 1
    while n and _k(toks[-n]) in PARTICLES_T and not toks[-n].isupper():
        n -= 1
    if n and len("".join(toks[-n:])) >= 3:
        k = len(toks) - n                                  # 'Les CRÊTES', 'Cantina CUNEAZ'
        while k > 1 and toks[k - 1][:1].isupper() and len(toks[k - 1]) <= 4 and _cap_tok(toks[k - 1]) \
                and toks[k - 1] in ("Les", "La", "Le", "Lo", "Il", "I", "Di", "De", "Du", "Az.", "Cave"):
            k -= 1
        return " ".join(toks[:k]), " ".join(toks[k:])
    q = max(text.rfind("”"), text.rfind('"'), text.rfind("“"))
    if q > 0:
        tail = text[q + 1:].split()
        if 1 <= len(tail) <= 4 and all(_cap_tok(t) for t in tail) and _cap_tok(tail[0]):
            return text[:q + 1], " ".join(tail)
    return text, None


def _known_tails(texts: list[str]) -> set[str]:
    from collections import Counter
    c = Counter()
    for t in texts:
        toks = t.split()
        for n in range(1, min(5, len(toks) - 1) + 1):
            tail = toks[-n:]
            if _cap_tok(tail[0]) and tail[0][0].isupper() and all(_cap_tok(x) and x[-1] not in "\"”'" for x in tail):
                c[" ".join(_k(x) for x in tail)] += 1
    common = {"rosso", "bianco", "noir", "gris", "blanc", "rouge", "riserva", "superiore", "classico", "brut",
              "morgex et de la salle", "de la salle", "la salle", "salle", "et de la salle"}
    return {k for k, v in c.items() if v >= 2 and k not in common and not (len(k.split()) == 1 and len(k) < 4)}


def _billia(venue_id: str, raw: bytes) -> list[WineRow]:
    items, section, skip = [], "?", False
    for line in _pdf_lines(raw):
        s = clean_space(line)
        m = re.fullmatch(r"(.+?)\s*(?:€\s*(\d+(?:,\d{2})?)|(\d+,\d{2})\s*€)", s)
        if not m:
            if re.match(r"(?i)(?:mezze bottiglie|vini al calice|i nostri distillati|cognac|armagnac|rum|whisky|"
                        r"grappe?)\s*$", s):
                skip = True
            elif SECTION_START.match(s) and len(s) < 45 and (_colour(s) or re.search(r"(?i)dessert|biodinam", s)):
                section = s
                skip = skip and not re.match(r"(?i)vini", s)
            continue
        if skip:
            continue
        items.append((section, m.group(1).strip(), _p(m.group(2) or m.group(3)), s))
    known = _known_tails([t for _, t, _, _ in items])
    rows = []
    for section, text, price, raw_line in items:
        if _bad(section, text) or HALF_RX.search(text) or BIG_RX.search(text):
            continue
        wine, prod = _tail_producer(text, known)
        if not prod:
            continue
        y = YEAR_RX.search(wine)
        wine = _tidy(re.sub(r"\s{2,}", " ", YEAR_RX.sub(" ", wine)))
        rows.append(_mk(venue_id, section, wine, prod, raw_line, price, year=y.group(0) if y else "-"))
    return _uniq(rows)


def b18_billia_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    return _billia(venue_id, raw)


def b18_alpage_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """909 Alpage (Cervinia): producer lines, then 'Wine 2014 (grapes)     €420,00'.
    Stops at the dessert wines (small formats), beer and water; magnums are left out."""
    lines = []
    for line in _pdf_lines(raw):
        if re.match(r"\s*(?:Vini da dessert|Birre)\s*$", line):
            break
        lines.append(line)
    rx = re.compile(r"(?P<wine>.+?)\s{2,}€\s?(?P<price>[\d.]+,\d{2})")
    rows = []
    for r in _producer_blocks(venue_id, lines, rx, desc=0):
        if BIG_RX.search(r.raw) or HALF_RX.search(r.raw):
            continue
        r.wine = _tidy(re.sub(r"\s*\([^)]*\)", " ", r.wine))
        y = YEAR_RX.search(r.wine)
        r.vintage = int(y.group(0)) if y else None
        r.wine = _tidy(re.sub(r"\s{2,}", " ", YEAR_RX.sub(" ", r.wine)))
        rows.append(r)
    return _uniq(rows)


# ==========================================================================
# 1609 Sorì (Cuneo): 96-page list. 'PRODUCER   Town' headings, then
# 'Wine   [2021]   Grapes   13,0%   36,00 €'. Sections are the index entries
# (SPUMANTI ITALIANI ... DOLCI E MEDITAZIONE). '1,5LT' -> magnum.
# ==========================================================================
SORI_SECTIONS = re.compile(r"(?:SPUMANTI|BIANCHI|ROSSI) (?:ITALIANI|FRANCESI|STRANIERI|PIEMONTESI)|ROSATI|"
                           r"DOLCI E MEDITAZIONE")
_LOWER_WORDS = {"di", "de", "del", "della", "dei", "des", "du", "la", "le", "e", "et", "da", "dal", "d'", "von"}


def _title(s: str) -> str:
    out = []
    for i, w in enumerate(s.split()):
        lw = w.lower()
        if i and lw in _LOWER_WORDS:
            out.append(lw)
        elif re.fullmatch(r"(?:[A-Z]\.)+[A-Z]?\.?", w):
            out.append(w)                                         # 'G.B.'
        else:
            out.append(re.sub(r"(^|[-'’.“”\"(])(\w)", lambda m: m.group(1) + m.group(2).upper(), lw))
    return " ".join(out)


def b18_sori_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, producer = "?", None
    rx = re.compile(rf"(?P<wine>.+?)\s{{2,}}(?:(?P<year>{YEAR})\s+)?(?P<grapes>\S.*?)\s+\d{{1,2}}(?:,\d)?\s?%\s+"
                    r"(?P<price>[\d.]+,\d{2})\s*€")
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s:
            continue
        if SORI_SECTIONS.fullmatch(s):
            section, producer = s, None
            continue
        m = rx.fullmatch(s)
        if m:
            wine = m.group("wine").strip()
            fmt = 1500 if re.search(r"(?i)1,5\s*LT|magnum", wine) else None
            if re.search(r"(?i)\b(?:3|5|6)\s*LT\b|0,375|0,5\s*LT|37,5", wine):
                continue
            wine = _tidy(re.sub(r"(?i)\s*1,5\s*LT\b", "", wine))
            if _bad(section, wine) or not producer:
                continue
            rows.append(_mk(venue_id, section, wine, producer, f"{producer} | {s}", _p(m.group("price")),
                            year=m.group("year") or "-", grapes=m.group("grapes").strip(), fmt=fmt))
            continue
        c = _cells(line)
        if len(c) >= 2 and re.fullmatch(r"[A-ZÀ-Ü0-9 '’.&,()/-]{3,}", c[0]) and not re.fullmatch(r"[A-Z ,'-]+", c[1]):
            producer = _title(c[0])
    return _uniq(rows)


def b18_vintriga_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """1607 Vintriga (Castagnole delle Lanze): 'PRODUCER' line, then '“Label” Wine - Grapes     48€'.
    The glasses (first page, 'al calice') are skipped: reading starts at 'bolle italiane'."""
    lines, on = [], False
    for line in _pdf_lines(raw):
        if re.fullmatch(r"\s*bolle italiane\s*", line):
            on = True
        if on:
            if re.fullmatch(r"\s{8,}(?:barbera|barolo|barbaresco|nebbiolo|dolcetto|altri rossi piemontesi)\s*", line):
                line = "          vini rossi"
            lines.append(line)
    rx = re.compile(r"(?P<wine>.+?)\s{2,}(?P<price>\d{2,4})\s?€")
    rows = []
    for r in _producer_blocks(venue_id, lines, rx, desc=0):
        wine, grapes = r.wine, None
        mm = re.search(r"\s*(?:\s-|-\s|–)\s*([^-–“”]+)$", wine)
        if mm and mm.start() > 0:
            wine, grapes = wine[:mm.start()], mm.group(1).strip()
        if BIG_RX.search(r.raw) or HALF_RX.search(r.raw):
            continue
        r.wine, r.grapes = _tidy(wine), grapes
        if r.producer:
            r.producer = _title(r.producer) if r.producer.isupper() else r.producer
        y = YEAR_RX.search(r.wine)
        r.vintage = int(y.group(0)) if y else None
        r.wine = _tidy(YEAR_RX.sub(" ", r.wine))
        rows.append(r)
    return _uniq(rows)


def b18_nordelaia_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """1608 LORTO - Nordelaia (Cremolino): 'Producer Wine   2021   Town - Province   45' with the
    grapes on the next line; producer split by ProducerSplitter. The glasses (first page, up to
    'CALICI DEL GIORNO') are skipped; sections from the centred headings ('I Bianchi di Francia')."""
    rx = re.compile(rf"(?P<text>.+?)\s{{2,}}(?P<year>{YEAR}|S\.\s?A\.?)\s+(?P<place>\S.*?)\s{{2,}}(?P<price>\d{{2,4}})")
    items, section, on = [], "?", False
    for line in _pdf_lines(raw):
        s = line.strip()
        if s.startswith("CALICI DEL GIORNO"):
            on = True
            continue
        if not on or not s:
            continue
        m = rx.fullmatch(s)
        if m:
            items.append((section, m))
            continue
        indent = len(line) - len(line.lstrip())
        if indent >= 20 and len(s) < 80 and (_colour(s) or re.search(r"Champagne|Metodo Classico", s)):
            section = s
    sp = ProducerSplitter([m.group("text") for _, m in items])
    rows = []
    for section, m in items:
        text = m.group("text")
        if _bad(section, text) or BIG_RX.search(text) or HALF_RX.search(text):
            continue
        wine, prod, guessed = sp.split(text)
        rows.append(_mk(venue_id, section, wine, prod, m.group(0), _p(m.group("price")), year=m.group("year"),
                        guessed=guessed))
    return _uniq(rows)


def b18_3k_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """1611 3K (Rivarolo Canavese): 'PRODUCER – Town' lines, then 'Wine   2021   47' (or S. A.).
    The glasses ('AL CALICE', first page) are skipped: reading starts at the first 'BOLLICINE'."""
    lines, on = [], False
    for line in _pdf_lines(raw):
        if re.match(r"\s*BOLLICINE", line):
            on = True
        if on:
            lines.append(line)
    rx = re.compile(rf"(?P<wine>.+?)\s{{2,}}(?:(?P<year>{YEAR}|S\.\s?A\.)\s+)?(?P<price>\d{{2,4}})")
    rows = []
    for r in _producer_blocks(venue_id, lines, rx, desc=0, heading_indent=0):
        if BIG_RX.search(r.raw) or HALF_RX.search(r.raw) or not r.producer:
            continue
        prod = re.split(r"\s*[–-]\s*(?=[A-Z][a-z’'])|\s+–\s*|–", r.producer)[0].strip()
        r.producer = _title(prod) if prod.isupper() else prod
        rows.append(r)
    return _uniq(rows)


def b18_fiocco_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """1638 White - Fiocco di Neve (Limone Piemonte): 'Wine   2021   Producer | Town – CN   45'.
    Page 2 (VINI AL CALICE) is skipped; sections from the centred headings."""
    rx = re.compile(rf"(?P<wine>.+?)\s+(?P<year>{YEAR}|s\.a\.|S\.A\.)\s+(?P<prod>[^|]+?)\s*\|\s*(?P<place>.+?)\s{{2,}}"
                    r"(?P<price>\d{2,4})")
    rows, section, glass = [], "?", False
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s:
            continue
        if "VINI AL CALICE" in s:
            glass = True
            continue
        if re.match(r"Pag \d+\s", s):
            glass = False
            continue
        m = rx.fullmatch(s)
        if m:
            if glass:
                continue
            wine = m.group("wine").strip()
            if _bad(section, wine) or BIG_RX.search(s) or HALF_RX.search(s):
                continue
            for app in ("Barolo", "Barbaresco"):
                if app in section and app.lower() not in wine.lower():
                    wine = f"{app} {wine}"
            rows.append(_mk(venue_id, section, wine, m.group("prod"), s, _p(m.group("price")), year=m.group("year")))
            continue
        indent = len(line) - len(line.lstrip())
        if indent >= 10 and len(s) < 45 and not s.startswith(("MAPPA", "Vini ottenuti")):
            if re.search(r"(?i)barolo|barbaresco|bordeaux|rossi|c[ôo]te d", s):
                section = s if _colour(s) else f"Rossi: {s}"
            elif re.search(r"(?i)riesling|veltliner|bianchi", s):
                section = s if _colour(s) else f"Bianchi: {s}"
            elif _colour(s):
                section = s
    return _uniq(rows)


# ==========================================================================
# 921 Babaiaga (Sauze d'Oulx), Divi page: <h2> sections, <p><b>Wine € 26,00
# [- calice € 8,00]</b><br>Producer [- 2021]</p>. Glass prices are dropped;
# 'Alcohol Free', spirits, beer, amari and soft drinks are skipped.
# ==========================================================================
def b18_babaiaga_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows, section, nonalc = [], "?", False
    for el in soup.find_all(["h2", "h3", "h4", "h5", "p"]):
        if el.name == "h5":
            nonalc = bool(re.search(r"(?i)alcohol free|analcol", el.get_text(" ")))
            continue
        if el.name != "p":
            section, nonalc = clean_space(el.get_text(" ")), False
            continue
        if nonalc:
            continue
        for br in el.find_all("br"):
            br.replace_with("\n")
        parts = [clean_space(x) for x in el.get_text().split("\n") if clean_space(x)]
        if len(parts) < 2:
            continue
        head, prod = parts[0], parts[1]
        m = re.search(r"€\s*(\d+(?:,\d{2})?)", head)
        if not m or re.search(r"(?i)alcohol free|0%|analcol|distillat|grapp|amar|birr|bibit|liquor|whisk|rum\b|gin\b",
                               section + " " + head + " " + prod):
            continue
        wine = _tidy(re.sub(r"(?i)\b0,75\s*l\b", " ", head[:m.start()]))
        if _bad(section, wine) or BIG_RX.search(wine) or HALF_RX.search(head):
            continue
        y = YEAR_RX.search(prod) or YEAR_RX.search(wine)
        prod = _tidy(re.sub(rf"\(.*?\)|[-–]\s*{YEAR}.*$", " ", prod))
        wine = _tidy(YEAR_RX.sub(" ", wine))
        rows.append(_mk(venue_id, section, wine, prod, " | ".join(parts), _p(m.group(1)),
                        year=y.group(0) if y else "-", fmt=750))
    return _uniq(rows)


# ==========================================================================
# 1588 Casa Piemonte / 1589 Carlo Alberto Bistrot (Turin), same Astro site:
# <h3 class="cantina__cat"> categories, <li class="cantina__item"><strong>
# Producer-Wine-"Label"</strong><span class="cantina__price">35</span>.
# ==========================================================================
APPELLATION_START = re.compile(r"(?i)^(?:barolo|barbaresco|barbera|langhe|roero|nebbiolo|dolcetto|alta\s?langa|"
                               r"metodo|monferrato|gattinara|ghemme|erbaluce|timorasso|arneis|dogliani|nizza|ruch)")


def b18_casapiemonte_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for cat in soup.select("h3.cantina__cat"):
        name = clean_space(cat.get_text(" "))
        if re.search(r"(?i)alta\s?langa|bollic|spumant", name):
            section = f"Bollicine {name}"
        elif re.search(r"(?i)arneis|timorasso|bianc", name):
            section = name if "ianc" in name else f"Bianchi {name}"
        else:
            section = name if "ross" in name.lower() else f"Rossi {name}"
        ul = cat.find_next_sibling("ul")
        if not ul:
            continue
        for li in ul.select("li.cantina__item"):
            text = clean_space(li.select_one(".cantina__item-info").get_text(" "))
            pe = li.select_one(".cantina__price")
            price = _p(pe.get_text()) if pe else None
            if _bad(section, text) or BIG_RX.search(text) or HALF_RX.search(text):
                continue
            prod, wine = None, text
            if "-" in text:
                head, rest = text.split("-", 1)
                if not APPELLATION_START.match(head.strip()):
                    prod, wine = head.strip(), rest
            else:
                m = re.search(r"[\"“]|\b(?:Alta\s?langa|Altalanga|Metodo|Monferrato|Langhe|Barolo|Barbaresco|Nebbiolo|Dolcetto|Freisa|Barbera|Gavi)\b",
                              text, re.I)
                if m and m.start() > 0:
                    prod, wine = text[:m.start()].strip(" ,"), text[m.start():]
            wine = _tidy(wine.replace("-", " "))
            for app in ("Barolo", "Barbaresco"):
                if app in section and app.lower() not in wine.lower():
                    wine = f"{app} {wine}"
            y = YEAR_RX.search(wine)
            wine = _tidy(YEAR_RX.sub(" ", wine))
            rows.append(_mk(venue_id, section, wine, prod, text, price, year=y.group(0) if y else "-"))
    return _uniq(rows)


# ==========================================================================
# 1590 Le Ramin-e (Turin): Elementor accordion ('Vini Bianchi' ...) of
# TablePress tables 'Denominazione | Azienda | Anno | Prezzo'. Loose wine
# ('sfuso', 25 / 50 cl) and half bottles are left out.
# ==========================================================================
def b18_ramine_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for item in soup.select("details.e-n-accordion-item"):
        t = item.select_one(".e-n-accordion-item-title-text")
        section = clean_space(t.get_text(" ")) if t else "?"
        for tr in item.select("tbody tr"):
            c = [clean_space(td.get_text(" ")) for td in tr.find_all("td")]
            if len(c) < 4 or not c[0]:
                continue
            wine, prod, year, price = c[0], c[1], c[2], _p(c[3].replace("€", ""))
            if re.search(r"(?i)sfus|\b(?:25|50)\s*cl\b|cl\s*50", wine) or HALF_RX.search(wine) or BIG_RX.search(wine) \
                    or _bad(section, wine):
                continue
            ys = YEAR_RX.findall(year)
            wine = _tidy(re.sub(r"\s*/\s*$", "", YEAR_RX.sub(" ", wine)).replace(" / ", " "))
            rows.append(_mk(venue_id, section, wine, prod or None, " | ".join(c), price,
                            year=ys[0] if len(ys) == 1 else "-"))
    return _uniq(rows)


# ==========================================================================
# 1591 Ristorante Solferino (Turin): <h2> sections, <h4> appellations,
# <li class="voce-menu"><div class="voce-titolo">"Label" PRODUCER - 2020</div>
# ... <div class="voce-prezzo">58,00 €</div>. The producer is the upper-case
# run; half bottles and magnums are left out, as Paolo asks.
# ==========================================================================
def b18_solferino_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows, section, app = [], "?", ""
    for el in soup.find_all(["h2", "h4", "li"]):
        if el.name == "h2":
            section, app = clean_space(el.get_text(" ")), ""
            continue
        if el.name == "h4":
            app = clean_space(el.get_text(" "))
            continue
        if "voce-menu" not in (el.get("class") or []):
            continue
        t, pr = el.select_one(".voce-titolo"), el.select_one(".voce-prezzo")
        d = el.select_one(".voce-descrizione")
        if not t or not pr:
            continue
        title = clean_space(t.get_text(" "))
        if _bad(section, title, app) or BIG_RX.search(title) or HALF_RX.search(title):
            continue
        y = YEAR_RX.search(title)
        body = _tidy(re.sub(rf"\s*[-–]?\s*(?<!\d){YEAR}(?!\d).*$|\(.*?\)", " ", title))
        toks = body.split()
        k = len(toks)
        while k > 0 and (toks[k - 1].isupper() or toks[k - 1].isdigit()
                         or toks[k - 1] in ("&", "e", "di", "de", "del", "dei", "della")) \
                and not re.fullmatch(r"(?:DOCG?|IGT|AOC)", toks[k - 1]) and not re.search(r"[\"“”]|^'|'$", toks[k - 1]):
            k -= 1
        while k < len(toks) and not toks[k].isupper():
            k += 1
        prod = _title(" ".join(toks[k:])) if k < len(toks) else None
        label = " ".join(toks[:k]) if prod else body
        wine = label if not app or app.lower() in label.lower() else f"{re.sub(r'(?i)\s*(?:docg?|igt|doc)$', '', app)} {label}"
        rows.append(_mk(venue_id, section, wine, prod, title, _p(pr.get_text().replace("€", "")),
                        year=y.group(0) if y else "-", grapes=clean_space(d.get_text(" ")) if d else None))
    return _uniq(rows)


# ==========================================================================
# 914 L'Osteria (Aosta), Oxygen page: <div class="DG_sezione"
# data-tipologia="Rossi Valle d'Aosta">, producer <h6>, then items with the
# name (span-991), price (span-1155) and grapes (span-1078). The glass and
# Coravin sections ('... al calice') are skipped.
# ==========================================================================
def b18_losteria_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for sec in soup.select("div.DG_sezione"):
        section = clean_space(sec.get("data-tipologia") or "")
        if not section or GLASS_RX.search(section):
            continue
        producer = None
        for el in sec.find_all(True):
            did = el.get("data-id") or ""
            if el.name == "h6":
                producer = _tidy(re.sub(r"\(bio\)", "", clean_space(el.get_text(" ")))) or None
            elif did == "div_block-857-474":
                n = el.find(attrs={"data-id": "span-991-474"})
                pr = el.find(attrs={"data-id": "span-1155-474"})
                g = el.find(attrs={"data-id": "span-1078-474"})
                if not n:
                    continue
                name = clean_space(n.get_text(" "))
                if not name or _bad(section, name) or BIG_RX.search(name) or HALF_RX.search(name):
                    continue
                y = YEAR_RX.search(name)
                rows.append(_mk(venue_id, section, _tidy(YEAR_RX.sub(" ", name)), producer,
                                f"{producer} | {name} | {pr.get_text() if pr else ''}",
                                _p(pr.get_text()) if pr else None, year=y.group(0) if y else "-",
                                grapes=clean_space(g.get_text(" ")) if g else None))
    return _uniq(rows)


# ==========================================================================
# 915 Cabernet Voltaire (Aosta): WooCommerce shop pages (fetcher woo_loop,
# which follows the 'next' links), titles 'Producer – Wine 2022'; colour from
# the product_cat-vino-rosso / -bianco / ... classes.
# ==========================================================================
def b18_cabernet_woo(venue_id: str, raw: bytes) -> list[WineRow]:
    import json
    rows = []
    for page in json.loads(raw)["pages"]:
        soup = _soup(page["html"])
        for li in soup.select("li.product"):
            cls = " ".join(li.get("class", []))
            t = li.select_one(".woocommerce-loop-product__title")
            if not t or "outofstock" in cls:
                continue
            title = clean_space(t.get_text(" "))
            section = next((name for key, name in (("vino-rosso", "Vino rosso"), ("vino-bianco", "Vino bianco"),
                                                    ("rosato", "Rosato"), ("orange", "Orange"),
                                                    ("champagne", "Champagne"), ("cremant", "Bollicine"),
                                                    ("metodo-classico", "Bollicine"), ("franciacorta", "Bollicine"))
                            if f"product_cat-{key}" in cls), "?")
            if _bad(title, section) or BIG_RX.search(title) or HALF_RX.search(title):
                continue
            prod, wine = (title.split(" – ", 1) + [""])[:2] if " – " in title else (None, title)
            pe = li.select_one(".price ins .amount, .price .amount")
            y = YEAR_RX.search(wine)
            rows.append(_mk(venue_id, section, _tidy(YEAR_RX.sub(" ", wine)), prod, title,
                            _p(pe.get_text().replace("\xa0", " ").replace("€", "")) if pe else None,
                            year=y.group(0) if y else "-"))
    return _uniq(rows)


# ==========================================================================
# 1592 L'Angolo di Parin (Turin): 'Wine   [2023 | 36 MESI]   Producer
# [Calice € 6]   € 26,00'; grapes / notes on the next lines. Upper-case
# headings (VINI BIANCHI, BAROLO...). Stops at 'Vino sfuso' (loose wine).
# ==========================================================================
def b18_parin_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section = [], "?"
    for line in _pdf_lines(raw):
        s = line.strip()
        if re.match(r"(?i)vino sfuso|birre\b", s):
            break
        m = re.fullmatch(r"(.+?)\s{2,}€\s*(\d+,\d{2})", s)
        if not m:
            if s.isupper() and len(s) < 40 and not re.search(r"\d", s) and "CANTINA DEL PARIN" not in s \
                    and "ECCELLENZA" not in s:
                sub = s.title()
                section = sub if _colour(s) or SECTION_START.match(s) else \
                    f"{section.split(':')[0]}: {sub}"
            continue
        body = re.sub(r"(?i)calice\s*€\s*\d+(?:,\d+)?\s*€?", " ", m.group(1))
        c = _cells(body)
        if len(c) < 2:
            continue
        wine, prod = c[0], c[-1]
        yi = next((i for i, x in enumerate(c[1:], 1) if YEAR_RX.fullmatch(x)), None)
        if yi and yi + 1 < len(c):
            prod = c[yi + 1]                                    # 'Wine  2022  Producer  Town'
        elif not yi and len(c) >= 3 and not re.search(r"(?i)\bmesi\b|millesim|^\(", c[1]):
            prod = c[1]                                         # 'Wine  Producer  Town'
        extra = " ".join(c[1:-1])
        y = YEAR_RX.search(extra) or YEAR_RX.search(wine)
        if _bad(section, wine) or BIG_RX.search(s) or HALF_RX.search(s):
            continue
        wine = _tidy(YEAR_RX.sub(" ", wine))
        if re.search(r"(?i)barolo|barbaresco|gattinara", section) and not re.search(r"(?i)barolo|barbaresco|gattinara", wine):
            wine = f"{section.split(':')[-1].strip().split()[0]} {wine}"
        rows.append(_mk(venue_id, section, wine, prod, s, _p(m.group(2)), year=y.group(0) if y else "-"))
    return _uniq(rows)


# ==========================================================================
# 1606 Carlo e Tina (Ameno): the wine on one line ('Gavi di Rovereto “Vigna
# Vecchia”'), then 'Producer [BIO] 2019[, 2020] [Region]     36'. Reading
# runs from 'BOLLICINE Italiane' (after the glasses, alcohol-free drinks,
# beer, off-menu bottles, half bottles and magnums) to 'DISTILLATI'.
# ==========================================================================
def b18_carloetina_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, on, prev = [], "?", False, None
    for line in _pdf_lines(raw):
        s = clean_space(line.replace("\xad", ""))
        if not s:
            continue
        if s.startswith("BOLLICINE Italiane"):
            on = True
        if not on:
            continue
        if s.startswith(("DISTILLATI", "VINI da DESSERT e DIST")):
            break
        if "|" in s and re.match(r"(?:BOLLICINE|VINI)", s):
            section, prev = s.split("|")[0].strip(), None
            continue
        mv = re.fullmatch(rf"({YEAR})\s+(\d{{2,4}})", s)
        if mv and rows and prev is None:                               # another vintage of the wine above
            r0 = rows[-1]
            rows.append(_mk(venue_id, r0.section, r0.wine, r0.producer, f"{r0.raw} | {s}", _p(mv.group(2)),
                            year=mv.group(1), grapes=r0.grapes))
            continue
        m = re.fullmatch(r"(.+?)\s+(\d{2,4})", s)
        if m and not GLASS_RX.search(s) and prev and re.search(rf"{YEAR}|s\.a\.|\bNV\b|BIO|^[A-Z]", m.group(1)):
            head = m.group(1)
            ys = YEAR_RX.findall(head)
            prod = _tidy(re.split(rf"\s*,?\s*(?:\bBIO\b|(?<!\d){YEAR}(?!\d)|s\.a\.|\bNV\b)", head)[0])
            wine, grapes = prev, None
            g = re.search(r"\s+(\d+\s?%.*)$", wine) or re.search(r"(?<=[”\"])\s+([A-Z][\w ]+(?:,\s*[A-Z][\w ]+)+)$", wine)
            if g:
                wine, grapes = _tidy(wine[:g.start()]), g.group(1)
            if not _bad(section, wine) and not BIG_RX.search(wine + " " + head) and not HALF_RX.search(wine + " " + head):
                rows.append(_mk(venue_id, section, wine, prod or None, f"{prev} | {s}", _p(m.group(2)),
                                year=ys[0] if len(ys) == 1 else "-", grapes=grapes))
            prev = None
            continue
        prev = s
    return _uniq(rows)


# ==========================================================================
# 1593 Bugianen (Turin): one PDF with menu, glasses and bottles. Read as raw
# text: 'WINE NAME. 45' then 'Producer. Town. PROV'; bottles run from the
# 'BOLLICINE' heading that follows the food to 'BIRRA'.
# ==========================================================================
def b18_bugianen_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [clean_space(x) for x in _pdf_lines(raw, layout=False) if clean_space(x)]
    start = next((i for i in range(len(lines) - 1) if lines[i] == "BOLLICINE"
                  and re.fullmatch(r".+?\.?\s+\d{2,3}", lines[i + 1]) and int(lines[i + 1].split()[-1]) >= 15), None)
    if start is None:
        return []
    rows, section, i = [], "Bollicine", start + 1
    while i < len(lines):
        s = lines[i]
        if s.startswith("BIRRA"):
            break
        m = re.fullmatch(r"(.+?)\.?\s+(\d{2,3})", s)
        if m and s.isupper() is False and not any(ch.islower() for ch in m.group(1)) or (m and m.group(1).isupper()):
            prod = None
            if i + 1 < len(lines) and not re.fullmatch(r".+?\.?\s+\d{2,3}", lines[i + 1]) and not lines[i + 1].isupper():
                parts = [x.strip() for x in lines[i + 1].split(".") if x.strip()]
                parts = [x for x in parts if not re.fullmatch(r"(?i)az|agricola|az\s*agricola|società agricola", x)]
                prod = re.sub(r"(?i)^(?:az\.?\s*agricola|società agricola|agricola)\s+", "", parts[0]) if parts else None
                i += 1
            wine = _title(m.group(1)).replace("Docg", "DOCG").replace("Doc", "DOC")
            if not _bad(section, wine):
                rows.append(_mk(venue_id, section, wine, prod, f"{s} | {prod}", _p(m.group(2))))
        elif s.isupper():
            section = _title(s)
        i += 1
    return _uniq(rows)


# ==========================================================================
# 911 Foyer des Guides (Breuil-Cervinia): one wine per block, columns at
# fixed x — wine (x<290, grapes on the line below), producer (298-390,
# with 'Q' icons), vintage (~394), format (~427) and price (>480). Read
# with word positions; a price line with no wine name is a further vintage
# of the wine above. Only 75 cl bottles; the Coravin, glasses, cider/beer
# and small-format pages (1-7) are skipped.
# ==========================================================================
def b18_foyer_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    from .region_n26_north import _pdf_words
    rows: list[WineRow] = []
    kind = "?"
    for pi, words in enumerate(_pdf_words(raw)):
        if pi < 7:
            continue
        words = [w for w in words if w[3] != "Q"]
        heads = [w for w in words if w[1] < 75]
        title = clean_space(" ".join(w[3] for w in sorted(heads, key=lambda w: w[0]))) or "?"
        km = re.search(r"(?i)champagne|spumanti|bianchi|orange|rossi|dessert", title)
        if km:
            kind = "Dolci" if km.group(0).lower() == "dessert" else km.group(0).title()
        title = kind
        if re.search(r"(?i)distill|grappa|liquor", title):
            continue
        prices = sorted([w for w in words if w[0] > 480 and re.fullmatch(r"\d{2,4}", w[3])], key=lambda w: w[1])
        prev = None
        for pw in prices:
            py = pw[1]
            near = lambda a, b, lo, hi: sorted([w for w in words if a <= w[0] < b and lo <= w[1] - py <= hi], key=lambda w: (round(w[1]), w[0]))
            wine = clean_space(" ".join(w[3] for w in near(0, 290, -2.5, 2.5)))
            prod = clean_space(" ".join(w[3] for w in near(296, 390, -3, 3)))
            yr = " ".join(w[3] for w in near(390, 422, -1, 4))
            fm = " ".join(w[3] for w in near(422, 480, -1, 4))
            if not wine and prev:
                wine, prod = prev
            if not wine:
                continue
            region = [w for w in words if w[0] < 60 and 0 < py - w[1] < 400 and w[1] > 75]
            sub = None
            for w in sorted(region, key=lambda w: -w[1]):
                line = clean_space(" ".join(x[3] for x in words if abs(x[1] - w[1]) < 2 and x[0] < 290))
                if line.isupper() and not any(abs(p[1] - w[1]) < 3 for p in prices):
                    sub = line
                    break
            prev = (wine, prod)
            section = f"{title}: {sub.title()}" if sub else title
            if not re.search(r"\b75\b", fm) or _bad(section, wine):
                continue
            y = YEAR_RX.search(yr)
            rows.append(_mk(venue_id, section, wine, prod.replace("- ", "-") or None, f"{wine} | {prod} | {yr} | {fm} | {pw[3]}",
                            _p(pw[3]), year=y.group(0) if y else "-"))
    return _uniq(rows)


REGION_IMPORTERS = {
    "b18_svizzero_pdf": b18_svizzero_pdf,
    "b18_sciatore_pdf": b18_sciatore_pdf,
    "b18_lagrange_pdf": b18_lagrange_pdf,
    "b18_ihgusto_pdf": b18_ihgusto_pdf,
    "b18_luge_pdf": b18_luge_pdf,
    "b18_neiges_pdf": b18_neiges_pdf,
    "b18_roccenere_pdf": b18_roccenere_pdf,
    "b18_billia_pdf": b18_billia_pdf,
    "b18_alpage_pdf": b18_alpage_pdf,
    "b18_sori_pdf": b18_sori_pdf,
    "b18_vintriga_pdf": b18_vintriga_pdf,
    "b18_nordelaia_pdf": b18_nordelaia_pdf,
    "b18_3k_pdf": b18_3k_pdf,
    "b18_fiocco_pdf": b18_fiocco_pdf,
    "b18_babaiaga_html": b18_babaiaga_html,
    "b18_casapiemonte_html": b18_casapiemonte_html,
    "b18_ramine_html": b18_ramine_html,
    "b18_solferino_html": b18_solferino_html,
    "b18_losteria_html": b18_losteria_html,
    "b18_cabernet_woo": b18_cabernet_woo,
    "b18_parin_pdf": b18_parin_pdf,
    "b18_carloetina_pdf": b18_carloetina_pdf,
    "b18_bugianen_pdf": b18_bugianen_pdf,
    "b18_foyer_pdf": b18_foyer_pdf,
}
REGION_FETCHERS: dict = {}
