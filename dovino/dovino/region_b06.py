"""Importers for batch 06 of Paolo's list of December 2026: Paris (and Neuilly).

Sources are in sources_b06.json (ids ``n<census>_<slug>``). Every importer has
the usual signature ``fn(venue_id, raw) -> list[WineRow]`` and is registered in
``REGION_IMPORTERS`` under a ``b06_`` name. French lists: by-the-glass
(« au verre », « verre », 12/14 cl), carafes/pichets, magnums and larger
formats, half bottles, spirits, beer, cocktails and soft drinks are left out
as Paolo asks for each venue; ``section`` keeps the list's own colour
heading (Rouges / Blancs / Rosés / Champagne…), which drives the type filter.
"""
from __future__ import annotations

import csv
import html as _html
import io
import json
import re

from .model import WineRow
from .region_extra import _mk, _tidy, _price, _pages, _pdf_lines, _split_columns, _last_sep, _first_sep
from .shops import _soup, _pdf_text, _pdf_pages, pages_fetch, _pages as _html_pages
from .textutil import clean_space, find_vintage

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<!\d){YEAR}(?!\d)")
FR_GLASS = re.compile(r"au verre|\bverres?\b|by the glass|\bglass\b|\b1[0-5]\s*cl\b|coravin|\bcalices?\b", re.I)
FR_SKIP = re.compile(r"cocktail|bi[eè]res?\b|beers?\b|spirit|digestif|ap[ée]ritif|alcools?\b|eaux?[- ]de[- ]vie|whisk|"
                     r"\bgin\b|\brhums?\b|vodka|cognac|armagnac|calvados|liqueur|soft|sans alcool|non.?alcool|"
                     r"alcohol.?free|jus\b|juice|caf[ée]s?\b|coffee|th[ée]s?\b|\btea\b|eaux?\b|water|sod?as?\b|"
                     r"sak[ée]|cidres?\b|ciders?\b|infos? pratiques|boissons chaudes|mocktail|kombucha|limonade", re.I)
BIG_FMT = re.compile(r"magnum|j[ée]roboam|r[ée]hoboam|mathusalem|balthazar|nabuchodonosor|\b1[.,]5\s*l|\b150\s*cl|\b3\s*l\b|"
                     r"\b300\s*cl", re.I)
HALF_FMT = re.compile(r"\b37[.,]?5\s*cl\b|\b0?[.,]375\b|demi.?bouteille|half.?bottle|\b50\s*cl\b|\b35\s*cl\b", re.I)


def _no_year(s: str) -> str:
    return _tidy(re.sub(r"\s{2,}", " ", YEAR_RX.sub(" ", s or "")))


def _colour(*texts: str) -> str | None:
    """French/English colour word -> canonical section."""
    t = " ".join(x for x in texts if x).lower()
    for rx, name in [(r"champagne|bulles|effervesc|p[ée]tillant|cr[ée]mant|sparkling|mousseux", "Champagne & bulles"),
                     (r"liquoreux|moelleux|doux|sweet|dessert|vins? mut[ée]s?", "Liquoreux (sweet)"),
                     (r"ros[ée]s?\b", "Rosés"), (r"rouges?\b|\breds?\b", "Rouges"),
                     (r"blancs?\b|whites?\b", "Blancs"), (r"orange|mac[ée]ration", "Orange")]:
        if re.search(rx, t):
            return name
    return None


# ==========================================================================
# menuonline.fr: headings h2/h3/h4, then <section class="Plat">: .nom, .millesime,
# .mention, .prix (one per column header), .commentaire, .couleurvin
# ==========================================================================
COULEUR = {"vinbulles": "Champagne & bulles", "vinblanc": "Blancs", "vinrouge": "Rouges", "vinrose": "Rosés",
           "vinliquoreux": "Liquoreux (sweet)", "vinmoelleux": "Liquoreux (sweet)", "vinorange": "Orange"}
BDX_APP = re.compile(r"pessac|l[ée]ognan|pomerol|saint.?[ée]milion|saint.?julien|saint.?est[èe]phe|pauillac|margaux|"
                     r"m[ée]doc|graves|sauternes|barsac|listrac|moulis|fronsac|lalande|castillon|grand cru class|"
                     r"^bordeaux|c[ôo]tes de bourg|blaye|entre.deux.mers|\(2nd vin\)", re.I)
PROV_APP = re.compile(r"\b(?:AOP|AOC)\b|c[ôo]tes de provence|coteaux d", re.I)
CHAMP_WORD = re.compile(r"\s+(?=(?:Brut|Extra|Ultra|Blanc|Ros[ée]|Comtes|Pr[ée]lude|Sp[ée]ciale|Collection|Grande?|Cuv[ée]e|R\b|\"|"
                        r"Millésim|Vintage|Réserve|Reserve|Nature|Premier|1er)\b)", re.I)


def _champ_house(name: str) -> str | None:
    """'Taittinger Brut Réserve' -> 'Taittinger'; 'Dom Pérignon' -> 'Dom Pérignon'."""
    head = CHAMP_WORD.split(name, maxsplit=1)[0].strip(' "')
    return head or None


APP_RX = re.compile(r"^(?:AOP|AOC|IGP|DOCG?|AOC/DOC|Vin de France|VdF)\b", re.I)


def _menuonline_items(raw: bytes):
    """Yield (h2, h3, h4, dict(nom, mill, mention, comm, prices, colour)) in page order."""
    s = _soup(raw)
    h2 = h3 = h4 = ""
    for el in s.select("h2, h3, h4, section.Plat"):
        if el.name in ("h2", "h3", "h4"):
            t = clean_space(el.get_text(" ")).rstrip(" —-")
            if el.name == "h2":
                h2, h3, h4 = t, "", ""
            elif el.name == "h3":
                h3, h4 = t, ""
            else:
                h4 = t
            continue
        g = lambda sel: clean_space(el.select_one(sel).get_text(" ")) if el.select_one(sel) else ""
        col = el.select_one(".couleurvin")
        colour = next((v for k, v in COULEUR.items() if col and k in (col.get("class") or [])), None)
        prices = [p for p in (_price(x.get_text().replace("\xa0", "").replace(" ", "")) for x in el.select(".prix")) if p]
        yield h2, h3, h4, {"nom": g(".nom"), "mill": g(".millesime"), "mention": g(".mention"),
                           "comm": g(".commentaire"), "prices": prices, "colour": colour}


def _mo_skip(ctx: str, it: dict) -> bool:
    allt = " ".join([ctx, it["nom"], it["mention"], it["comm"]])
    return (not it["prices"] or bool(FR_GLASS.search(ctx) or FR_SKIP.search(ctx) or BIG_FMT.search(allt)
            or HALF_FMT.search(" ".join([it["nom"], it["mention"], it["comm"]])) or FR_SKIP.search(it["nom"])))


def _mo_section(ctx: str, it: dict) -> str:
    c = _colour(ctx)
    if re.search(r"liquoreux|moelleux|\bdoux\b", it["mention"] + " " + it["comm"], re.I):
        return "Liquoreux (sweet)"
    if c == "Champagne & bulles":
        return c
    return it["colour"] or c or "?"


def _mo_year(it: dict) -> str:
    m = YEAR_RX.search(it["nom"] + " " + it["comm"])
    return it["mill"] or (m.group(0) if m else "-")


def b06_menuonline_halle(venue_id: str, raw: bytes) -> list[WineRow]:
    """Halle aux Grains (menuonline.fr): the h4 above a wine names the maker («par X à Y», «Domaine X»,
    «cueillis et vinifiés au Château Palmer à …»); without an h4 (Champagnes) .nom is the house and
    .commentaire the cuvée. «grains de …» names are the house wines: wine = appellation + grapes."""
    rows = []
    for h2, h3, h4, it in _menuonline_items(raw):
        ctx = " / ".join(x for x in (h2, h3) if x)
        if _mo_skip(ctx + " / " + h4, it):
            continue
        nom, comm = _no_year(it["nom"]).replace("‘’", "").replace("...", "").strip(), _no_year(it["comm"])
        if h4:
            prod = re.sub(r"^(?:par|cueillis par)\s+(?:le |la |les )?", "", h4, flags=re.I)
            prod = re.sub(r"^cueillis et vinifi[ée]s (?:au|à|a) ", "", prod, flags=re.I)
            prod = re.sub(r"\s+(?:à|au cœur du|au coeur du|en)\s+.*$", "", prod)
            prod = re.sub(r"^famille\s+", "Famille ", prod, flags=re.I)
            if nom.lower().startswith("grains"):
                wine = _tidy(f"{re.sub(APP_RX, '', comm).strip() or comm} ({nom})") if comm else nom
            else:
                wine = nom if not comm or APP_RX.search(comm) or re.search(r"grand cru|vendanges|ans\b", comm, re.I) is None \
                    else f"{nom} {comm}"
                if comm and re.search(r"grand cru|vendanges tardives|\d+ ans", comm, re.I):
                    wine = f"{nom} {comm}"
        else:
            prod, wine = nom, comm or nom
        rows.append(_mk(venue_id, _mo_section(ctx, it), wine, _tidy(prod), " | ".join(
            [ctx, h4, it["nom"], it["mill"], it["mention"], it["comm"], str(it["prices"][0])]),
            it["prices"][0], year=_mo_year(it), region=h3 or None))
    return rows


def b06_menuonline_dome(venue_id: str, raw: bytes) -> list[WineRow]:
    """Le Dôme (menuonline.fr): .nom = wine, .commentaire = producer; Bordeaux lines are «Château X» with
    the appellation in .commentaire; Champagnes name the house in .nom. First price = 75 cl column."""
    rows = []
    for h2, h3, h4, it in _menuonline_items(raw):
        ctx = " / ".join(x for x in (h2, h3) if x)
        if _mo_skip(ctx, it) or not re.search(r"vins?|champagne", h3 or h2, re.I):
            continue
        nom = _no_year(re.sub(r"\((?:les )?1/2[^)]*\)", "", it["nom"]))
        comm = _no_year(it["comm"])
        if comm and (BDX_APP.search(comm) or PROV_APP.search(comm)) and not re.match(r"(?i)dom", comm):
            wine, prod, region = f"{nom}, {re.sub(r'\s*\(2nd vin\)', '', comm)}", nom, comm
        else:
            wine, prod, region = nom, (comm.rstrip(",") or None), h4 or None
            if _mo_section(ctx, it) == "Champagne & bulles":
                prod = _champ_house(nom)
        rows.append(_mk(venue_id, _mo_section(ctx, it), wine, prod, " | ".join(
            [ctx, h4, it["nom"], it["mill"], it["mention"], it["comm"], str(it["prices"][0])]),
            it["prices"][0], year=_mo_year(it), region=region))
    return rows


# ==========================================================================
# Shared PDF line engine: headings, priced lines, wrapped lines
# ==========================================================================
END_PRICE = re.compile(r"(?:\s{2,}|\s*\.{3,}\s*|\s+(?=\d+(?:[.,]\d{1,2})?\s*€))(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:€|eur)?\s*$", re.I)


def _is_heading(t: str) -> bool:
    letters = [c for c in t if c.isalpha()]
    return bool(letters) and len(t) < 70 and sum(c.isupper() for c in letters) >= 0.8 * len(letters) \
        and not re.search(r"\d{3}", t)


def _events(lines: list[str], wrap: str = "after", price_rx: re.Pattern = END_PRICE, drop: str | None = None):
    """Turn text lines into ('head', text) and ('item', text, price) events.

    wrap="after": an unpriced, non-heading line right after an item continues it («…", 97» / «2022»);
    wrap="before": unpriced lines are kept and prefixed to the next priced line."""
    ev: list = []
    pending = ""
    last_item = False
    for raw in lines:
        t = clean_space(raw)
        if drop and re.search(drop, t):
            continue
        if not t:
            last_item = False if wrap == "before" else last_item
            continue
        m = price_rx.search(raw)
        if m and not _is_heading(raw[:m.start()].strip() or "X"):
            text = clean_space(raw[:m.start()])
            if wrap == "before" and pending:
                text, pending = clean_space(pending + " " + text), ""
            ev.append(["item", text, _price(m.group(1)), raw])
            last_item = True
            continue
        if _is_heading(t) and not re.fullmatch(r"\d{4}|N\.?M\.?", t):
            ev.append(["head", t])
            pending, last_item = "", False
            continue
        if re.fullmatch(r"\d{1,3}", t):          # page number
            continue
        if wrap == "after" and last_item:
            ev[-1][1] = clean_space(ev[-1][1] + " " + t)
            ev[-1][3] += " " + t
            last_item = False
        elif wrap == "before":
            pending = clean_space(pending + " " + t)
        else:
            ev.append(["text", t])
    return ev


def _split_app_prod(text: str):
    """'Appellation - Producer, "Cuvée", 2021' -> (appellation, producer, cuvée, rest)."""
    a, rest = _first_sep(text, (" - ", " – ", " — "))
    if a is None:
        a, rest = None, text
    m = re.match(r"([^,“\"«”]+?)\s*(?:,|(?=[“\"«]))\s*(.*)$", rest)
    prod, tail = (m.group(1), m.group(2)) if m else (rest, "")
    return a, _tidy(prod), tail


def _quoted(s: str) -> str:
    m = re.search(r"[“\"«”']\s*([^“\"«»”]+?)\s*[”\"»“']", s)
    return clean_space(m.group(1)) if m else ""


# ==========================================================================
# Maggie (Hôtel Rochechouart): «Appellation - Producer, "Cuvée", 2021   97»
# ==========================================================================
def b06_maggie_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Glasses and the «grands formats» pages are skipped; the rosé pages keep «- Bouteille» lines only."""
    rows = []
    sec = region = None
    block = sub = True                      # block: page group skipped; sub: sub-list skipped
    for e in _events(_pdf_lines(raw)):
        if e[0] == "head":
            h = e[1]
            if re.search(r"SOMMAIRE|LES VERRES|GRANDS FORMATS|F[ÊE]TE CONTINUE|RHUM|WHISK", h):
                block = True
            elif "VIE EN ROSE" in h:
                block, sub, sec, region = False, False, "Rosés", None
            elif "BOUTEILLES" in h:
                block = False
            elif "SANS ALCOOL" in h:
                sub = True
            elif re.search(r"CHAMPAGNE|BULLES", h) and sec != "Rosés":
                sec, sub, region = "Champagne & bulles", False, "Champagne"
            elif "ORANGE" in h:
                sec, sub = "Orange", False
            elif re.fullmatch(r"(?i)doux", h):
                sec, sub = "Liquoreux (sweet)", False
            elif re.fullmatch(r"ROUGES?|BLANCS?|ROS[ÉE]S?", h):
                sec, sub = _colour(h), False
            elif sec != "Rosés" or block:
                region, sub = h.title(), False
            continue
        if e[0] == "text" and re.fullmatch(r"(?i)doux", e[1]):
            sec = "Liquoreux (sweet)"
        if e[0] != "item" or block or sub or not sec:
            continue
        text, price = e[1], e[2]
        if BIG_FMT.search(text) or HALF_FMT.search(text) or re.search(r"\b62 ?cl\b", text, re.I):
            continue
        text = re.sub(r"\s*-\s*Bouteille\s*$", "", text)
        a, prod, tail = _split_app_prod(text)
        cuvee = _quoted(tail) or _quoted(text if a is None else "")
        grape = ""
        if a is None or re.match(r"^\s*\S+(?:\s+\S+){0,3}\s+[-–]\s+[“\"«]", text):   # «Krug - “Grande cuvée”»
            prod, cuvee = _first_sep(text, (" - ", " – "))
            prod = prod or text
            cuvee = _no_year(re.sub(r"[“\"”«»]", "", cuvee or "")).strip(", ")
            wine = _tidy(f"Champagne {cuvee}") if sec == "Champagne & bulles" else cuvee
        else:
            wine = _tidy(" ".join(x for x in (a, cuvee) if x))
        m = YEAR_RX.search(text)
        rows.append(_mk(venue_id, sec, _no_year(wine).replace(" ,", ","), _no_year(prod), e[3], price,
                        year=m.group(0) if m else "-", region=region))
    return rows


# ==========================================================================
# Chez Monsieur: two-line columns «year  appellation  producer  price» / «region  cuvée  grapes»
# ==========================================================================
def _fields(line: str) -> list[tuple[int, str]]:
    return [(m.start(), m.group(0).strip()) for m in re.finditer(r"\S+(?: \S+)*", line)]


def b06_chez_monsieur_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [re.sub(r"[🌱*]", " ", l) for l in _pdf_lines(raw)]
    lines = [l for l in lines if l.strip() and l.strip() != "er"]
    rows = []
    sec = None
    started = False
    item_rx = re.compile(r"^(?P<v>(?:19|20)\d{2}|N\.M\.|N°\s?\d+)\s{2,}(?P<body>.+?)\s{2,}(?P<p>\d[\d ]*\d|\d)\s*€\s*$")
    for i, l in enumerate(lines):
        t = l.strip()
        m = item_rx.match(l)
        if not m:
            if t == "LES BULLES":
                started, sec = True, "Champagne & bulles"
            elif started and re.fullmatch(r"EN (ROUGE|BLANC|ROS[ÉE])|LES ROS[ÉE]S|LA CHAMPAGNE|LES MOELLEUX", t):
                sec = "Liquoreux (sweet)" if "MOELLEUX" in t else "Champagne & bulles" if "CHAMPAGNE" in t \
                    else _colour(t.replace("EN ", "") + "s")
            continue
        if not started or not sec:
            continue
        f = _fields(l)
        app_col = f[1][0]
        body = [x for x in f[1:-1]]
        if len(body) < 2:
            continue
        app, prod = body[0][1], body[-1][1]
        nxt = _fields(lines[i + 1]) if i + 1 < len(lines) and not item_rx.match(lines[i + 1]) else []
        cuvee = next((x for c, x in nxt if abs(c - app_col) <= 3), "")
        region = next((x for c, x in nxt if c < app_col - 3), "")
        if sec == "Champagne & bulles" and region.startswith("Champagne"):
            wine = f"{region} {app}" if not cuvee else f"{region} {cuvee} {app}"
            region = "Champagne"
        else:
            wine = f"{app} {cuvee}".strip()
        v = m.group("v")
        rows.append(_mk(venue_id, sec, _no_year(wine), prod, l + " / " + (lines[i + 1] if nxt else ""),
                        float(m.group("p").replace(" ", "")), year=v if YEAR_RX.fullmatch(v) else "-",
                        region=region or None))
    return rows


# ==========================================================================
# La Cave de Villiers (caviste): one page per colour/region, «Wine "Cuvée" 2023, Producer   21,95 €  notes»
# ==========================================================================
def b06_cave_villiers_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    price_rx = re.compile(r"^(?P<body>.+?)\s{2,}(?P<p>\d{1,4},\d{2})\s*€?(?:\s|$)")
    for page in _pages(raw):
        lines = [l for l in page if l.strip()]
        if not lines:
            continue
        title = clean_space(lines[0])
        if re.search(r"RHUM|WHISK|COGNAC|PORTO|BI[EÈ]RE|Horaires", title):
            break
        sec = "Champagne & bulles" if re.search(r"CHAMPAGNE|BULLES", title) else _colour(title.split("(")[0])
        bdx = title.startswith("BORDEAUX")
        skip = False
        for l in lines[1:]:
            t = clean_space(l)
            if re.search(r"(?i)magnums?\s*:|^MAGNUMS$", t):
                skip = True
                continue
            if re.fullmatch(r"(?i)moelleux\s*:", t):
                skip, sec = False, "Liquoreux (sweet)"
                continue
            if re.fullmatch(r"(?:[A-Z][A-Z &'-]+)", t) and len(t) > 4:     # «RHONE NORD», «AUTRES SUD OUEST»
                skip = False
                continue
            if re.match(r"(?i)(cognac|porto|rhum|whisk|bi[eè]re|cidre)\b", t):
                skip = True
                continue
            m = price_rx.match(l.strip())
            if skip or not m:
                continue
            body = clean_space(m.group("body"))
            if BIG_FMT.search(body) or re.search(r"(?i)\bmag\b|150 ?cl", body) or HALF_FMT.search(body):
                continue
            row_sec = "Liquoreux (sweet)" if re.search(r"(?i)liquoreux|moelleux", body) else sec
            if re.search(r"(?i)\(vin rouge\)", body):
                row_sec = "Rouges"
            body = re.sub(r"\s*\((?:liquoreux|vin rouge|vin blanc|sec)\)", "", body, flags=re.I)
            ym = re.search(rf"\s*,?\s*(?<!\d)({YEAR})(?:/(?:\d{{2}}|\d{{4}}))?(?!\d)\s*,?\s*", body)
            if ym:
                left, right = body[:ym.start()], body[ym.end():]
                year = ym.group(1)
            else:
                left, _, right = body.rpartition(",") if "," in body else (body, "", "")
                year = "-"
            left, right = _tidy(left), _tidy(right)
            if row_sec == "Champagne & bulles" and not re.match(r"(?i)cr[ée]mant|montlouis|vouvray|fran[çc]ois", body):
                prod, rest = re.split(r'\s*[",]\s*', left, maxsplit=1) + [""] if not re.search(r'[",]', left) else \
                    re.split(r'\s*[",]\s*', left, maxsplit=1)[:2]
                wine, prod = _tidy("Champagne " + rest.replace('"', "") + " " + right), prod
                wine = re.sub(r",\s*(?:\d|base).*$", "", wine)
            elif bdx and right and not re.search(r'"', left):
                wine, prod = f"{left}, {right}", left
            else:
                wine, prod = left, right or None
                if not right and "," in left:
                    wine, prod = _last_sep(left, (", ",))
            wine = _fr_wine(wine)
            prod = re.sub(r"^\([^)]*\),?\s*", "", prod or "") or None
            rows.append(_mk(venue_id, row_sec or "?", wine, prod, l.strip()[:200], _price(m.group("p")),
                            year=year, region=title.title()))
    return rows


# ==========================================================================
# Pierre Sang on Gambey: no prices (house choice); «2020   AOC X, "Cuvée", Domaine Y» + grapes line
# ==========================================================================
PROD_START = re.compile(r"(?:,\s*|\s+|^)(?=(?:Domaine|Dom\.|Maison|Ch[âa]teau|Ch\.|Famille|Bodega|"
                        r"Weingut|Castello|Tenuta|Labruy[èe]re)\b)|,\s*(?=(?:Clos|Mas|Jean-Claude|Cave)\b)")


def b06_pierre_sang_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _pdf_lines(raw)
    rows = []
    sec = None
    house = None
    coeur = False
    item_rx = re.compile(r"^\s{0,3}(?P<v>(?:19|20)\d{2}|NV)\s{2,}(?P<b>\S.*)$")
    for i, l in enumerate(lines):
        t = clean_space(l)
        if not t:
            continue
        m = item_rx.match(l)
        if not m:
            if re.search(r"COUP DE COEUR|GROS FORMAT|AU VERRE|CORAVIN", t, re.I) and _is_heading(t):
                sec, coeur = None, True
            elif re.fullmatch(r"AOC CHAMPAGNE", t):
                sec, coeur = "Champagne & bulles", False
            elif re.match(r"VINS (BLANCS|ROUGES|ROS[ÉE])", t) and not coeur:
                sec = _colour(t)
            elif re.match(r"VINS MOELLEUX", t):
                sec = "Liquoreux (sweet)"
            elif sec == "Champagne & bulles" and re.match(r"^\s{4,}\S.*,\s*\S", l) and not _is_heading(t):
                house = t.split(",")[0].strip()
            continue
        if not sec:
            continue
        body = clean_space(m.group("b"))
        # a wrapped producer ends on the next line («…, Comtesse de» / «2016   Cherisey»)
        if body.endswith(" de") and i + 1 < len(lines):
            continue
        if sec == "Champagne & bulles" and house:
            wine, prod = f"Champagne {body}", house
        else:
            body = APP_PREFIX.sub("", re.sub(r"^(?:AOC|AOP|IGP|DOCG|DOC|IGT)\s*,?\s*", "", body))
            pm = [x for x in PROD_START.finditer(body) if x.start() > 3]
            if pm:
                wine, prod = body[:pm[0].start()], body[pm[0].end():]
            elif "," in body:
                wine, prod = _last_sep(body, (", ",))
            else:
                wine, prod = body, None
            if not prod and re.match(r"Ch[âa]teau", wine):
                prod = re.split(r"\s+-\s+|\s+(?=\d|1er|Premier|Grand Cru)", wine)[0]
        wine = _fr_wine(re.sub(r"\s*-\s*$", "", _tidy(wine)))
        v = m.group("v")
        rows.append(_mk(venue_id, sec, wine, _tidy(prod) if prod else None, t, None,
                        year=v if v != "NV" else "-"))
    return rows


# ==========================================================================
# La Petite Tour: <p class="lpt-ct-h"> headings, <p class="lpt-ct-l"> «2023 Appellation Cuvée Domaine X Brut 95»
# ==========================================================================
PROD_KW = re.compile(r"\s(?=(?:Domaine|Maison|Ch[âa]teau|Clos|Mas|Famille|Dom\.)\s)")
DOSAGE = re.compile(r"\s+(Extra[ -]Brut|Brut Nature|Brut|Demi-sec|Doux|Sec|Pas dos[ée]|Dosage z[ée]ro)$", re.I)


def b06_petite_tour_html(venue_id: str, raw: bytes) -> list[WineRow]:
    s = _soup(raw)
    rows, seen = [], set()
    sec = None
    for p in s.select("p.lpt-ct-h, p.lpt-ct-l"):
        t = clean_space(p.get_text(" "))
        if "lpt-ct-h" in (p.get("class") or []):
            if re.search(r"magnum|150 cl", t, re.I):
                break
            if re.search(r"\b1[25] cl\b", t, re.I):
                sec = None
            elif re.search(r"(?i)champagne|p[ée]tillant|bulles", t):
                sec = "Champagne & bulles"
            elif re.search(r"(?i)dessert", t):
                sec = "Liquoreux (sweet)"
            elif _colour(t):
                sec = _colour(t)
            continue
        m = re.match(r"^(?P<v>(?:19|20)\d{2}|NM)\s+(?P<b>.+?)\s+(?P<p>\d{2,4})$", t)
        if not sec or not m:
            continue
        body = m.group("b")
        dm = DOSAGE.search(body)
        dosage = dm.group(1) if dm else ""
        body = body[:dm.start()] if dm else body
        pm = re.search(r"\s(?=(?:Domaine|Maison)\s)", body) or PROD_KW.search(body)
        wine, prod = (body[:pm.start()], body[pm.end():]) if pm else (body, None)
        if prod and prod.startswith("Domaine ") and re.match(r"(?:Ch[âa]teau|Clos|Maison) ", prod[8:]):
            prod = prod[8:]
        wine = _tidy(f"{wine} {dosage}")
        v = m.group("v")
        key = (wine, prod, v)
        if key in seen:
            continue
        seen.add(key)
        rows.append(_mk(venue_id, sec, wine, prod, t, float(m.group("p")), year=v if v != "NM" else "-"))
    return rows


# ==========================================================================
# Comma lists in any order: «Bernard Defaix, Chablis 1er cru Côte de Lechet» / «Vouvray, Domaine Huet»
# ==========================================================================
APPELLATION = re.compile(
    r"^(?:AOC |AOP |IGP |VDF\b|Vin de France|Vin de pays|Champagne|Cr[ée]mant|Chablis|Petit Chablis|Bourgogne|Aligot[ée]|"
    r"Hautes?[ -]C[ôo]tes|C[ôo]tes?[ -]d[’'e]|C[ôo]tes?[ -]du|C[ôo]tes?[ -]de|C[ôo]teaux|Coteau|Maranges|Meursault|Puligny|"
    r"Chassagne|Saint[ -]|St[ -]|Ste[ -]|Beaune|Pommard|Volnay|Savigny|Pernand|Aloxe|Corton|Ladoix|Chorey|Nuits|Vosne|"
    r"Gevrey|Chambolle|Morey|Fixin|Marsannay|Clos de Vougeot|Clos Vougeot|Echezeaux|Mercurey|Rully|Givry|Montagny|"
    r"Bouzeron|M[âa]con|Pouilly|Viré|Saint-V[ée]ran|Beaujolais|Morgon|Fleurie|Brouilly|Ch[ée]nas|Chiroubles|Juli[ée]nas|"
    r"Moulin|R[ée]gni[ée]|Arbois|L[’']?[ÉE]toile|Ch[âa]teau[ -]Chalon|Jura|Savoie|Bugey|Alsace|Riesling|Gewurz|Pinot|"
    r"Sylvaner|Muscat|Loire|Touraine|Vouvray|Montlouis|Saumur|Chinon|Bourgueil|Anjou|Savenni[èe]res|Muscadet|Sancerre|"
    r"Menetou|Quincy|Reuilly|Cheverny|Cour-Cheverny|Jasni[èe]res|Valen[çc]ay|Crozes|Hermitage|Cornas|Condrieu|"
    r"C[ôo]te[ -]R[ôo]tie|Ch[âa]teauneuf|Gigondas|Vacqueyras|Cairanne|Rasteau|Lirac|Tavel|Ventoux|Luberon|Lub[ée]ron|"
    r"Rh[ôo]ne|Collines|Languedoc|Pic Saint|Faug[èe]res|Minervois|Corbi[èe]res|Fitou|Terrasses|Roussillon|Collioure|"
    r"Banyuls|Maury|Malep[èe]re|Limoux|Cabard[èe]s|Pays d|Gard|H[ée]rault|Alpilles|Bandol|Cassis|Palette|Bellet|"
    r"Provence|Corse|Patrimonio|Ajaccio|Calvi|Ile de Beaut[ée]|Bordeaux|Graves|Pessac|Sauternes|Barsac|M[ée]doc|"
    r"Haut-M[ée]doc|Margaux|Pauillac|Pomerol|Lalande|Fronsac|Canon-Fronsac|Montagne|Moulis|Listrac|Castillon|Blaye|"
    r"Cahors|Gaillac|Madiran|Juran[çc]on|Irouléguy|Iroul[ée]guy|Marcillac|Fronton|Bergerac|Monbazillac|Pacherenc|"
    r"Entraygues|Tursan|Bierzo|Rioja|Ribera|Priorat|Barolo|Barbaresco|Langhe|Chianti|Etna|Toscana|Valpolicella|"
    r"Lambrusco|Douro|Mosel|Wachau|Vin [ée]tranger|Alto Adige|Sicilia|Campania|Coteaux|Vin mousseux|P[ée]t[- ]?Nat|"
    r"Ros[ée]\b|Blanc\b|Rouge\b|Vin Jaune|Macvin|Cerdon|Clairette|Vin doux)", re.I)
GRAPE = re.compile(r"^(?:\d+\s*%\s*)?(?:Chardonnay|Chenin|Sauvignon|Pinot|Gamay|Syrah|Grenache|Merlot|Cabernet|Mourv[èe]dre|"
                   r"Carignan|Cinsault|Viognier|Marsanne|Roussanne|Altesse|Jacqu[èe]re|Mondeuse|Savagnin|Trousseau|"
                   r"Poulsard|Melon|Romorantin|Aligot[ée]|Riesling|Gewurz|Sylvaner|Malbec|C[ôo]t\b|Tannat|Mauzac|"
                   r"Sciacarell|Niellucci|Vermentino|Clairette|Muscat|Chardo|Ugni|Folle|Nebbiolo|Sangiovese|Tempranillo)", re.I)
PRODUCER_HINT = re.compile(r"^(?:Domaine|Dom\.|Ch[âa]teau|Ch\.|Mas |Clos |Maison|Famille|Cave|Cellier|Vignobles?|"
                           r"Les Vins|Bodega|Weingut|Tenuta|Azienda|Cantina|Champagne [A-Z])", re.I)


def _split_comma(text: str) -> tuple[str, str | None]:
    """Comma-separated label in any order -> (wine, producer)."""
    parts = [p.strip() for p in re.split(r",\s*", _no_year(text)) if p.strip()]
    if len(parts) == 1:
        return parts[0], None
    strong = [p for p in parts if re.match(r"(?i)domaine|dom\.|maison|ch[âa]teau (?!chalon)|famille", p)]
    prod = strong[-1] if strong and len(parts) > 1 and not APPELLATION.match(strong[-1]) or strong and \
        not re.match(r"(?i)ch[âa]teau[ -]chalon|ch[âa]teauneuf", strong[-1]) else None
    prod = prod or next((p for p in parts if PRODUCER_HINT.match(p) and not re.match(r"(?i)ch[âa]teau[ -]chalon|ch[âa]teauneuf|clos (?:de )?vougeot", p)), None)
    if prod is None:
        cands = [p for p in parts if not APPELLATION.match(p) and not GRAPE.match(p) and not re.match(r"(?i)cuv[ée]e|[«“\"]", p)]
        if cands and len(parts) >= 2:
            # a person's name: two or three capitalised words, usually first or second
            prod = next((p for p in cands if re.fullmatch(r"(?:[A-ZÉÈ][\w’'.-]+\s?){2,4}(?:&\s[\w ]+)?", p)
                         and not re.match(r"(?:Les|La|Le|L[’']|Clos|Grand|Vieilles|Cuv)", p)), cands[0]
                        if APPELLATION.match(parts[0]) or len(cands) == 1 else None)
    rest = [p for p in parts if p != prod and not GRAPE.match(p)]
    wine = " ".join(re.sub(r"(?i)^cuv[ée]e\s+", "", p) if i else p for i, p in enumerate(rest)) or (prod or text)
    return _tidy(wine), prod


def _section_walk(lines, drop=None):
    """Yield (section, region, text, price, raw) from a «HEADINGS + Name, Name …   45€» list."""
    sec = region = None
    for e in _events(lines, drop=drop):
        if e[0] == "head":
            h = e[1]
            c = _colour(h)
            if re.search(r"CHAMPAGNE|BULLES|P[ÉE]T", h):
                sec, region = "Champagne & bulles", None
            elif c:
                sec = c
            else:
                region = h.title()
            continue
        if e[0] == "item":
            yield sec, region, e[1], e[2], e[3]


def b06_simone_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Simone, le resto: champagne houses as headings, other lines «label, label, label   45€»."""
    rows = []
    house = None
    for sec, region, text, price, rawl in _section_walk(_pdf_lines(raw), drop=r"Coup de coeur|Carte des vins|Simone, le resto"):
        if not sec or re.search(r"(?i)cidre|poir[ée]|bi[eè]re|cocktail", text):
            continue
        m = YEAR_RX.search(text)
        if sec == "Champagne & bulles" and region and region.upper() not in ("CHAMPAGNES",) and \
                not re.search(r"(?i)bulles", region or ""):
            wine, prod = "Champagne " + _no_year(text).replace(",", ""), region.title()
        else:
            wine, prod = _split_comma(text)
        rows.append(_mk(venue_id, sec, wine, prod, rawl, price, year=m.group(0) if m else "-", region=region))
    return rows


# ==========================================================================
# Bonhomme: A4 landscape, two A5 pages side by side; «2023   AOP X « Cuvée »   45» + producer line(s)
# ==========================================================================
def _title_prod(s: str) -> str:
    s = clean_space(re.sub(r"\s+[-–]\s+", "-", s)) if re.search(r"\w\s+[-–]\s+\w", s) and s.isupper() else clean_space(s)
    if s.isupper() or sum(c.isupper() for c in s) > 0.7 * max(1, sum(c.isalpha() for c in s)):
        s = re.sub(r"\b(De|Du|Des|La|Le|Les|Et|D’|D')\b", lambda m: m.group(1).lower(), s.title())
        s = s[0].upper() + s[1:]
    return s


def _label_clean(s: str) -> str:
    s = re.sub(r"\b1\s*er\b", "1er", s)
    s = re.sub(r"(\d)\s+(ème|er)\b", r"\1\2", s)
    s = re.sub(r"«\s*", "«", re.sub(r"\s*»", "»", s))
    s = re.sub(r"\s+-\s+(?=[A-Za-zÉ])", "-", s) if re.search(r"\w - \w", s) and not re.search(r"«", s.split(" - ")[0]) else s
    s = re.sub(r"^[A-ZÉÈÔÂ' &]{3,}\s*[–-]\s*", "", s)           # «LOIRE – …» region prefix
    s = APP_PREFIX.sub("", s)
    s = re.sub(r"^VDF\b", "Vin de France", s)
    return _tidy(s.replace("«", "«").replace(" «", " «"))


def _two_up(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    item_rx = re.compile(r"^\s*(?P<v>(?:19|20)\d{2}|NM)\s{2,}(?P<b>\S.*?)(?:\s{2,}(?P<p>\d[\d ]*?)(?:\s+(?:\d+|-))?)?\s*$")
    for pg in range(1, _pdf_pages(raw) + 1):
        for x in (0, 421):
            lines = _pdf_text(raw, True, pg, pg, (x, 0, 421, 595)).splitlines()
            head = next((clean_space(l) for l in lines if re.match(r"(?i)\s*(?:les|nos|l es) [a-zé]", l)), "").upper()
            head = head.replace("L ES ", "LES ")
            if not re.search(r"LES (?:VINS|BLANCS|ROUGES|ROS)", head) or re.search(r"VERRE|MAGNUM", head):
                continue
            sec = "Champagne & bulles" if "EFFERVESC" in head else "Rosés" if "ROS" in head else _colour(head)
            cur = None
            out = []
            for l in lines:
                m = item_rx.match(l)
                if m:
                    if cur:
                        out.append(cur)
                    cur = {"v": m.group("v"), "b": m.group("b"), "p": m.group("p"), "prod": [], "raw": l.strip()}
                    continue
                t = clean_space(l)
                if not cur or not t:
                    continue
                if re.search(r"BONHOMME|DAME$|Faubourg|RUE CONDORCET", t):
                    out.append(cur)
                    cur = None
                    continue
                pm = re.search(r"\s{2,}(\d[\d ]*?)(?:\s+(?:\d+|-))?\s*$", l)
                if pm and not cur["p"]:
                    cur["p"] = pm.group(1)
                    t = clean_space(l[:pm.start()])
                if t and not re.fullmatch(r"[\d -]+", t):
                    cur["prod"].append(t)
                cur["raw"] += " / " + clean_space(l)
            if cur:
                out.append(cur)
            rows += [r for r in (_bonhomme_row(venue_id, sec, r) for r in out) if r]
    return rows


def b06_bonhomme_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Bonhomme (and Dame, same layout): A4 landscape, two A5 pages side by side; «2023  AOP X « Cuvée »  45»
    then the producer line. Glass and magnum pages, and lines without a 75 cl price, are skipped."""
    return _two_up(venue_id, raw)


def _bonhomme_row(venue_id, sec, r):
    if not r["p"] or BIG_FMT.search(r["b"]) or HALF_FMT.search(r["b"]):
        return None
    label = clean_space(r["b"])
    letters = [c for c in label if c.isalpha()]
    if sum(c.isupper() for c in letters) > 0.8 * max(1, len(letters)):
        label = re.sub(r"\b(Aop|Aoc|Igp|Vdf)\b", lambda m: m.group(1).upper(), _title_prod(re.sub(r"(?i)\b1\s*er\b", "1er", label)))
        label = re.sub(r"\s*[–-]\s*", " – ", label, count=1) if " – " not in label else label
        label = re.sub(r"\s+[–-]\s+", " ", label)
    label = _label_clean(label)
    label = re.sub(r"\b1\s?Er\b", "1er", re.sub(r"(\d)\s*[ÈE]me\b", r"\1ème", label))
    label = re.sub(r"(\w)\s*-\s*(?=[\wÉ])", r"\1-", label).replace("Ch Â Teau", "Châtea")
    rsec = "Orange" if re.search(r"(?i)vin orange", label) else sec
    label = re.sub(r"(?i)\s*-\s*vin orange", "", label)
    prod = re.split(r"\s+–\s*|\s*–\s+", " ".join(r["prod"][:1]))[0]
    prod = re.sub(r"\s+-\s+", "-", prod)
    extra = ""
    if "," in prod:
        prod, extra = prod.split(",", 1)
    if rsec == "Champagne & bulles" and label.upper().startswith("BRUT") or re.match(r"(?i)(extra )?brut", label):
        label = "Champagne " + label
    return _mk(venue_id, rsec, _no_year(label), _title_prod(prod) or None, r["raw"], float(r["p"].replace(" ", "")),
               year=r["v"] if r["v"] != "NM" else "-")


# ==========================================================================
# Le Mermoz: producer line, then «2023   Appellation, Cuvée   95»; colour as a right-hand page title
# ==========================================================================
def b06_mermoz_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    sec = prod = region = None
    item_rx = re.compile(r"^(?P<v>(?:19|20)\d{2}|NM)\s{2,}(?P<b>\S.*?)\s{2,}(?P<p>\d{2,4})\s*$")
    for l in _pdf_lines(raw):
        t = clean_space(l).replace("ﬀ", "ff")
        if not t or re.search(r"Prix nets|LE MERMOZ|01 45 63", t):
            continue
        m = item_rx.match(l.strip())
        if not m:
            if re.fullmatch(r"Vins (Effervescents|Blancs|Rouges|Ros[ée]s|Orange|Macération)", t):
                sec = "Champagne & bulles" if "Eff" in t else _colour(t) or "Orange"
            elif t == "AUTRES VINS":
                sec = "Liquoreux (sweet)"
            elif re.search(r"BOISSONS CHAUDES|DIGESTIFS|VINS AU VERRE", t):
                sec = None
            elif re.fullmatch(r"Oxydatif", t):
                sec = "Blancs"
            elif _is_heading(t):
                region, prod = t.title(), None
            elif not re.search(r"\d", t) and len(t) < 60 and sec != "Liquoreux (sweet)":
                prod = t
            continue
        if not sec:
            continue
        body = m.group("b")
        if HALF_FMT.search(body) or re.search(r"37[.,]5\s*cl", body) or BIG_FMT.search(body):
            continue
        if prod:
            wine, p = re.sub(r",\s*", " ", body), prod
            if sec == "Champagne & bulles" and region == "Champagne":
                wine = "Champagne " + wine
        else:
            wine, p = _split_comma(body)
        v = m.group("v")
        rows.append(_mk(venue_id, sec, _fr_wine(wine), p, t, float(m.group("p")), year=v if v != "NM" else "-",
                        region=region))
    return rows


# ==========================================================================
# JSON-LD Menu (schema.org MenuSection / MenuItem): Le Richer
# ==========================================================================
def _ld_items(raw: bytes):
    import json
    soup = _soup(raw)
    out = []

    def walk(node, path):
        if isinstance(node, list):
            for x in node:
                walk(x, path)
        elif isinstance(node, dict):
            t = node.get("@type")
            if t in ("Menu", "MenuSection"):
                p = path + ([node.get("name")] if t == "MenuSection" and node.get("name") else [])
                for k in ("hasMenuSection", "hasMenuItem"):
                    walk(node.get(k) or [], p)
            elif t == "MenuItem":
                o = node.get("offers") or {}
                o = o[0] if isinstance(o, list) and o else o
                out.append((path, clean_space(node.get("name") or ""), clean_space(node.get("description") or ""),
                            o.get("price") if isinstance(o, dict) else None))
            else:
                for v in node.values():
                    if isinstance(v, (dict, list)):
                        walk(v, path)

    for sc in soup.select('script[type="application/ld+json"]'):
        try:
            walk(json.loads(sc.string or sc.get_text() or "null"), [])
        except ValueError:
            continue
    return out


def b06_richer_ld(venue_id: str, raw: bytes) -> list[WineRow]:
    """Le Richer: «AOC Ventoux Domaine de Fondrèche Organic 2025»; sections «WHITE WINES (75 cl)» etc.;
    «BY THE GLASS (12 cl)» skipped. Producer from «Domaine/Château/…» or a trailing house name."""
    rows, seen = [], set()
    for path, name, desc, price in _ld_items(raw):
        sec_name = " / ".join(path)
        if not price or FR_GLASS.search(sec_name) or re.search(r"(?i)\bglass\b|12 ?cl", sec_name):
            continue
        sec = "Champagne & bulles" if re.search(r"(?i)champagne|prosecco|sparkling", sec_name) else _colour(sec_name) \
            or ("Orange" if "ORANGE" in sec_name.upper() else "?")
        if BIG_FMT.search(name) or HALF_FMT.search(name):
            continue
        m = YEAR_RX.search(name)
        body = _no_year(re.sub(r"\s+Organic\b", "", name))
        body = re.sub(r"^(?:AOC|AOP|IGP|DOCG?|IGT)\s+", "", body)
        body = re.sub(r"^VDF\b", "Vin de France", body)
        pm = re.search(r"\s(?:-\s)?(?=(?:Domaine|Maison|Ch[âa]teau|Famille|Bodega|Weingut|Tenuta|Cantina|Clos)\s)", body)
        if pm:
            wine, prod = body[:pm.start()], body[pm.end():]
        elif re.search(r"\bCharmetemps$", body):
            wine, prod = body[:-len("Charmetemps")], "Charmetemps"
        elif sec == "Champagne & bulles" and not body.startswith("Prosecco"):
            prod = _champ_house(body)
            wine = "Champagne " + body[len(prod or ""):].strip() if prod and prod != body else body
        else:
            wine, prod = body, None
        prod = re.sub(r"\s*\((?:oxidative wine|organic)\)|\s*/\s*$", "", prod or "") or None
        key = (wine, prod, m.group(0) if m else None)
        if key in seen:
            continue
        seen.add(key)
        rows.append(_mk(venue_id, sec, wine, prod, f"{name} | {desc} | {price} | {sec_name}", float(price),
                        year=m.group(0) if m else "-"))
    return rows


# ==========================================================================
# Gallopin: two columns; «AOC Loire» region lines; «Appellation, Cuvée, Producer, 2023   240»
# ==========================================================================
def b06_gallopin_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    sec = None
    region = None
    for page in _pages(raw):
        for l in _split_columns(page):
            t = clean_space(l)
            if not t:
                continue
            if re.match(r"(?i)les vins au verre|les magnums|.*\(\s*magnum|les cocktails|les mocktails|eaux$", t):
                sec = None
                continue
            m = re.match(r"(?i)les (vins|champagnes)\s*(blancs|rouges|ros[ée]s)?", t)
            if m:
                sec = "Champagne & bulles" if "champagne" in t.lower() else _colour(t) or sec
                continue
            if re.fullmatch(r"(?i)champagnes?", t):
                continue
            pm = re.match(r"^(?P<b>.+?)\s{2,}(?P<p>\d{2,5})\s*$", l.strip())
            if not pm:
                if re.match(r"^(AOC|AOP|IGP|Vin|Les)\b", t) and len(t) < 50:
                    region = t
                continue
            if not sec:
                continue
            body = pm.group("b")
            if BIG_FMT.search(body) or HALF_FMT.search(body):
                continue
            ym = YEAR_RX.search(body)
            body = re.sub(r"\b1 er\b", "1er", re.sub(r"(\d) eme\b", r"\1ème", body))
            if sec == "Champagne & bulles":
                prod = _champ_house(_no_year(body).split(",")[0])
                wine = "Champagne " + _tidy(_no_year(body)[len(prod or ""):].replace(",", " "))
            else:
                wine, prod = _split_comma(body)
                if not prod:
                    parts = [x.strip() for x in _no_year(body).split(",") if x.strip()]
                    if len(parts) >= 2 and re.match(r"(?i)ch[âa]teau|domaine", parts[-1]):
                        wine, prod = " ".join(parts[:-1]), parts[-1]
            rows.append(_mk(venue_id, sec, _fr_wine(wine), prod, t, float(pm.group("p")),
                            year=ym.group(0) if ym else "-", region=region))
    return rows


# ==========================================================================
# «2024 - Appellation « Cuvée » Domaine X     65 €» lists in one or two columns (Chez Julien)
# ==========================================================================
def _kw_split(body: str) -> tuple[str, str | None]:
    """Split «label … Domaine X» / «label, Producer» / «Château X …» into (wine, producer)."""
    body = _tidy(body)
    m = re.search(r"(?:,\s*|\s+)(?=(?:[Dd]omaines?|Dom\.|Maison|Famille|Mas|Bodegas?|Weingut|Tenuta|Cantina)\s)", body)
    if m and m.start() > 2:
        return _tidy(body[:m.start()]), _tidy(body[m.end():])
    if re.match(r"(?i)ch[âa]teau |clos (?!de vougeot)|ch\. ", body):
        name = re.split(r",|\s+(?=[“\"«(]|\d|1er|Grand Cru|Cru )", body)[0]
        return body, _tidy(name)
    m = re.search(r"\s+(?=Ch[âa]teau\s)", body)
    if m:
        return _tidy(body[:m.start()]), _tidy(body[m.end():])
    if "," in body:
        a, b = _last_sep(body, (", ",))
        if b and not APPELLATION.match(b) and not re.search(r"(?i)grand cru|class[ée]|cuv[ée]e", b):
            return a, b
    return body, None


def _split_at_items(page: list[str], item_start: str = r"(?:(?:19|20)\d{2}|N\.?V\.?|NM)\s*-") -> list[str]:
    """Two-column page -> left lines + right lines, cut where right-hand items start (else unchanged)."""
    from collections import Counter
    pos = Counter()
    for l in page:
        for m in re.finditer(r"(?<=\s{3})" + item_start, l):
            if m.start() >= 40:
                pos[m.start()] += 1
    if not pos or pos.most_common(1)[0][1] < 3:
        return page
    at = pos.most_common(1)[0][0]
    left, right = [], []
    for l in page:
        cut = at
        while cut > 0 and cut < len(l) and l[cut - 1] != " ":
            cut -= 1
        if len(l) > at - 4 and l[max(0, at - 4):at].strip() == "":
            left.append(l[:at - 4]); right.append(l[at - 4:])
        else:
            # heading or item crossing the cut: keep where most of its text is
            (left if len(l[:at].strip()) >= len(l[at:].strip()) else right).append(l if len(l[:at].strip()) >= len(l[at:].strip()) else l[at:])
    return left + [""] + right


def b06_year_dash_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    sec = None
    item_rx = re.compile(r"^(?P<v>(?:19|20)\d{2}|N\.?V\.?|NM)\s*-\s*(?P<b>.+?)\s+(?P<p>\d[\d ]{1,5})\s*(?:€|\ufffd)\s*$")
    for page in _pages(raw):
        for l in _split_at_items(page):
            t = clean_space(l)
            if not t:
                continue
            m = item_rx.match(t)
            if not m:
                if re.match(r"(?i)vins? (blancs?|rouges?|ros[ée]s?)\b", t):
                    sec = _colour(t)
                elif re.match(r"(?i)champagnes?$", t):
                    sec = "Champagne & bulles"
                elif re.search(r"(?i)au verre|cocktail|spiritueux|digestif|bi[eè]res?$", t):
                    sec = None
                continue
            body = m.group("b")
            if not sec or BIG_FMT.search(body) or HALF_FMT.search(body) or re.search(r"(?i)\(moelleux\)", body) and False:
                continue
            rsec = "Liquoreux (sweet)" if re.search(r"(?i)moelleux|liquoreux|sauternes", body) else sec
            body = re.sub(r"(?i)\s*\((?:moelleux|bio|biodynamie)\)|\s+bio(?:dyvin)?$", "", body)
            if sec == "Champagne & bulles":
                prod = _champ_house(body.replace("“", "").replace("”", ""))
                wine = "Champagne " + _tidy(body[len(prod or ""):]) if prod else body
            else:
                wine, prod = _kw_split(body)
            v = m.group("v")
            rows.append(_mk(venue_id, rsec, _fr_wine(wine), prod, t, float(m.group("p").replace(" ", "")),
                            year=v if YEAR_RX.fullmatch(v) else "-"))
    return rows


# ==========================================================================
# Column lists «[year]   label   producer   price» (Rooster); glasses above the first «CHAMPAGNE»
# ==========================================================================
def b06_rooster_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    sec = None
    started = False
    for l in _pdf_lines(raw):
        t = clean_space(l)
        if not t:
            continue
        if re.fullmatch(r"CHAMPAGNE", t):
            started, sec = True, "Champagne & bulles"
            continue
        if not started:
            continue
        if re.search(r"CAF[ÉE]S|DIGESTIFS|TH[ÉE]S", t):
            break
        if re.fullmatch(r"VINS (BLANCS|ROUGES|ROS[ÉE]S)", t):
            sec = _colour(t)
            continue
        if sec == "Champagne & bulles" and re.fullmatch(r"BLANC|ROS[ÉE]", t):
            continue
        f = [x for x in re.split(r"\s{2,}", l.strip()) if x]
        if len(f) < 2 or not re.fullmatch(r"\d{2,4}", f[-1]):
            continue
        price = float(f[-1])
        f = f[:-1]
        v = "-"
        m = re.match(r"^((?:19|20)\d{2}|N\.M\.)\s*(.*)$", f[0])
        if m:
            v = m.group(1) if m.group(1)[0] != "N" else "-"
            f = ([m.group(2)] if m.group(2) else []) + f[1:]
        if len(f) < 2:
            continue
        label, prod = " ".join(f[:-1]), f[-1]
        if BIG_FMT.search(label) or HALF_FMT.search(label):
            continue
        label = re.sub(r"[‘’']([^‘’']+)[’']", r"«\1»", label).replace(" - «", " «")
        if sec == "Champagne & bulles":
            label = "Champagne " + label.replace(" - ", " ")
            prod = re.sub(r"^Champagne\s+", "", prod)
        rows.append(_mk(venue_id, sec, _tidy(label), prod, t, price, year=v))
    return rows


# ==========================================================================
# Lazare: A3 sheets, two halves; «label ........ 49» with spaced titles «V ins blancs», «G rands C rus»
# ==========================================================================
DOT_PRICE = re.compile(r"^(?P<b>.+?)\s*\.{4,}\s*(?P<p>\d{1,4}(?:[.,]\d{1,2})?)(?:\s+\d{1,3})?\s*$")


def b06_lazare_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for pg in range(1, _pdf_pages(raw) + 1):
        for x in (0, 421):
            sec = None
            pending = ""
            for l in _pdf_text(raw, True, pg, pg, (x, 0, 421, 1191)).splitlines():
                t = clean_space(l)
                if not t:
                    continue
                tt = re.sub(r"\b([A-Z]) (?=[a-zé])", r"\1", t)          # «V ins blancs» -> «Vins blancs»
                if re.match(r"(?i)vins? (blancs|ros[ée]s|rouges)$", tt):
                    sec = _colour(tt)
                    continue
                if re.match(r"(?i)champagnes$", tt):
                    sec = "Champagne & bulles"
                    continue
                if re.match(r"(?i)(cocktails|ap[ée]ritifs|softs|digestifs|vins au verre|bi[eè]res|boissons)$", tt):
                    sec = None
                    continue
                if re.match(r"(?i)grands crus$|vins de france$", tt):
                    sec = "?"
                    continue
                m = re.match(r"^(BLANCS|ROS[ÉE]S|ROUGES)\b", t)
                if m and sec == "?" or m and sec and sec not in ("Champagne & bulles",) and "75 cl" in t:
                    sec = _colour(m.group(1))
                if t.upper() == "LIQUOREUX" or t.startswith("LIQUOREUX"):
                    sec = None                                    # 37,5 cl only
                    continue
                dm = DOT_PRICE.match(t)
                if not dm:
                    if sec and sec != "?" and not _is_heading(t) and not re.search(r"\d+\s*cl|bouteille|\(", t) and len(t) > 12:
                        pending = t                                   # label wrapped before its dotted line
                    continue
                if not sec or sec == "?":
                    pending = ""
                    continue
                body = clean_space((pending + " " if pending and len(dm.group("b")) < 25 else "") + dm.group("b"))
                pending = ""
                if BIG_FMT.search(body) or HALF_FMT.search(body):
                    continue
                ym = YEAR_RX.search(body)
                body = re.sub(r"\b(?:AOC|AOP)\b\s*", "", _no_year(body)).replace("–", "-")
                body = re.sub(r"\s+-\s*$", "", body)
                if sec == "Champagne & bulles":
                    prod = _champ_house(body)
                    wine = "Champagne " + _tidy(body[len(prod or ""):]) if prod and prod != body else "Champagne " + body
                else:
                    wine, prod = _kw_split(body)
                    if not prod:
                        m2 = re.search(r"\s((?:Famille|Joseph Drouhin|Paul Jaboulet|Bouchard|Maison|William F[èe]vre|"
                                       r"J[- ]M Cazes|Mähler|Nicolas|Alain Moueix|Justin Girardin)\b.*)$", wine)
                        if m2:
                            wine, prod = wine[:m2.start()], m2.group(1)
                rows.append(_mk(venue_id, sec, _fr_wine(wine), prod, t, _price(dm.group("p")),
                                year=ym.group(0) if ym else "-"))
    return rows


# ==========================================================================
# Brass: one title per page («L E S   B L A NCS»), two columns, «Label, 2023 Producer   49» + tasting notes
# ==========================================================================
def b06_brass_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for pg in range(1, _pdf_pages(raw) + 1):
        full = [l for l in _pdf_text(raw, True, pg, pg).splitlines() if l.strip()]
        if not full:
            continue
        title = re.sub(r"\s+", "", full[0]).upper()
        if "VERRE" in title or not re.search(r"BLANCS|ROUGES|ROS|CHAMPAGNE", title):
            continue
        sec = "Champagne & bulles" if "CHAMPAGNE" in title else "Rosés" if "ROS" in title else _colour(title.replace("LES", "les "))
        from collections import Counter
        starts = Counter(m.end() for l in full for m in re.finditer(r"\s{3,}(?=[^\d\s])", l) if m.end() >= 90)
        at = starts.most_common(1)[0][0] if starts else None
        if True:
            for i, l in enumerate(_split_columns(full, at=at) if at else full):
                if at and i > len(full) and "CHAMPAGNE" in title and "ROS" in title:
                    sec = "Rosés"                                  # right column of the Champagne page
                t = clean_space(l)
                m = re.match(r"^(?P<b>.+?)\s{2,}(?P<p>\d{2,4})\s*$", l.strip())
                compact = re.sub(r"\s+", "", t).upper()
                if not m:
                    if compact in ("LESROSÉS", "ROSÉS", "LESROSES"):
                        sec = "Rosés"
                    continue
                body = clean_space(m.group("b"))
                ym = YEAR_RX.search(body)
                if sec == "Champagne & bulles":
                    b2 = re.sub(r"^Champagne\s+", "", _no_year(body)).replace(",", "")
                    b2 = re.sub(r"^(.*?)\s+((?:Piper|Charles) Heidsieck)$", r"\2 \1", b2)
                    prod = _champ_house(b2)
                    wine = "Champagne " + _tidy(b2[len(prod or ""):]) if prod and prod != b2 else "Champagne " + b2
                elif ym:
                    wine, prod = _tidy(body[:ym.start()]), _tidy(body[ym.end():]) or None
                    if not wine and prod:
                        wine = prod
                    if prod and APPELLATION.match(prod) and not re.match(r"(?i)domaine|ch[âa]teau", prod):
                        wine, prod = f"{wine}, {prod}", None
                        if re.match(r"(?i)ch[âa]teau|domaine", wine):
                            prod = wine.split(",")[0].split(" 1er")[0]
                else:
                    wine, prod = _kw_split(body)
                if BIG_FMT.search(body) or HALF_FMT.search(body):
                    continue
                rows.append(_mk(venue_id, sec, _fr_wine(wine), prod, t, float(m.group("p")),
                                year=ym.group(0) if ym else "-"))
    return rows


# ==========================================================================
# Le Bistrot du Peintre: <div class="wine-sec"> tables (Glass / Carafe / Bottle); bottle price only
# ==========================================================================
def b06_peintre_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Paolo: lines without a producer are left out (19 of them)."""
    s = _soup(raw)
    rows = []
    for secdiv in s.select("div.wine-sec"):
        h = clean_space(secdiv.find("h3").get_text(" ")) if secdiv.find("h3") else ""
        heads = [clean_space(th.get_text(" ")).lower() for th in secdiv.select("thead th")]
        bi = heads.index("bottle") if "bottle" in heads else len(heads) - 1
        for tr in secdiv.select("tbody tr"):
            if "region" in (tr.get("class") or []):
                continue
            th = tr.find("th")
            cells = [clean_space(td.get_text(" ")) for td in tr.find_all("td")]
            if not th or len(cells) < bi:
                continue
            price = _price(cells[bi - 1].replace("€", "")) if cells[bi - 1] else None
            name = clean_space(th.get_text(" "))
            if not price or BIG_FMT.search(name) or HALF_FMT.search(name):
                continue
            sec = _colour(h) or "?"
            if re.search(r"(?i)p[ée]tillant|cr[ée]mant|champagne", name + " " + h):
                sec = "Champagne & bulles" if re.search(r"(?i)champagne|cr[ée]mant", name + h) else sec
            if re.search(r"(?i)\bros[ée]\b", name) and sec != "Champagne & bulles":
                sec = "Rosés"
            if sec == "?" and re.search(r"(?i)\brouge|\bred\b", name):
                sec = "Rouges"
            body = re.sub(r"(?i)\s*\((?:bio|biodynamie)\)", "", name)
            grapes = None
            gm = re.search(r"\(([^()]*)\)\s*$", body)
            if gm:
                grapes, body = gm.group(1), body[:gm.start()]
            ym = YEAR_RX.search(body)
            body = _no_year(body)
            wine, prod = _kw_split(body)
            if not prod:
                m = re.search(r"\s(?=(?:[A-Z][a-zéèë]+|De|Le|La)\s[A-Z][\w-]+(?:\s[A-Z][\w-]+)?$)", body)
                cand = body[m.end():] if m else ""
                if m and m.start() > 5 and not APPELLATION.match(cand) and not GRAPE.match(cand) \
                        and not re.match(r"(?:Vent|Cru|Grand|Village|Blanc|Rouge)\b", cand) \
                        and not re.search(r"\b(?:à|de|du|des|Grand)$", body[:m.start()]):
                    wine, prod = body[:m.start()], body[m.end():]
            if sec == "Champagne & bulles":
                b2 = body.replace(",", "")
                prod = _champ_house(re.sub(r"^Champagne\s+", "", b2))
                wine = "Champagne " + re.sub(r"^Champagne\s+", "", b2)[len(prod or ""):].strip()
            if not prod:
                continue
            prod = re.sub(r"\s+VDF$", "", prod)
            wine = re.sub(r"\bVDF\b", "", wine).strip() or wine
            rows.append(_mk(venue_id, sec, _fr_wine(wine.replace("&quot;", '"')), prod, f"{name} | {' | '.join(cells)}",
                            price, year=ym.group(0) if ym else "-", grapes=grapes))
    return rows


# ==========================================================================
# Gaston (Elementor «pt_food_menu»): titles row above a row of columns; item = title, price, details
# ==========================================================================
def b06_gaston_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """«Médoc AOC  €45» + «Château Roc Taillade, 2022». Glass sections (12cl | 25cl | 46cl), apéritifs,
    beer, cocktails, softs and spirits skipped; bottles only after «Vins Bouteille». Paolo: drop no-producer lines."""
    s = _soup(raw)
    rows = []
    started = False
    last_titles: list[tuple[str, str]] = []
    for sect in s.select("section.elementor-inner-section"):
        cols = sect.select(":scope > div > div.elementor-column")
        titles = []
        for c in cols:
            sub = c.select_one(".pt-subtitle")
            tt = c.select_one(".pt-title")
            titles.append((clean_space(sub.get_text(" ")) if sub else "", clean_space(tt.get_text(" ")) if tt else ""))
        if any(t == "Bordeaux" for _, t in titles):
            started = True
        if not started:
            continue
        if not sect.select(".pt-food-menu-item"):
            last_titles = titles
            continue
        own = [t for t in titles]
        for i, t in enumerate(own):
            if not t[1] and i < len(last_titles):
                own[i] = last_titles[i]
        last_titles = own
        for i, c in enumerate(cols):
            sub, region = last_titles[i] if i < len(last_titles) else ("", "")
            if FR_SKIP.search(sub + " " + region) or re.search(r"(?i)digestif|spiritueux|whisk|rhum|cognac", sub + region):
                continue
            sec = "Champagne & bulles" if re.search(r"(?i)champagne|bulles", sub + " " + region) else _colour(sub) or _colour(region)
            for it in c.select(".pt-food-menu-item"):
                tw = it.select_one(".title-wrap")
                pr = it.select_one(".pt-food-menu-price")
                det = it.select_one(".pt-food-menu-details")
                name = clean_space(tw.get_text(" ")) if tw else ""
                price = _price(pr.get_text()) if pr else None
                d = clean_space(det.get_text(" ")) if det else ""
                if not price or "|" in (pr.get_text() if pr else "") or not sec:
                    continue
                if BIG_FMT.search(name + " " + d) or HALF_FMT.search(name + " " + d) or re.search(r"\d\s*cl\b", d):
                    continue
                ym = YEAR_RX.search(d)
                if sec == "Champagne & bulles" and name.lower().startswith("champagne "):
                    rows.append(_mk(venue_id, sec, _tidy("Champagne " + d), name[10:].strip(), f"{name} | {price} | {d}",
                                    price, year=ym.group(0) if ym else "-"))
                    continue
                parts = [x.strip() for x in _no_year(d).split(",") if x.strip()]
                if not parts:
                    continue
                prod = parts[-1]
                cuvee = " ".join(parts[:-1])
                wine = re.sub(r"\s+(?:AOC|AOP|IGP)\b", "", name)
                wine = re.sub(r"^(?:AOC|AOP|IGP)\s+", "", wine)
                if sec == "Champagne & bulles":
                    wine = f"Champagne {cuvee}".strip() if wine.lower().startswith("champagne") else f"{wine} {cuvee}"
                else:
                    wine = f"{wine} {cuvee}".strip()
                rows.append(_mk(venue_id, sec, _fr_wine(wine), prod, f"{sub} / {region} | {name} | {price} | {d}",
                                price, year=ym.group(0) if ym else "-", region=region or None))
    return rows


# ==========================================================================
# Joulie group brasseries (Congrès Maillot, Chez André, L'Européen): «Appellation … Cuvée Producer 2024  33,00€»
# ==========================================================================
EUR_PRICE = re.compile(r"(\d{1,4},\d{2})\s*€")
JOULIE_KNOWN = re.compile(r"\b(G(?:érard|\.) Bertrand|H(?:enry|\.) Marionnet|Louis Klipfel|Jean Durup|Pascal Jolivet|"
                          r"Michel Chapoutier|Jacques Dépagneux|Philippe Bouzereau|Baron Philippe de Rothschild|"
                          r"Dubois & Fils|Sauvion|Minuty)\b")


def _joulie_split(body: str) -> tuple[str, str | None]:
    body = re.sub(r"[\s.]+$", "", body)
    body = _tidy(re.sub(r"\s*\b(?:19|20)\d{2}(?:/(?:\d{2}){1,2})?\s*$", "", body))
    m = re.search(r",?\s*2(?:e|ème) vin du (Ch[âa]teau .+)$", body)
    if m:
        return body[:m.start()], m.group(1)
    if "»" in body:
        head, tail = body.rsplit("»", 1)
        tail = tail.strip(" ,")
        if tail and not re.match(r"(?i)sans sulfites$", tail):
            tail = re.sub(r"(?i)^sans sulfites\s+", "", tail)
            return head + "»", tail
        k = JOULIE_KNOWN.search(body)
        if k:
            return _tidy(body[:k.start()] + body[k.end():]), k.group(1)
    k = JOULIE_KNOWN.search(body)
    if k:
        return _tidy(re.sub(r"\bCuvée\s*$", "", body[:k.start()]) + body[k.end():]), k.group(1)
    m = re.search(r"\s(?=(?:Domaine|Maison|Ch[âa]teau|Clos|Vieux Ch[âa]teau|Famille)\s)", body)
    if m:
        return body[:m.start()], body[m.end():]
    return body, None


def b06_joulie_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Bottle price is the first € figure (75cl column). Glasses, carafes, magnums, beer, spirits and soft drinks
    are skipped by section; champagne kept only when marked 75cl."""
    rows = []
    sec = None
    pending = None
    prevtxt = ""
    for l in _pdf_lines(raw):
        t = clean_space(re.sub(r"(?:\.\s?){3,}|[�…]+", " ", l))
        if not t:
            continue
        low = t.lower()
        hm = re.match(r"(?i)^(?:notre s[ée]lection de )?(vins? (?:blancs?|rouges?|ros[ée]s?)|vins en carafe|vins au verre|"
                      r"magnums|champagnes|ap[ée]ritifs|eaux min[ée]rales|bi[èe]res|boissons chaudes|digestifs|"
                      r"les spritz|les cocktails|softs?)\b", t)
        if hm and not EUR_PRICE.search(t[:hm.end() + 3]):
            h = hm.group(1).lower()
            sec = (_colour(h) if h.startswith("vin") and "carafe" not in h and "verre" not in h
                   else "Champagne & bulles" if h == "champagnes" else None)
            pending = None
            if sec != "Champagne & bulles" or not EUR_PRICE.search(t):
                continue
        if not sec:
            continue
        pm = EUR_PRICE.search(t)
        if not pm:
            if re.search(r"(?:19|20)\d{2}\s*$", t) and len(t) > 15:
                pending = t
            prevtxt = t
            continue
        if re.match(r"2(?:e|ème) vin", t):
            t = prevtxt + " " + t
            pm = EUR_PRICE.search(t)
        body = re.sub(r"[\s.]+$", "", t[:pm.start()])
        if not body and pending:
            body, pending = pending, None
        elif not body:
            continue
        pending = None
        if sec == "Champagne & bulles":
            for part in re.split(r"(?<=€)\s+", t):
                cm = re.match(r"^(.+?)\s+75\s?cl\s+(\d{1,4},\d{2})\s*€", part)
                if not cm or re.search(r"(?i)coupe|carafon", cm.group(1)):
                    continue
                name = re.sub(r"\bEPC\b", "EPC", cm.group(1))
                house = "EPC" if name.startswith("EPC") else _champ_house(name)
                if house and house.startswith("Cristal "):
                    house = house[8:]
                wine = "Champagne " + _tidy(name[len(house or ""):] or name)
                rows.append(_mk(venue_id, sec, wine, house, t, _price(cm.group(2)),
                                year=(YEAR_RX.search(name).group(0) if YEAR_RX.search(name) else "-")))
            continue
        if re.search(r"\d+\s*cl\b", body) or BIG_FMT.search(body):
            continue
        ym = re.search(r"\b((?:19|20)\d{2})(?:/\d{2,4})?\s*$", body)
        wine, prod = _joulie_split(body)
        prod = {"G. Bertrand": "Gérard Bertrand", "H. Marionnet": "Henry Marionnet"}.get(prod, prod)
        wine = re.sub(r"\b(?:AOP|AOC)\b", "", wine)
        rows.append(_mk(venue_id, sec, _fr_wine(wine), prod, t, _price(pm.group(1)),
                        year=ym.group(1) if ym else "-"))
    return rows


# ==========================================================================
# Vin et Marée: one A3 sheet, four text columns «Appellation · Producteur   verre carafe btle», wrapped names
# ==========================================================================
VM_COLS = (0, 78, 158, 227, 400)
VM_NUMS = re.compile(r"^(?P<b>.*?)\s{2,}(?P<n>(?:\d{1,3}(?:,\d{1,2})?\s+){0,2}\d{1,3}(?:,\d{1,2})?)\s*$")


def b06_vinmaree_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Bottle price = last figure. Apéritifs/spirits column skipped; «# » (menu wines) and «BIO» marks dropped.
    Paolo: drop brand-only lines (no « · Producer »), except champagne houses."""
    lines = _pdf_text(raw, True).splitlines()
    items = []                                     # [sec, text, price]
    for ci in range(1, 4):
        a, b = VM_COLS[ci], VM_COLS[ci + 1]
        sec, cur = None, None
        for l in lines:
            seg = l[a:b] if len(l) > a else ""
            t = clean_space(seg)
            if not t:
                continue
            if re.search(r"Prix nets|Droit de bouchon|Accords mets|Scannez|Food and wine", t):
                cur = None
                continue
            low = t.lower()
            if "◆" in t or re.fullmatch(r"[A-ZÀ-Ý' ’&-]{4,}(?:\s+Verre Carafe\s+Btle)?", t) or "Verre Carafe" in t \
                    or t.startswith("♥") or t.startswith("✦"):
                cur = None
                if "rouges" in low:
                    sec = "Rouges"
                elif "blancs" in low:
                    sec = "Blancs"
                elif "vins rosés" in low:
                    sec = "Rosés"
                elif "vins du monde" in low:
                    sec = "?"
                elif "champagne" in low:
                    sec = "Champagne & bulles"
                elif "ros" in low and "◆" in t:
                    sec = "Rosés"
                continue
            if not sec:
                continue
            m = VM_NUMS.match(seg.strip())
            if m and m.group("b"):
                cur = [sec, clean_space(m.group("b")), _price(m.group("n").split()[-1])]
                items.append(cur)
            elif m and not m.group("b"):
                cur = None
            elif cur is not None:
                cur[1] += " " + t
    rows = []
    for sec, text, price in items:
        text = _tidy(re.sub(r"^#\s*|\bBIO\b|\b(?:AOC|AOP)\b", "", text).replace(" ,", ","))
        text = re.sub(r"\s+»", " »", re.sub(r"«\s*", "« ", text))
        text = re.sub(r"(\w)- (\w)", r"\1-\2", text)
        if sec == "?":
            if re.search(r"(?i)prosecco|brut", text):
                sec = "Champagne & bulles"
            elif re.search(r"(?i)\bblanc\b|grigio|chenin", text) and " ou " not in text:
                sec = "Blancs"
            else:
                continue
        ym = YEAR_RX.search(text)
        text = _no_year(text)
        if sec == "Champagne & bulles" and not text.startswith("Italie"):
            name = text.split(" · ")[0].replace(",", "")
            if name.startswith("R de Ruinart"):
                house, cuv = "Ruinart", name
            else:
                house = _champ_house(name)
                cuv = _tidy(name[len(house or ""):]) or name
            rows.append(_mk(venue_id, sec, "Champagne " + cuv, house, text, price, year=ym.group(0) if ym else "-"))
            continue
        if " · " not in text:
            continue
        left, right = text.split(" · ", 1)
        if re.match(r"(?i)ch[âa]teau|les fiefs", left):
            wine, prod = right, left
        else:
            wine, prod = left, right
        prod = re.sub(r"^Cuvée\s+", "", re.sub(r"\s*·.*$", "", prod).strip(" ,"))
        wine = re.sub(r",\s*(?:Grand Cru Classé)$", " Grand Cru Classé", wine)
        rows.append(_mk(venue_id, sec, _fr_wine(wine), prod, text, price, year=ym.group(0) if ym else "-"))
    return rows


# ==========================================================================
# Frida (Maison Barrière Vendôme): «AOP Appellation Cuvée - Producteur (2022)   [verre]  85€»
# ==========================================================================
NAME_TOK = r"(?:[A-Z]\.(?:[A-Z]\.)?|[A-ZÉ][a-zéèëïô]+(?:-[A-ZÉ][a-zéèëïô]+)*|Le|La|De|Du)"
TRAIL_NAME = re.compile(rf"(?<!\S)({NAME_TOK}(?:\s{NAME_TOK}){{1,3}})$")
NOT_NAME = re.compile(r"\b(?:Cru|Clos|Vignes|Vieilles|Grand|Les|Blanc|Rouge|Rosé|Brut|Cuvée|Champs|Longs|Monts|Beaux|"
                      r"Roi|Saint|Sainte|Villages|Montrachet|Dessus|Equis|Carmina|Meix|Cadot|Riotte|Pimont|Magny)\b")


def _trail_person(body: str) -> tuple[str, str | None]:
    m = TRAIL_NAME.search(body)
    if not m:
        return body, None
    toks = m.group(1).split()
    while toks and NOT_NAME.search(toks[0]):
        toks = toks[1:]
    if len(toks) < 2 or any(NOT_NAME.search(x) for x in toks):
        return body, None
    keep = 3 if len(toks) >= 3 and toks[-2] in ("Le", "La", "De", "Du") else 2
    toks = toks[-keep:]
    name = " ".join(toks)
    return _tidy(body[:len(body) - len(name)]), name


def b06_frida_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    sec = None
    skip = False
    for l in _pdf_lines(raw):
        t = clean_space(l)
        if not t or re.search(r"Prix nets|Net prices", t):
            continue
        hm = re.match(r"^(CHAMPAGNE[A-ZÉ ]*|PROSECCO|SANS ALCOOL|VINS (?:BLANCS|ROUGES|ROSÉS))\b", t)
        if hm:
            h = hm.group(1)
            sec = (None if h == "SANS ALCOOL" else "Champagne & bulles" if h.startswith(("CHAMP", "PROS"))
                   else _colour(h))
            skip = False
            continue
        if re.search(r"Magnum|150\s?cl|37,5", t):
            skip = True
            continue
        if re.match(r"^[A-ZÀ-Ý' ’-]{4,}\s+(?:Verre 12,5cl\s+)?75cl$", t) or re.fullmatch(r"[A-ZÀ-Ý' ’-]{4,}", t):
            skip = False
            continue
        m = re.match(r"^(?P<b>.+?)\s{2,}(?:\d+€\s+)?(?P<p>\d{2,5})€\s*$", l.strip())
        if not m or not sec or skip:
            continue
        body = clean_space(m.group("b"))
        ym = re.search(r"\((\d{4})\)", body)
        body = _tidy(re.sub(r"\(\d{4}\)|,?\s*\bBIO\b|^(?:AOP|AOC|IGP)\s+", "", body))
        if sec == "Champagne & bulles":
            name = re.sub(r"^Prosecco\s+", "", body)
            house = _champ_house(name.replace(" - ", " "))
            hm2 = re.match(r"^(.+?)\s+(La|Alexandra|Amour)$", house or "")
            if hm2:
                house = hm2.group(1)
            if body.startswith("Prosecco"):
                wine, house = "Prosecco", name
            else:
                wine = "Champagne " + (_tidy(name[len(house or ""):].replace(" - ", " ")) or name)
            rows.append(_mk(venue_id, sec, wine, house, t, float(m.group("p")), year=ym.group(1) if ym else "-"))
            continue
        country = re.match(r"^(CHILI|ARGENTINE)\s+", body)
        if country:
            body = body[country.end():]
        prod = None
        km = re.search(r"\s(?=(?:Domaine|Ch[âa]teau|Maison)\s)", body)
        if km:
            wine, prod = body[:km.start()], body[km.end():]
        elif " - " in body:
            wine, prod = body.rsplit(" - ", 1)
            w2, p2 = _trail_person(prod)
            if p2 and w2:
                wine, prod = f"{wine} {w2}", p2
        else:
            wine, prod = _trail_person(body)
        if not prod:
            continue
        wine = _tidy(wine.replace(" - ", " ").strip(" ,-"))
        rows.append(_mk(venue_id, sec, _fr_wine(wine), prod, t, float(m.group("p")), year=ym.group(1) if ym else "-",
                        region="Chile" if country and country.group(1) == "CHILI" else
                        "Argentina" if country else None))
    return rows


# ==========================================================================
# Aux Plumes (Wix, two pages: reds and whites): «Name 2019» / «(Région)  32€» / «Producteur» / «cépages»
# ==========================================================================
def _wix_lines(html: str) -> list[str]:
    s = _soup(html.encode() if isinstance(html, str) else html)
    for x in s(["script", "style", "noscript"]):
        x.decompose()
    out = []
    for t in s.get_text("\n").splitlines():
        t = clean_space(t.replace("\u00ad", "").replace("\u200b", ""))
        if t:
            out.append(t)
    return out


def b06_plumes_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Paolo: the 1 L bottles are left out."""
    rows = []
    for url, html in _html_pages(raw):
        lines = _wix_lines(html)
        title = next((l for l in lines if re.match(r"(?i)^vin (rouge|blanc|ros[ée]|orange)$", l)), "")
        sec = _colour("Vins " + title.split()[-1] + "s") if title else None
        if not sec:
            continue
        joined = []
        for l in lines:                       # «(Bourgogne)» / «70€» split over two lines
            if joined and re.fullmatch(r"\d{2,4}\s*€?", l) and re.search(r"\)\s*$", joined[-1]):
                joined[-1] += " " + l
            elif joined and l == "€" and re.search(r"\d$", joined[-1]):
                joined[-1] += "€"
            else:
                joined.append(l)
        lines = joined
        for i, l in enumerate(lines):
            m = re.match(r"^\(([^)]+)\)\s*(1\s?L)?\s*(\d{2,4})\s*€?$", l)
            if not m or i == 0 or i + 1 >= len(lines):
                continue
            if m.group(2):
                continue                      # 1 litre
            name, prod = lines[i - 1], lines[i + 1]
            if re.match(r"^\(", prod) or re.search(r"€", name):
                continue
            ym = re.search(r"((?:19|20)\d{2})\s*$", name)
            wine = _tidy(re.sub(r"((?:19|20)\d{2})\s*$", "", name))
            wine = re.sub(r"^(?:V\.D\.F\.?|I\.G\.P\.?)\s*", lambda x: "Vin de France " if x.group(0).startswith("V") else "IGP ", wine)
            prod = re.sub(r"\s+\d$", "", re.sub(r"^Sarl\s+", "", prod))
            rows.append(_mk(venue_id, sec, wine, prod, f"{name} | {l} | {prod}", float(m.group(3)),
                            year=ym.group(1) if ym else "-", region=m.group(1)))
    return rows


# ==========================================================================
# Sacrée Fleur (Wix): «- Appellation – Producteur – cuvée 2022 : 29 €» under VINS ROSES / BLANCS / ROUGES
# ==========================================================================
def b06_sacreefleur_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Glasses (top block «Vins au verre», 15 cl / 50 cl pot) skipped: bottles start at «bouteille (… 75 cl)»."""
    lines = _wix_lines(raw)
    items, sec, started = [], None, False
    for l in lines:
        if re.search(r"(?i)bouteille.*75\s*cl", l):
            started = True
            continue
        if not started:
            continue
        hm = re.match(r"^VINS (ROS[EÉ]S|BLANCS|ROUGES|EFFERV\w+)", l)
        if hm:
            h = hm.group(1)
            sec = "Champagne & bulles" if h.startswith("EFF") else _colour("Vins " + h.lower())
            continue
        if re.match(r"^Sacr[ée]e Fleur$", l):
            break
        if l.startswith("- "):
            items.append([sec, l[2:]])
        elif items and not re.search(r"€\s*$", items[-1][1]):
            items[-1][1] += " " + l
    rows = []
    for sec, t in items:
        m = re.match(r"^(?P<b>.+?)\s*:\s*(?P<p>\d{1,4})\s*€\s*$", t)
        if not m or not sec:
            continue
        body = m.group("b")
        ym = re.search(r"\b((?:19|20)\d{2})\s*$", body)
        body = re.sub(r"\s*\b(?:19|20)\d{2}\s*$", "", body)
        parts = [x.strip() for x in re.split(r"\s+[–-]\s+|\s*:\s+", body) if x.strip()]
        if len(parts) < 2:
            continue
        pi = next((i for i, x in enumerate(parts) if re.match(r"(?i)(?:domaine|ch[âa]teau|clos|mas|le mas|abbaye|vignoble)\b", x)), None)
        if pi is None:
            pi = 1
            if sec == "Champagne & bulles" and not parts[0].lower().startswith(("champagne", "crémant", "pays")):
                pi = 0
        prod = parts[pi]
        rest = [x for i, x in enumerate(parts) if i != pi]
        if pi == 1 and len(parts) > 2 and re.match(r"^[A-Z]\.$|^V\.$", parts[2][:2]):
            prod = f"{parts[1]} {parts[2]}"
            rest = [parts[0]] + parts[3:]
        wine = " ".join(rest)
        if sec == "Champagne & bulles":
            dm = DOSAGE.search(prod)
            if dm:
                prod, wine = prod[:dm.start()], f"{wine} {dm.group(1)}"
        rows.append(_mk(venue_id, sec, _fr_wine(wine), prod, t, float(m.group("p")), year=ym.group(1) if ym else "-"))
    return rows


# ==========================================================================
# Bombance: «Bottles by region» → <h4 region> / <p.eyebrow colour> / <li> «Producer — Cuvée»  «50 €»  «App · grapes · 2022»
# ==========================================================================
def b06_bombance_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Glasses (the block above «Bottles by region») and digestifs skipped. Paolo: one 50 cl bottle left out."""
    s = _soup(raw)
    start = next((h for h in s.find_all("h3") if re.search(r"(?i)bottles", h.get_text())), None)
    if not start:
        return []
    rows = []
    box = start.find_next_sibling("div")
    for sect in box.find_all("section"):
        h4 = sect.find("h4")
        region = clean_space(h4.get_text(" ")) if h4 else ""
        if re.search(r"(?i)digestif|spirit|liqueur", region):
            continue
        for col in sect.select("div.grid > div"):
            ey = col.find("p", class_="eyebrow")
            colour = clean_space(ey.get_text(" ")) if ey else ""
            sec = ("Champagne & bulles" if re.search(r"(?i)sparkl", colour + region) else
                   {"white": "Blancs", "red": "Rouges", "rosé": "Rosés", "rose": "Rosés", "orange": "Orange",
                    "sweet": "Liquoreux (sweet)"}.get(colour.lower()))
            if not sec:
                continue
            for li in col.find_all("li"):
                sp = li.find_all("span")
                if len(sp) < 2:
                    continue
                name = clean_space(sp[0].get_text(" "))
                price = _price(sp[1].get_text().replace("€", ""))
                det = clean_space(li.find("p").get_text(" ")) if li.find("p") else ""
                if not price or HALF_FMT.search(name + " " + det) or BIG_FMT.search(name + " " + det):
                    continue
                ym = re.search(r"·\s*((?:19|20)\d{2})\s*$", det)
                bits = [x.strip() for x in det.split(" · ")]
                if len(bits) > 1 and bits[1] == "VDF":
                    bits = ["Vin de France"] + bits[2:]
                app = bits[0] if bits else ""
                if " — " in name:
                    prod, cuv = name.split(" — ", 1)
                else:
                    prod, cuv = name, ""
                if sec == "Champagne & bulles" and app == "Champagne":
                    prod = re.sub(r"^Champagne\s+", "", prod)
                    wine = f"Champagne {cuv}".strip()
                else:
                    app = re.sub(r"^(?:Loire|Beaujolais|Alsace|Jura|Rhône|Bourgogne)\s*·\s*", "", app)
                    app = "Vin de France" if app == "VDF" else app
                    wine = cuv if cuv and app and app.lower() in cuv.lower() else f"{app} {cuv}".strip()
                rows.append(_mk(venue_id, sec, _fr_wine(wine), prod, f"{name} | {price} | {det}", price,
                                year=ym.group(1) if ym else "-", region=region or None,
                                grapes=", ".join(b for b in bits[1:] if not re.fullmatch(r"(?:19|20)\d{2}", b)) or None))
    return rows


# ==========================================================================
# Au Bourguignon du Marais: «APPELLATION Cuvée 2023, Producteur      verre  carafe  bouteille» (last figure = 75 cl)
# ==========================================================================
def b06_bourguignon_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, sec = [], None
    for l in _pdf_lines(raw):
        t = clean_space(l)
        if not t:
            continue
        hm = re.match(r"^(VINS (?:BLANCS|ROS[ÉE]S|ROUGES)|CHAMPAGNES?)", t)
        if hm and not re.search(r"\d+\s*$", t.split("COUPE")[0]):
            sec = "Champagne & bulles" if hm.group(1).startswith("CHAMP") else _colour(hm.group(1).title())
            continue
        m = re.match(r"^(?P<b>.+?)\s{2,}(?:\d{1,3}\s+){0,2}(?P<p>\d{2,4})\s*$", l.strip())
        if not m or not sec:
            continue
        body = clean_space(m.group("b"))
        ym = YEAR_RX.search(body)
        body = _no_year(body).replace(" ,", ",")
        if sec == "Champagne & bulles":
            parts = [x.strip() for x in re.split(r"\s+[–-]\s+", body)]
            if body.startswith("CRÉMANT"):
                wine, prod = parts[0].title(), parts[-1].title()
            elif body.startswith("CRISTAL"):
                wine, prod = "Champagne Cristal", "Louis Roederer"
            else:
                b2 = re.sub(r"^CHAMPAGNE\s+", "", " ".join(parts)).title()
                prod = _champ_house(b2)
                if prod and prod.startswith("Théophile"):
                    prod = "Louis Roederer"
                    b2 = b2.replace("Roederer", "").replace("Théophile", "Théophile")
                    wine = "Champagne " + _tidy(b2)
                else:
                    wine = "Champagne " + (_tidy(b2[len(prod or ""):]) or b2)
            rows.append(_mk(venue_id, sec, _tidy(wine.replace("1Er", "1er")), prod, t, float(m.group("p")),
                            year=ym.group(0) if ym else "-"))
            continue
        if "," not in body:
            km = re.search(r"\s(?=(?:CH[ÂA]TEAU|DOMAINE|Domaine|Maison)\s)", body)
            if not km:
                continue
            wine, prod = body[:km.start()], body[km.end():].title()
        else:
            i = body.find(",")
            wine, prod = body[:i], body[i + 1:].strip()
            if re.match(r"^[A-ZÀ-Ý]", prod) and "," in prod and not re.match(r"(?:Domaine|Maison|Château)\b", prod):
                extra, prod = prod.rsplit(",", 1)
                wine, prod = f"{wine} {extra}", prod.strip()
        app = re.match(r"^((?:[A-ZÀ-Ý0-9'’()-]+|1er|1ER|de|DE)(?:\s+|$))+", wine)
        if app:
            a = app.group(0).strip()
            wine = (a.title().replace("1Er", "1er").replace("De ", "de ").replace("Les ", "les ")
                    .replace("(Moelleux)", "(moelleux)") + " " + wine[app.end():]).strip()
        prod = prod.replace("/ ", "/ ").strip()
        rows.append(_mk(venue_id, sec, _fr_wine(wine), prod, t, float(m.group("p")), year=ym.group(0) if ym else "-"))
    return rows


# ==========================================================================
# Anahi: one A4 page, two columns «2019 - Name, Appellation ……… 84€»; country / colour headings
# ==========================================================================
def b06_anahi_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Paolo: magnums and the half bottle are left out (and the glass / coupe block at the bottom right)."""
    rows = []
    for x in (0, 300):
        sec, skip, country, last = None, False, "France", None
        for l in _pdf_text(raw, True, 1, 1, (x, 0, 296 if x else 300, 842)).splitlines():
            t = clean_space(re.sub(r"[�\u2028\u00a0\u2009\u202f\x00-\x1f]+|(?:\.\s?){2,}", " ", l))
            if not t:
                continue
            if re.fullmatch(r"[A-ZÀ-Ý' -]{4,}", t):
                skip = bool(re.search(r"MAGNUM|DEMI-BOUTEILLE|COUPE|VERRES", t)) or (skip and t in ("BLANC", "ROSÉ", "ROUGE"))
                if t in ("FRANCE", "ARGENTINE", "CHILI", "ESPAGNE", "ETATS-UNIS"):
                    country = t.title()
                    skip = False
                if t == "CHAMPAGNE":
                    sec = "Champagne & bulles"
                elif t in ("BLANC", "ROSÉ", "ROUGE"):
                    sec = {"BLANC": "Blancs", "ROSÉ": "Rosés", "ROUGE": "Rouges"}[t]
                last = None
                continue
            m = re.match(r"^(?P<y>NV|(?:19|20)\d{2})\s*-\s*(?P<b>.+?)\s+(?P<p>\d(?:\s?\d){1,3})€\s*$", t)
            if not m:
                if last is not None and re.match(r"^(?:Domaine|Ch[âa]teau|Maison)\b", t):
                    last.producer = t                      # wrapped producer line under its wine
                last = None
                continue
            if skip or not sec or re.search(r"37,5\s*cl", t):
                last = None
                continue
            body = _tidy(m.group("b").replace("‘", "«").replace("’", "»") if "‘" in m.group("b") else m.group("b"))
            body = body.replace("“", "«").replace("”", "»")
            price = float(m.group("p").replace(" ", ""))
            year = "-" if m.group("y") == "NV" else m.group("y")
            parts = [x.strip() for x in body.split(",") if x.strip()]
            if sec == "Champagne & bulles":
                name = body.replace(",", "")
                prod = "Jeeper" if name.startswith("Jeeper") else _champ_house(name)
                wine = "Champagne " + (_tidy(name[len(prod or ""):]) or name)
            elif country == "France" and len(parts) > 1:
                if re.match(r"(?i)(?:ch[âa]teau\s|clos du|baron|duluc|le haut)", parts[0]):
                    prod, wine = parts[0], " ".join(parts[1:])
                else:
                    wine, prod = parts[0], ", ".join(parts[1:])
            elif len(parts) > 1:
                prod, wine = parts[0], " ".join(parts[1:])
            else:
                wine, prod = _kw_split(body)
            if prod:
                prod = re.sub(r"^D\. (de|du) ", r"Domaine \1 ", re.sub(r"^Ch[âa]\. ", "Château ", prod))
            wine = re.sub(r"\s+Ch[âa]\. .*$", "", wine)
            last = _mk(venue_id, sec, _fr_wine(wine), prod, t, price, year=year,
                       region=None if country == "France" else country)
            rows.append(last)
    return [r for r in rows if r.producer]


# ==========================================================================
# Le Coq & Fils: A3 double page, four columns; CAPS wine name line(s), then «Producteur - 2023 / notes . . . 87»
# ==========================================================================
COQ_COLS = (0, 69, 149, 223, 400)
COQ_REGION = re.compile(r"^(?:ALSACE|LOIRE|BOURGOGNE|BEAUJOLAIS|BORDEAUX|RHÔNE|LANGUEDOC ROUSSILLON|JURA|SAVOIE|"
                        r"SUD[- ]OUEST|PROVENCE|CORSE|VINS RARES|VINS DU MONDE|CHAMPAGNE)(?:\s+75 cl)?$")


def b06_coq_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """First column (glasses) skipped; «LIQUOREUX !» block holds liqueurs and spirits by the 4–6 cl: skipped."""
    lines = _pdf_text(raw, True).splitlines()
    rows = []
    for ci in (1, 2, 3):
        a, b = COQ_COLS[ci], COQ_COLS[ci + 1]
        sec, name, pend, region = None, [], None, ""
        for l in lines:
            seg = l[a:b]
            t = clean_space(seg)
            if not t or t == "T":
                continue
            if re.match(r"^(?:Les appellations|LIQUOREUX)", t):
                sec = None
                continue
            if t.startswith("BULLES"):
                sec, name = "Champagne & bulles", []
                continue
            cm = re.match(r"^(?:(?:[A-ZÔÉ]+)\s+)?(BLANC|ROUGE|ROSÉ|ORANGE)(?:\s+75 cl)?$", t)
            if cm:
                sec, name = {"BLANC": "Blancs", "ROUGE": "Rouges", "ROSÉ": "Rosés", "ORANGE": "Orange"}[cm.group(1)], []
                continue
            if COQ_REGION.match(t):
                name, region = [], t
                continue
            if not sec:
                continue
            m = re.match(r"^(?P<b>.+?)\s*(?:\.\s?){3,}\s*(?P<p>\d{1,4})?\s*$", t)
            if pend and re.fullmatch(r"(?:\.\s?)*\d{1,4}", t):
                m, t = re.match(r"^(?P<b>.+?)\s*(?:\.\s?){3,}\s*(?P<p>\d{1,4})$", pend + " . . . " + t.strip(". ")), pend
            if not m:
                if re.search(r"[a-zéè]", t) and not re.match(r"^[A-ZÀ-Ý“” ’'.-]+(?:\s+-\s+.*)?$", t.split(" - ")[0]):
                    continue                                   # stray mixed-case text
                name.append(t)
                pend = None
                continue
            if not m.group("p"):
                pend = m.group("b")
                continue
            pend = None
            body = m.group("b")
            if re.search(r"\d\s*cl\b", body) or not name:
                name = []
                continue
            prod = re.split(r"\s+/\s+", body)[0]
            ym = re.search(r"(?:\s+-\s+|\s)((?:19|20)\d{2})$", prod)
            if ym:
                prod = prod[:ym.start()]
            if region.startswith("VINS DU MONDE") and not prod.endswith("Vineyard"):
                name, prod = [prod.upper()] + name[1:], name[0].title()
            label = clean_space(" ".join(name)).replace("S -DENIS", "SAINT-DENIS").replace("“ ", "«").replace(" ”", "»").replace("“", "«").replace("”", "»")
            label = re.sub(r"\s+-\s+bio$|,\s*vin en biodynamie", "", label, flags=re.I).replace(" - IGP", " IGP")
            label = label.title().replace("1Er", "1er").replace("Aoc ", "").replace("Igp ", "IGP ").replace("D’", "d’")
            label = re.sub(r"\b(De|Du|Des|La|Le|Les|En|Vin De)\b(?!»)", lambda x: x.group(0).lower(), label)
            label = re.sub(r"«(\w)", lambda x: "«" + x.group(1).upper(), label)
            label = label[:1].upper() + label[1:]
            if sec == "Champagne & bulles":
                prod = re.sub(r"^Champagne\s+", "", prod)
            rows.append(_mk(venue_id, sec, label, prod, f"{' '.join(name)} | {t}", float(m.group("p")),
                            year=ym.group(1) if ym else "-"))
            name = []
    return rows


# ==========================================================================
# Au Petit Tonneau: two (uneven) columns per page; an item is «Appellation» + «Cuvée, Producteur 2022», with the
# price floating on either line or alone between them
# ==========================================================================
TON_PRICE = re.compile(r"\s*(\d{2,4})\s*[€e]\s*$")
TON_YEAR = re.compile(r"(?:\s|-|,|^)((?:19|20)\d{2})(?:\s*\(Double\))?\s*$")


def _ton_emit(rows, venue_id, sec, buf, price):
    if not buf or not price or not sec:
        return
    app, det = buf[0], " ".join(buf[1:])
    t = " | ".join(buf)
    if BIG_FMT.search(t) or HALF_FMT.search(t):
        return
    ym = TON_YEAR.search(det) or TON_YEAR.search(app)
    det = _tidy(TON_YEAR.sub("", det)) if TON_YEAR.search(det) else det
    app = _tidy(re.sub(r"\s*-?\s*\b(?:AOC|AOP|IGP)\b\s*-?", " ", app))
    det = det.strip(" ,-")
    if sec == "Champagne & bulles" and len(buf) == 1:
        house = _champ_house(app)
        rows.append(_mk(venue_id, sec, "Champagne " + (_tidy(app[len(house or ""):]) or app), house, t, price))
        return
    prod, cuv = None, ""
    parts = [x.strip() for x in re.split(r",|\s+-\s+", det) if x.strip()]
    if len(parts) > 1:
        pi = next((i for i, x in enumerate(parts) if re.search(r"Domaine|Ch[âa]teau|Fils|Famille|Ch\.", x)), len(parts) - 1)
        prod = parts[pi]
        cuv = " ".join(x for i, x in enumerate(parts) if i != pi)
    elif parts:
        d = parts[0]
        km = re.search(r"\s(?=(?:Domaine|Ch[âa]teau)\s)", d)
        if re.search(r"(?:Roux )?Père et Fils$", d) and " " in d.replace(" Père et Fils", ""):
            cuv, prod = re.sub(r"\s*Roux Père et Fils$", "", d), "Roux Père et Fils"
        elif km:
            cuv, prod = d[:km.start()], d[km.end():]
        elif re.match(r"^(?:Le|La|Les)\s", d) and not re.search(r"Ch[âa]teau|Domaine", d) or " " not in d:
            cuv = d
        else:
            prod = d
    if not prod or APPELLATION.match(prod) and not re.match(r"(?i)ch[âa]teau|domaine", prod) \
            or re.search(r"(?:\b\w ){3,}", t):
        return                                  # cuvée only (maker not named), or letter-spaced text
    prod = re.sub(r"^Ch\.\s", "Château ", prod)
    rows.append(_mk(venue_id, sec, _fr_wine(f"{app} {cuv}".strip()), prod, t, price, year=ym.group(1) if ym else "-"))


def b06_tonneau_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Glasses, cocktails, spirits, waters (first pages) and magnums (one block on the «exceptions» page) skipped."""
    rows = []
    for pg in range(1, _pdf_pages(raw) + 1):
        text = _pdf_text(raw, True, pg, pg)
        if not re.search(r"Vins (?:Blancs|Rouges)|EXCEPTIONS", text):
            continue
        lines = [l for l in text.splitlines() if l.strip()]
        sec, buf, price, skip = None, [], None, False
        page_colour = "Blancs" if re.search(r"Vins Blancs", text) else "Rouges" if re.search(r"Vins Rouges", text) else "?"
        at = None
        cm = re.search(r"(?m)^(.*?)C H A M P A G N E S", text)
        if cm:
            at = len(cm.group(1)) - 2
        for l in _split_columns(lines, at=at):
            t = clean_space(l)
            sp = re.sub(r"\s", "", t)
            if not t or "PrixTTC" in sp or "Saviez" in t or "millésimes" in t:
                continue
            hm = re.search(r"(?i)vins (blancs|rouges|ros[ée]s)|C ?H ?A ?M ?P ?A ?G ?N ?E ?S|EXCEPTIONS|MAGNUM|PROVENCE$", t)
            if hm or re.fullmatch(r"[A-ZÀ-Ý' ’-]+(?:\s*\d+\s*CL)?", t.replace("75 CL", "75CL")) and len(t) > 3:
                _ton_emit(rows, venue_id, sec, buf, price)
                buf, price = [], None
                if hm:
                    h = hm.group(0).upper().replace(" ", "")
                    skip = h == "MAGNUM"
                    if "CHAMPAGNE" in h:
                        sec = "Champagne & bulles"
                    elif "EXCEPTION" in h:
                        sec = "?"
                    elif "BLANCS" in h:
                        sec = "Blancs"
                    elif "ROUGES" in h:
                        sec = "Rouges"
                    elif "ROS" in h:
                        sec = "Rosés"
                elif re.search(r"ROS[ÉE]S", t):
                    sec = "Rosés"
                elif re.search(r"\d+\s*CL$", t.replace(" ", "")) and sec != "Champagne & bulles":
                    sec = page_colour            # region heading: back to the page's colour
                continue
            if skip:
                continue
            pm = TON_PRICE.search(t)
            if pm:
                t = t[:pm.start()].strip()
                if price and buf:                     # a price already belongs to the open item
                    _ton_emit(rows, venue_id, sec if sec != "?" else _ton_guess(buf), buf, price)
                    buf, price = [], None
                price = float(pm.group(1))
                if not t:
                    continue
            if sec == "Champagne & bulles" and pm and not buf:
                _ton_emit(rows, venue_id, sec, [t], price)
                price = None
                continue
            if len(buf) >= 2 and price and not (TON_YEAR.search(t) and not TON_YEAR.search(buf[-1])
                                                and (buf[-1].endswith((",", "-")) or len(t.split()) <= 3)):
                _ton_emit(rows, venue_id, sec if sec != "?" else _ton_guess(buf), buf, price)
                buf, price = [], (float(pm.group(1)) if pm else None)
            buf.append(t)
            if TON_YEAR.search(t) and price and len(buf) >= 2:
                _ton_emit(rows, venue_id, sec if sec != "?" else _ton_guess(buf), buf, price)
                buf, price = [], None
        _ton_emit(rows, venue_id, sec if sec != "?" else _ton_guess(buf), buf, price)
    return rows


def _ton_guess(buf: list[str]) -> str:
    t = " ".join(buf)
    return "Liquoreux (sweet)" if "Sauternes" in t else "Rouges"


# ==========================================================================
# La Galerie (Plaza Athénée): «2023 Appellation – Cuvée – Producteur      150» with a left-margin label column
# (VIN BLANC / VIN ROUGE / CHAMPAGNE …) and «– Producteur» continuation lines
# ==========================================================================
def b06_galerie_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Glasses page, magnum blocks, cocktails, softs, beer and spirits skipped (Paolo's note)."""
    rows, sec, sub, skip, last, glass = [], None, "", False, None, False
    for l in _pdf_lines(raw):
        if not l.strip():
            continue
        lm = re.match(r"^(\S.*?)(?:\s{3,}|$)", l)
        lab = re.sub(r"\s", "", lm.group(1)).upper() if lm else ""
        if lab and not re.match(r"^(?:NM|\d{3,4})", lab):
            skip = False
            if lab.startswith(("VINAU", "WINEBY", "GLASS", "CHAMPAGNEAU", "CHAMPAGNEBY", "THEGLASS")):
                sec = "glass"
            elif lab.startswith("VINBLANC") or lab.startswith("WHITEWINE"):
                sec = "Blancs"
            elif lab.startswith("VINROS") or lab.startswith("ROSÉWINE"):
                sec = "Rosés"
            elif lab.startswith("VINROUGE") or lab.startswith("REDWINE"):
                sec = "Rouges"
            elif lab.startswith(("CHAMPAGNE", "CAVEDOM")):
                sec = "Champagne & bulles"
            elif lab.startswith(("SOFT", "EAU", "MINERAL", "BIÈRE", "BEER", "APÉRITIF", "COGNAC", "WHISK", "BOURBON",
                                 "RYE", "IRISH", "CANAD", "MALT", "JAPAN", "VODKA", "GIN", "RHUM", "RUM", "TEQ",
                                 "MEZ", "LIQU", "DIGEST", "ARMAGNAC", "CALVA", "SAKE", "SUNTORY")):
                sec = None
            l = " " * lm.end() + l[lm.end():]
        t = clean_space(l)
        if re.search(r"C O C K|& VINS|DRINKS", t) and not re.search(r"\d{3}$", t):
            if re.search(r"C O C K", t):
                skip = False
            continue
        if re.search(r"Magnum\s*-\s*150", t):
            skip = True
            continue
        if re.fullmatch(r"75cl", t):
            skip = glass = False
            continue
        if re.fullmatch(r"15cl", t):
            glass = True
            continue
        if sec in (None, "glass") or skip or glass:
            last = None
            continue
        m = re.match(r"^(?P<y>NM|\d{3,4})\s+(?P<b>.+?)\s{2,}(?P<p>\d{1,2}\s\d{3}|\d{2,5})\s*$", l.strip()) or \
            re.match(r"^(?P<y>NM|\d{3,4})\s+(?P<b>.+?)\s+(?P<p>\d{2,5})$", t)
        if m:
            y = m.group("y")
            y = "-" if y == "NM" else ("2" + y if len(y) == 3 else y)
            last = [sec, clean_space(m.group("b")), float(m.group("p").replace(" ", "")), y, t]
            rows.append(last)
            continue
        if last and (t.startswith(("–", "-", "−")) and len(t) < 60):
            last[1] += " " + t
        elif re.match(r"^(?:NM|\d{4})\s+.+[–-]\s*$", t):
            last = [sec, t.split(None, 1)[1], None, t.split()[0], t]   # «2023 Crozes-Hermitage –» / next line
            rows.append(last)
        elif last and last[2] is None:
            pm = re.match(r"^(?P<b>.+?)\s{2,}(?P<p>\d{2,5})$", l.strip())
            if pm:
                last[1] += " – " + clean_space(pm.group("b"))
                last[2] = float(pm.group("p"))
        else:
            last = None
    out = []
    for sec, body, price, y, t in rows:
        if not price:
            continue
        y = "-" if y == "NM" else y
        parts = [x.strip() for x in re.split(r"\s*[–−]\s*|\s+-\s+", body) if x.strip()]
        if sec == "Champagne & bulles":
            house = _champ_house(parts[0]) if len(parts) == 1 else parts[0]
            if house and house.startswith("Dom Pérignon"):
                cuv, house = parts[0][len("Dom Pérignon"):].strip(), "Dom Pérignon"
            elif len(parts) == 1:
                cuv = parts[0][len(house or ""):].strip()
            else:
                cuv = " ".join(parts[1:])
            out.append(_mk(venue_id, sec, _tidy(f"Champagne {cuv}"), house, t, price, year=y))
            continue
        if len(parts) == 2 and re.match(r"(?i)ch[âa]teau\s", parts[0]) and " " not in parts[1]:
            parts = [f"{parts[0]} {parts[1]}"]
        if len(parts) == 2 and parts[1].startswith("Cuvée"):
            parts = [" ".join(parts)]
        if len(parts) >= 2:
            prod = parts[-1]
            wine = " ".join(parts[:-1])
            if re.match(r"(?i)(?:ch[âa]teau|domaine)\s", parts[0]) and len(parts) == 2 and not re.match(r"(?i)ch[âa]teau|domaine", parts[1]):
                wine, prod = parts[1], parts[0]
            if re.match(r"^[A-Z]\.\s?[A-Z]", prod):
                prod = prod.replace(".", ". ").replace("  ", " ")
        else:
            wine, prod = _kw_split(parts[0]) if parts else ("", None)
            if wine.endswith(" du"):
                wine = parts[0]
            if not prod and re.match(r"(?i)margaux du ch[âa]teau", parts[0]):
                wine, prod = parts[0], "Château Margaux"
            elif not prod and re.match(r"(?i)ch[âa]teau|clos|petrus|roc de", parts[0]):
                wine, prod = parts[0], re.sub(r"\s+Cuvée .*$", "", parts[0])
        if not prod:
            continue
        out.append(_mk(venue_id, sec, _fr_wine(wine), prod, t, price, year=y))
    return out


# ==========================================================================
# Beefbar: two A3 pages, two halves each; «2024 - Appellation - Producteur  54 €» with prices sometimes pushed
# onto following lines (assigned in order to the items still waiting for one)
# ==========================================================================
BB_ITEM = re.compile(r"^(?P<y>N\.?V\.?|(?:19|20)\d{2}(?:\s*/\s*(?:19|20)\d{2})?)\s*[-–]\s*(?P<b>.+)$")
BB_PRICE = re.compile(r"\s*(\d{1,2}\s?\d{3}|\d{2,4})\s*€\s*$")


def _bb_row(venue_id, sec, y, body, price, t):
    body = re.sub(r"\b1 Cru\b", "1er Cru", body).replace("\t", "  ")
    parts = [x.strip() for x in re.split(r"\s+[-–]\s+|\s{2,}", body) if x.strip()]
    year = "-" if y.upper().startswith("N") else y[:4]
    if sec == "Champagne & bulles":
        house = parts[0] if len(parts) > 1 else _champ_house(parts[0])
        cuv = " ".join(parts[1:]) if len(parts) > 1 else parts[0][len(house or ""):]
        if house and house.startswith("Dom Pérignon"):
            house, cuv = "Dom Pérignon", (cuv + " " + house[12:]).strip()
        return _mk(venue_id, sec, _tidy("Champagne " + cuv), house, t, price, year=year)
    pi = next((i for i, x in enumerate(parts) if re.match(r"(?i)(?:domaines?|ch[âa]teau|maison|clos|famille|mas|"
                                                         r"tenuta|bodegas?|cantina)\b", x)), None)
    if pi is not None:
        prod = parts[pi]
        wine = " ".join(x for i, x in enumerate(parts) if i != pi)
        if not wine:
            wine = prod
    elif len(parts) >= 2:
        wine, prod = " ".join([parts[0]] + parts[2:]), parts[1]
        if re.search(r"\b(?:AOP|AOC|DOCG?|IGT|Italie|Californie|Napa|Pomerol|Pauillac|Margaux|Saint-[ÉE]milion|Barolo)\b",
                     parts[1]) and (not APPELLATION.match(parts[0]) or re.match(r"AO[PC]\b", parts[1])):
            prod, wine = parts[0], " ".join(parts[1:])
            if re.fullmatch(r"[\w ]+, Italie", wine):
                return None
    else:
        wine, prod = _kw_split(parts[0])
        if not prod:
            return None
    km = re.search(r"\s(?=(?:Domaine|Ch[âa]teau)\s)", prod)
    if km and km.start() > 0 and pi is None:
        wine, prod = f"{wine} {prod[:km.start()]}", prod[km.end():]
    wine = re.sub(r"\s+2(?:nd)?(?=\s|$)", "", wine)
    return _mk(venue_id, sec, _fr_wine(wine), prod, t, price, year=year)


def b06_beefbar_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Paolo: glasses, half bottles and magnums left out."""
    rows = []
    for pg in (1, 2):
        for x in (0, 595):
            sec = "Blancs" if pg == 1 and x == 0 else "Rouges" if pg == 2 else None
            skip, pend = False, []
            for l in _pdf_text(raw, True, pg, pg, (x, 0, 596, 842)).splitlines():
                t = clean_space(l)
                if not t or t == "er" or re.match(r"^Prix net|Vins bio|Vins casher", t):
                    continue
                im = BB_ITEM.match(t)
                if not im:
                    pm = re.fullmatch(r"(\d{1,2}\s?\d{3}|\d{2,4})\s*€", t)
                    if pm:
                        if pend:
                            y, body, tt, drop = pend.pop(0)
                            if not drop:
                                r = _bb_row(venue_id, sec, y, body, float(pm.group(1).replace(" ", "")), tt)
                                if r:
                                    rows.append(r)
                        continue
                    u = t.upper()
                    if re.search(r"MAGNUM|DEMI-BOUTEILLE|PETITS FORMATS|AU VERRE", u):
                        skip, pend = True, []
                    elif re.search(r"\d\s*cl|BLANCS|ROS[ÉE]S|ROUGES|ORANGE|CHAMPAGNE|BEEFBAR", u) or u.strip("- ") in (
                            "FRANCE", "ITALIE", "ÉTATS-UNIS", "ARGENTINE"):
                        skip = False if not re.search(r"1\.5l", t) else skip
                    if re.search(r"CHAMPAGNES", u):
                        sec = "Champagne & bulles"
                    elif re.search(r"VINS ROS", u):
                        sec = "Rosés"
                    elif re.search(r"VINS ORANGE", u):
                        sec = "Orange"
                    elif re.search(r"ROUGES", u):
                        sec = "Rouges"
                    elif re.match(r"^BLANCS", u):
                        sec = "Blancs"
                    continue
                im = BB_ITEM.match(l.strip())
                body = im.group("b")
                drop = skip or bool(re.search(r"37,5\s*cl|1[.,]5\s*l", body))
                pm = BB_PRICE.search(body)
                if pm:
                    body = body[:pm.start()]
                    if not drop:
                        r = _bb_row(venue_id, sec, im.group("y"), body, float(pm.group(1).replace(" ", "")), t)
                        if r:
                            rows.append(r)
                else:
                    pend.append((im.group("y"), body, t, drop))
    return rows


# ==========================================================================
# Les Enfants du Marché – La Cave (Squarespace shop): product JSON in the page,
# titles «Cuvée 2023 - Producteur - Rouge (75cl)»; sold-out items dropped
# ==========================================================================
def _sqs_products(raw: bytes) -> list[dict]:
    text = _html.unescape(raw.decode("utf-8", errors="replace"))
    dec, out, seen = json.JSONDecoder(), [], set()
    for m in re.finditer(r'\{"id":"[0-9a-f]{24}","title":', text):
        try:
            obj, _ = dec.raw_decode(text, m.start())
        except ValueError:
            continue
        if obj.get("id") in seen or "price" not in obj:
            continue
        seen.add(obj["id"])
        out.append(obj)
    return out


def b06_sqs_cave(venue_id: str, raw: bytes) -> list[WineRow]:
    """Paolo: sold-out wines, beer, cider, spirits and gift boxes left out (also merch, liqueurs, non-75 cl)."""
    rows = []
    for p in _sqs_products(raw):
        title = clean_space(p.get("title", ""))
        if p.get("soldOut") or not re.search(r"\(75\s*cl\)", title, re.I):
            continue
        if re.search(r"(?i)box|coffret|cidre|poir[ée]|bi[eè]re|cello|liqueur|ratafia|vermouth|carte cadeau|sans alcool|"
                     r"jus|eau de vie|whisk|rhum|gin\b|marc\b|fine\b", title + " " + p.get("description", "")[:200]):
            continue
        price = _price(((p.get("salePrice") if p.get("onSale") else None) or p.get("price") or {}).get("value", ""))
        t = re.sub(r"\s*\(75\s*cl\)", "", title, flags=re.I)
        parts = [x.strip() for x in re.split(r"\s+-\s+", t) if x.strip()]
        colour = None
        if parts and re.fullmatch(r"(?i)(rouge|blanc|ros[ée]|mac[ée]ration|orange|p[ée]t(?:illant|-nat)|bulles?|"
                                  r"champagne)(?:\s.*)?", parts[-1]):
            colour = parts.pop().split()[0].lower()
        tail = re.search(r"\s+(ROUGE|BLANC|ROS[ÉE]|ORANGE)$", t)
        if not colour and tail:
            colour = tail.group(1).lower()
        if len(parts) < 2:
            continue
        cuv, prod = parts[0], re.sub(r"\s+(?:ROUGE|BLANC|ROS[ÉE]|ORANGE)$", "", parts[1])
        ym = re.search(r"\b((?:19|20)\d{2})\b", cuv)
        wine = _tidy(re.sub(r"\b(?:19|20)\d{2}\b", "", cuv))
        desc = re.sub(r"<[^>]+>", " ", p.get("description", ""))
        cat = colour or ""
        sec = ("Champagne & bulles" if re.search(r"champ|p[ée]t|bulle", cat) or re.search(r"(?i)champagne|p[ée]tillant|"
                                                                                            r"p[ée]t[- ]nat", desc) else
               "Orange" if re.search(r"mac|orange", cat) else
               "Rosés" if cat.startswith("ros") else
               "Blancs" if cat.startswith("blanc") else "Rouges" if cat.startswith("rouge") else
               _colour(desc) or "?")
        rm = re.search(r"R[ée]gion\s*:\s*([^<\n]+?)\s*(?:$|Cépage|Vin )", desc)
        gm = re.search(r"C[ée]page\s*s?\s*:\s*([^\n]+?)\s*(?:R[ée]gion|$)", desc)
        rows.append(_mk(venue_id, sec, wine, prod, title, price, year=ym.group(1) if ym else "-",
                        region=clean_space(rm.group(1)) if rm else None,
                        grapes=clean_space(gm.group(1)) if gm else None))
    return rows


# ==========================================================================
# Le Cotte Rôti: Google Sheet exported as CSV (wine, producer, price)
# ==========================================================================
APP_PREFIX = re.compile(r"^(?:AOC|AOP|DOC|DOCG|DO|IGT)\s+", re.I)


def _fr_wine(s: str) -> str:
    s = re.sub(r'"{2,}', '"', s)
    s = re.sub(r'"\s*([^"]*?)\s*"', r"«\1»", s).replace('"', "")
    s = APP_PREFIX.sub("", _no_year(re.sub(r"(?<=\d{4})/\d{2}\b", "", s)))
    s = re.sub(r"^VDF\b", "Vin de France", re.sub(r",\s*«", " «", s))
    return _tidy(s.replace(' "', ' «').replace('" ', '» ').replace('"', '»').replace("«»", ""))


def b06_cotte_roti_csv(venue_id: str, raw: bytes) -> list[WineRow]:
    """Bottles start at «LES VINS BLANCS»; above are glasses, aperitifs and softs. Colour from the
    «LES VINS …»/«CHAMPAGNE» headings, or the « - Rouge/Blanc» suffix (Spain, Italy). NC/EV (no price) skipped."""
    rows = []
    colour = None
    region = None
    for r in csv.reader(io.StringIO(raw.decode("utf-8", errors="replace"))):
        r = [clean_space(x) for x in r] + ["", "", ""]
        name, prod, price = r[0], r[1], r[2]
        if not name:
            continue
        if not prod and (not price or price.lower() == "75cl"):
            up = name.upper()
            if up.startswith("LES VINS"):
                colour = _colour(name)
            elif colour and up.startswith("CHAMPAGNE") and not price:   # «CHAMPAGNE,,75cL» = Coteaux champenois
                colour, region = "Champagne & bulles", "Champagne"
            elif colour:
                region = name.title()
            continue
        if not colour or not re.fullmatch(r"\d{1,5}(?:[.,]\d{1,2})?", price):
            continue
        sec = colour
        m = re.search(r"\s+-\s+(Rouge|Blanc|Rosé)\s*$", name, re.I)
        if m:
            sec, name = _colour(m.group(1)) or sec, name[:m.start()]
        if BIG_FMT.search(name) or HALF_FMT.search(name):
            continue
        m = YEAR_RX.search(name)
        rows.append(_mk(venue_id, sec, _fr_wine(name), prod, " | ".join(r[:3]), _price(price),
                        year=m.group(0) if m else "-", region=region))
    return rows


REGION_IMPORTERS = {
    "b06_sqs_cave": b06_sqs_cave,
    "b06_beefbar_pdf": b06_beefbar_pdf,
    "b06_galerie_pdf": b06_galerie_pdf,
    "b06_tonneau_pdf": b06_tonneau_pdf,
    "b06_coq_pdf": b06_coq_pdf,
    "b06_anahi_pdf": b06_anahi_pdf,
    "b06_bourguignon_pdf": b06_bourguignon_pdf,
    "b06_bombance_html": b06_bombance_html,
    "b06_sacreefleur_html": b06_sacreefleur_html,
    "b06_plumes_html": b06_plumes_html,
    "b06_frida_pdf": b06_frida_pdf,
    "b06_vinmaree_pdf": b06_vinmaree_pdf,
    "b06_joulie_pdf": b06_joulie_pdf,
    "b06_gaston_html": b06_gaston_html,
    "b06_peintre_html": b06_peintre_html,
    "b06_brass_pdf": b06_brass_pdf,
    "b06_lazare_pdf": b06_lazare_pdf,
    "b06_rooster_pdf": b06_rooster_pdf,
    "b06_year_dash_pdf": b06_year_dash_pdf,
    "b06_gallopin_pdf": b06_gallopin_pdf,
    "b06_richer_ld": b06_richer_ld,
    "b06_mermoz_pdf": b06_mermoz_pdf,
    "b06_bonhomme_pdf": b06_bonhomme_pdf,
    "b06_simone_pdf": b06_simone_pdf,
    "b06_petite_tour_html": b06_petite_tour_html,
    "b06_pierre_sang_pdf": b06_pierre_sang_pdf,
    "b06_cave_villiers_pdf": b06_cave_villiers_pdf,
    "b06_chez_monsieur_pdf": b06_chez_monsieur_pdf,
    "b06_maggie_pdf": b06_maggie_pdf,
    "b06_cotte_roti_csv": b06_cotte_roti_csv,
    "b06_menuonline_halle": b06_menuonline_halle,
    "b06_menuonline_dome": b06_menuonline_dome,
}
REGION_FETCHERS: dict = {
    "b06_pages": pages_fetch,          # 'url1 | url2' -> one JSON blob (shops.pages_fetch)
}
