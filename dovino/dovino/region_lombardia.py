"""Importers and fetchers for the Lombardy (outside Milan) census.

Same contract as the other importer modules: every importer is
``fn(venue_id, raw) -> list[WineRow]`` (``REGION_IMPORTERS``), every fetcher
``fn(list_url) -> bytes`` (``REGION_FETCHERS``). Fetchers use the honest UA of
fetch.py, check robots.txt for every URL, wait at least 1.5 s between two
requests to the same host (or the site's Crawl-delay when it asks for more),
and give up on bot-challenge / login pages instead of working around them.

Most venues run on a shop platform already covered by shops.py; the parsers
here are *generic* variants that fix what the Lombardy shops break:

- ``shopify_lom``: Shopify, with the vendor ignored when it is the shop itself
  or a placeholder ("Nessuno", "menu food"), and food / gift / bulk products
  dropped;
- ``woo_store_lom`` (+ fetcher ``woo_store_lom``): WooCommerce Store API, also
  for shops installed in a sub-folder (``/negozio/``, multisite), producer
  taken from attributes, brands, a category/tag found in the title, a
  'Wine - Producer' suffix, an upper-case prefix or a prefix repeated across
  the shop;
- ``presta_lom``: PrestaShop themes without ``.product-brand`` /
  ``.product-price`` (price in ``span.price``);
- ``tiles`` importers for custom catalogues (one config per platform) over the
  generic paginated fetcher ``tile_pages``;
- PDF parsers: ``column_table_pdf`` (producer / wine / vintage / size / price
  columns, cells wrapped on several lines) and ``producer_heading_pdf``
  (producer heading, then one wine per line ending with the price);
- ``header_table`` (HTML tables with a 'Vino / Produttore / Prezzo' header) and
  ``tasto_menu`` (qr.tasto.io wine lists).

Wine only: spirits, beer, food, bulk wine, gift boxes, tastings are skipped.
"""
from __future__ import annotations

import html as htmllib
import json
import re
import subprocess
import tempfile
import time
from collections import Counter
from urllib.parse import urljoin, urlparse

import requests

from .fetch import UA, TIMEOUT, allowed_by_robots, _robots
from .model import WineRow
from .roma import ProducerSplitter, _guess_row, _is_wine_word, _strip_abv
from .shops import (_producer_from_text, _producer_lexicon, _plausible_producer, _title_core, DASH_SPLIT, GENERIC_WORDS, LINK_WORDS, MAX_PAGES, PAUSE, YEAR_ONLY, FORMAT_ONLY, Blocked,
                    CHALLENGE_RX, _format, _is_not_wine, _is_region, _looks_like_wine, _norm, _row,
                    _section_from_words, _shopify_products, _soup, _text)
from .textutil import clean_space, find_vintage, parse_price

# ==========================================================================
# Polite HTTP
# ==========================================================================
_last_hit: dict[str, float] = {}


def _wait(url: str) -> None:
    """>= PAUSE s since the last request to the same host, or the Crawl-delay."""
    p = urlparse(url)
    host = f"{p.scheme}://{p.netloc}"
    rp = _robots.get(host)
    delay = PAUSE
    try:
        cd = rp.crawl_delay(UA) if rp else None
        if cd:
            delay = max(delay, float(cd))
    except Exception:          # noqa: BLE001 - malformed robots.txt
        pass
    last = _last_hit.get(host)
    if last is not None:
        left = delay - (time.time() - last)
        if left > 0:
            time.sleep(left)
    _last_hit[host] = time.time()


def _get(url: str, session: requests.Session, challenge_retry: bool = True) -> requests.Response:
    """GET with robots.txt, pacing and one slow retry on a 'One moment, please' page."""
    if not allowed_by_robots(url):
        raise Blocked(f"robots.txt disallows {url}")
    for attempt in range(2):
        _wait(url)
        r = session.get(url, headers={"User-Agent": UA}, timeout=TIMEOUT)
        if r.status_code in (401, 403, 429):
            raise Blocked(f"HTTP {r.status_code} for {url}")
        ctype = r.headers.get("content-type", "")
        if "html" in ctype and CHALLENGE_RX.search(r.text[:20000]) and len(r.text) < 60000:
            if attempt == 0 and challenge_retry:
                time.sleep(20)
                continue
            raise Blocked(f"bot challenge page at {url}")
        return r
    raise Blocked(f"bot challenge page at {url}")


def _decode(r: requests.Response) -> str:
    if r.encoding and "charset" in r.headers.get("content-type", "").lower():
        return r.content.decode(r.encoding, errors="replace")
    try:
        return r.content.decode("utf-8")
    except UnicodeDecodeError:
        return r.content.decode("cp1252", errors="replace")


def _split_urls(list_url: str) -> list[str]:
    return [u.strip() for u in list_url.split("|") if u.strip()]


# ==========================================================================
# Shared: not-wine filters and producer resolution
# ==========================================================================
# Products of mixed shops that are not a single bottle of wine.
EXTRA_NOT_WINE = re.compile(
    r"\bsfus[oi]\b|bag[\s-]?in[\s-]?box|\bbib\b|spritz|vendita interna|\bcest[oi]\b|\bbox\b|"
    r"^\s*\d+\s*(?:bottiglie|bt|bts|pz)\b|\bconf\.?\s*da\s*\d|\bda\s+\d+\s+bottiglie|\(\s*\d+\s*(?:bottiglie|bt)\b|\b\d+\s*x\s*\d+(?:[.,]\d+)?\s*(?:cl|l|lt)\b|"
    r"\bconfezion|\bgift\b|\bbuono\b|\bmenu\b|prenota|\bservizi|wine bar|\bfood\b|tabella|\bpat[eè]\b|"
    r"\bdegustazion|\bvoucher\b|\bimballo|\bimballi|\bpackaging\b|\bshopper\b|\bborsa\b|\bcassa da\b|"
    r"\bselezione di \d|\bofferta\b|\bkit\b|\bset\b|\bsidro\b|\bcider\b|analcolic|\bzero alcol|dealcolat|"
    r"alco(?:o|h)l[\s-]?free|senza alcol|\bbevanda\b|\bsake\b|\bsakè\b|\btè\b|\btea\b|\bsciroppo|\bsucco|\bbibit|\bacqua\b|\bcaff[eè]\b|"
    r"\bwhisky|\bgin\b|\brum\b|\bvodka\b|\bgrapp|\bamaro\b|\bliquor|\bbrandy\b|\bcognac\b|\barmagnac\b|\bcalvados\b|"
    r"\bbirr[ae]\b|\bbeer\b|\bale\b|\bipa\b|\blager\b|\bvermouth\b|\bbitter\b|\btequila\b|\bmezcal\b",
    re.I)

# Category / tag / type names that mark non-wine (or bulk) products.
NOT_WINE_CAT = re.compile(
    r"sfus|bag ?in ?box|distillat|superalcol|spirit|liquor|grapp|whisk|\brum\b|\bgin\b|vodka|cognac|armagnac|"
    r"brandy|amar[io]\b|birr|beer|food|gastronom|aliment|olio|aceto|dolci e|biscott|cioccolat|regal|gift|"
    r"confezion|accessor|bicchier|calic|corsi|eventi|degustaz|servizi|menu|wine bar|cose buone|vendita interna|"
    r"soft|acqua|caff|sidro|analcol|senza alcol|alcohol.free|packaging|imball|cestin|box|offert[ae] speciali|tabacc|cereal|farin|"
    r"pasta|conserv|salum|formagg|miele|confettur|tisan|t[eè]\b|fungh|essicc|tartuf|risott|polent|pizzoccher|"
    r"bresaol|grano|farina|sughi|spezie|snack|dolciari", re.I)

WINE_CAT = re.compile(r"\bvin[oi]\b|wine|champagne|spumant|bollicin|franciacorta|trento|metodo classico|"
                      r"\bross[oi]\b|\bbianch?[oi]\b|rosat|ros[eé]\b|passit|dessert|orange|macerat|cr[eé]mant|"
                      r"prosecco|magnum|grandi formati", re.I)

NOT_PRODUCERS = {
    "italia", "francia", "spagna", "estero", "vini", "vino", "wine", "wines", "shop", "promo", "offerte",
    "novita", "novità", "nessuno", "none", "n/a", "na", "vari", "varie", "altro", "default", "bio", "biologico",
    "natural", "naturali", "rossi", "bianchi", "rosati", "spumanti", "bollicine", "champagne", "dolci",
    "passiti", "magnum", "grandi formati", "vini rossi", "vini bianchi", "vini rosati", "vino rosso", "vino bianco",
    "vino rosato", "rosso", "bianco", "rosato", "orange", "liquori", "vintage", "annate", "vecchie annate",
}


DENOM_START = re.compile(r"^(?:porto|marsala|sherry|madeira|lacryma|costa d|vin santo|moscato|passito|bonarda|lambrusco|"
                         r"romagna|langhe|roero|alta langa|morellino|lago di|vino nobile|valtellina|franciacorta|trento|alto adige|sudtirol|s[uü]dtirol|bolgheri|"
                         r"montalcino|chianti|etna|soave|lugana|prosecco|barolo|barbaresco|amarone|brunello|cerasuolo|"
                         r"montepulciano|primitivo|negroamaro|vermentino|cannonau|nebbiolo|barbera|dolcetto|sangiovese|"
                         r"pinot|chardonnay|sauvignon|merlot|cabernet|syrah|riesling|gew[uü]rz|muller|m[uü]ller|"
                         r"rosso|bianco|rosato|cuv[eé]e|brut|extra|dosaggio|pas dos|blanc|igt|doc|docg|inferno|sassella|grumello|"
                         r"valgella|sforzat|sfursat|valdobbiadene|corvina|recioto|ripasso|valpolicella|gavi|"
                         r"verdicchio|greco|fiano|falanghina|aglianico|taurasi|sagrantino|trebbiano)\b", re.I)


def _bad_producer(p: str | None) -> bool:
    if not p:
        return True
    n = _norm(clean_space(p)).strip(" .-")
    if n in NOT_PRODUCERS or _is_region(n) or len(n) < 2:
        return True
    if re.search(r"\b(doc|docg|igt|igp|aoc|dop)\b", n) or re.fullmatch(r"[\d\s.,%/-]+", n):
        return True
    if re.search(r"\bvin[oi] (ross|bianc|rosat|dolc)|spumant|enoteca|^vini\b|\bshop\b|custodia|cassa|astucc|"
                 r"\blegno\b|confezion|cofanetto|\bbox\b|\bpromo|sconto|offert", n):
        return True
    return False


def _bad_guess(p: str) -> bool:
    """Extra check for guessed producers (prefix/suffix learnt from the shop)."""
    return _bad_producer(p) or bool(DENOM_START.match(_norm(p))) or not _plausible_producer(p)


def _strip_words(text: str, words: str) -> str:
    """Remove the producer from the title ('Ceretto Brunate Barolo' -> 'Brunate Barolo')."""
    if not words:
        return text
    rx = r"(?<![\w’'])" + r"[\s.\-’']*".join(map(re.escape, re.split(r"[\s.\-’']+", words.strip(" .")))) + r"(?![\w’'])"
    hits = list(re.finditer(rx, text, flags=re.I))
    if not hits:
        return text
    m = hits[0] if len(hits) == 1 else hits[-1]
    out = clean_space(text[:m.start()] + " " + text[m.end():])
    out = clean_space(re.sub(r"^[\s\-–—|,:.]+|[\s\-–—|,:]+$", "", out))
    return out if re.search(r"[A-Za-zÀ-ÿ]{2}", out) else text


TRAIL_JUNK = re.compile(r"\s*(?:\b(?:ast(?:ucciat[oa])?|astuccio|cassa legno|cassetta legno|in cassa|"
                        r"c(?:on)?\s+astuccio|confezione)\b\.?|\b(?:cl|lt?)\.?\s*\d+(?:[.,]\d+)?|"
                        r"(?<![\d.,])\d{1,3}(?:[.,]\d+)?\s*(?:cl|lt?|ml)\b\.?)\s*", re.I)


def _clean_wine(w: str) -> str:
    w = TRAIL_JUNK.sub(" ", _strip_abv(w))
    w = re.sub(r"\(\s*\)", " ", w)
    return clean_space(re.sub(r"^[\s\-–—|,:.•∙·]+|[\s\-–—|,:•∙·]+$", "", clean_space(w)))


UPPER_TOK = re.compile(r"^[A-ZÀ-ÝŒ][A-ZÀ-ÝŒ'’.&\-]*$")


def _upper_prefix(title: str) -> str | None:
    """'BOLLINGER Champagne Côte aux Enfants' -> 'BOLLINGER' (an all-caps run
    followed by a mixed-case word; generic words like CHAMPAGNE end the run)."""
    toks = title.split()
    i = 0
    while i < len(toks) and UPPER_TOK.match(toks[i]) and (_norm(toks[i]) not in GENERIC_WORDS
                                                          or _norm(toks[i]) in LINK_WORDS):
        i += 1
    while i > 0 and _norm(toks[i - 1]) in LINK_WORDS:
        i -= 1
    if i == 0 or i >= len(toks):
        return None
    if not re.search(r"[a-zà-ÿ]", toks[i]):        # next word is not mixed case: the whole title is caps
        return None
    if _norm(toks[i]) in LINK_WORDS:                # 'CORTE di CAMA ...': a name, not 'PRODUCER Wine'
        return None
    if sum(len(t) for t in toks[:i]) < 3:
        return None
    return " ".join(toks[:i])


def _upper_suffix(title: str) -> str | None:
    """'Valtellina Sforzato "Ca' Rizzieri" 2019 RAINOLDI' -> 'RAINOLDI'."""
    t = re.sub(r"\s*\b(?:19|20)\d{2}\b\s*$", "", title.strip())
    toks = t.split()
    i = len(toks)
    while i > 0 and UPPER_TOK.match(toks[i - 1]) and _norm(toks[i - 1]) not in GENERIC_WORDS \
            and not re.fullmatch(r"(?:DOCG?|IGT|IGP|AOC|DOP|[IVX]+)", toks[i - 1]):
        i -= 1
    if i == len(toks) or i == 0 or not re.search(r"[a-zà-ÿ]", " ".join(toks[:i])):
        return None
    cand = " ".join(toks[i:])
    return cand if len(cand.replace(" ", "")) >= 3 else None


SEP_SPLIT = re.compile(r"\s+[-•∙·|]\s+|\s*[–—•∙]\s*")
GLUED_DASH = re.compile(r"(?<=[\w.)’'\"”])\s?[-–]\s?(?=[A-ZÀ-Ý])")


def _dash_parts(title: str) -> list[str]:
    title = re.sub(r"(?:\s*[-–—•∙]\s*){2,}", " - ", _clean_wine(title))
    parts = [p.strip() for p in SEP_SPLIT.split(title) if p.strip()]
    return [p for p in parts if not (YEAR_ONLY.match(p) or FORMAT_ONLY.match(p))] or parts


def dash_side(titles: list[str]) -> str | None:
    """Which end of 'A - B - C' titles is the producer in this shop: the end
    whose values repeat more across products ('first' / 'last')."""
    first, last = Counter(), Counter()
    for t in titles:
        parts = _dash_parts(t)
        if len(parts) >= 2:
            first[_norm(parts[0])] += 1
            last[_norm(parts[-1])] += 1
    rep_f = sum(k for k in first.values() if k >= 2)
    rep_l = sum(k for k in last.values() if k >= 2)
    if max(rep_f, rep_l) < 5:
        return None
    return "first" if rep_f > 1.5 * rep_l else "last" if rep_l > 1.5 * rep_f else None


def _dash_producer(title: str, cands: list[str], side: str | None = None) -> tuple[str, str | None]:
    """'Wine - Producer', 'Wine 2018-Producer' (glued), 'Producer - Wine' when the
    first part is a known candidate."""
    title = re.sub(r"(?:\s*[-–—•∙]\s*){2,}", " - ", title)
    parts = [p.strip() for p in SEP_SPLIT.split(title) if p.strip()]
    parts = [p for p in parts if not (YEAR_ONLY.match(p) or FORMAT_ONLY.match(p))] or parts
    if len(parts) >= 2:
        # 'GIRLAN - Vigneti delle Dolomiti IGT - Rosso "448"': the shop puts the producer first
        head = re.sub(r"\s*\(.*?\)\s*", " ", parts[0]).strip()
        if side == "first" and not _bad_producer(head) and _norm(head) not in GENERIC_WORDS:
            return " - ".join(parts[1:]), head
        for i in range(len(parts) - 1, 0, -1):
            cand = parts[i]
            if _bad_producer(cand) or len(cand.split()) > 6 or _norm(cand) in GENERIC_WORDS:
                continue
            return " - ".join(parts[:i] + parts[i + 1:]), cand
    m = None
    for m in GLUED_DASH.finditer(title):
        pass
    if m:
        left, right = title[:m.start()].strip(), title[m.end():].strip()
        right_ok = any(_norm(right) in _norm(c) or _norm(c) in _norm(right) for c in cands) or \
            re.search(r"(?:\b(?:19|20)\d{2}|\d\s?l\.?|\bdocg?|\bigt|\.)$", left, re.I)
        if right_ok and len(left.split()) >= 1 and not _bad_producer(right) and len(right.split()) <= 6:
            return left, right
    return title, None


AFTER_YEAR = re.compile(r"\b(?:19|20)\d{2}\s+(?:(?:D\.?O\.?C\.?G?\.?|I\.?G\.?[TP]\.?|DOP|AOC)\s+)?(?:[“\x22«][^”\x22»]+[”\x22»]\s+)?"
                        r"(?P<p>[A-ZÀ-Ý][\w’'.&\- ]+?)\s*(?:\(.*\))?\s*(?:\d+[.,]?\d*\s*(?:lt?|cl|ml)\.?)?\s*$")


UPPER_AFTER_YEAR = re.compile(r"\b(?:19|20)\d{2}\s+(?P<p>(?:[A-ZÀ-Ý][A-ZÀ-Ý'’.&\-]+\s+){1,4})(?=[A-ZÀ-Ý]?[a-zà-ÿ])")


def _upper_after_year(title: str) -> str | None:
    """'GRUMELLO 2021 NOBILI Vino Rosso Valt.Sup.Docg' -> 'NOBILI'."""
    m = UPPER_AFTER_YEAR.search(title)
    if not m:
        return None
    p = clean_space(m.group("p"))
    toks = p.split()
    while toks and (_norm(toks[-1]) in GENERIC_WORDS or re.fullmatch(r"DOCG?|IGT|IGP|AOC|DOP", toks[-1])):
        toks.pop()
    p = " ".join(toks)
    return p if len(p) >= 3 and not _bad_producer(p) else None


def _after_year(title: str) -> str | None:
    """'“Solaia” Toscana I.G.T. 2019 Marchesi Antinori 0,75 lt' -> 'Marchesi Antinori'."""
    m = AFTER_YEAR.search(title)
    if not m:
        return None
    p = clean_space(m.group("p"))
    words = [w for w in re.split(r"[\s.]+", _norm(p)) if w]
    if not words or all(w in GENERIC_WORDS or w in LINK_WORDS for w in words) or _bad_producer(p):
        return None
    if re.search(r"\b(?:magnum|riserva|brut|edizione|release|sbocc|mgm|astucc|cassa|annata)\b", p, re.I):
        return None
    return p


def _candidate_in_title(title: str, cands: list[str]) -> str | None:
    """Longest category/tag name that appears in the title as whole words."""
    best = None
    nt = " " + re.sub(r"[^\w]+", " ", _norm(title)) + " "
    for c in cands:
        if _bad_producer(c) or not c[:1].isalpha():
            continue
        nc = re.sub(r"[^\w]+", " ", _norm(c)).strip()
        if not nc or nc in GENERIC_WORDS or all(w in GENERIC_WORDS or w in LINK_WORDS for w in nc.split()):
            continue
        if len(nc.split()) > 5 or len(nc) >= len(nt.strip()) - 3:
            continue
        if all(_is_wine_word(w) or w in LINK_WORDS for w in c.split()):
            continue                    # a grape / appellation category ('Nero d'Avola')
        if f" {nc} " in nt and (best is None or len(nc) > len(best[1])):
            best = (c, nc)
    return best[0] if best else None


def _unesc(x: str | None) -> str | None:
    return htmllib.unescape(htmllib.unescape(x)) if x else x


def _explicit_ok(explicit: str | None, title: str) -> bool:
    if not explicit or _bad_producer(explicit) or len(explicit.split()) > 6:
        return False
    if _norm(explicit) == _norm(title) or re.search(r"\d\s*(?:l|lt|cl)\b", explicit, re.I):
        return False
    if re.search(r"\s[–—-]\s|\w-[A-ZÀ-Ý]{3,}", explicit) and explicit.isupper() or DENOM_START.match(_norm(explicit)):
        return False                     # the shop put (part of) the title in the brand field
    return True


def _resolve(title: str, explicit: str | None, cands: list[str], splitter: ProducerSplitter | None,
             tags: list[str] | None = None, desc: str = "", side: str | None = None,
             lex: tuple[set, set] | None = None) -> tuple[str, str | None, bool]:
    """-> (wine, producer, guessed). cands: category names that may be producers."""
    explicit = _unesc(explicit)
    cands = [_unesc(c) for c in cands]
    title = _clean_wine(re.sub(r"(?i)\b(?:mgm|mg)\b", "Magnum", title))
    if _explicit_ok(explicit, title):
        in_title = _norm(explicit).split()[0] in _norm(title)
        if not in_title:
            w, p = _dash_producer(title, cands)
            if p:                       # the title names another producer: trust the title
                return _clean_wine(w), p, False
        return _clean_wine(_strip_words(title, explicit)), clean_space(explicit), False
    if re.search(r"\s[–—•∙·|]\s|\s-\s", title):
        wine, prod = _dash_producer(title, cands, side)
        if prod:
            full = next((c for c in cands if not _bad_producer(c) and _norm(prod) in _norm(c)), None)
            return _clean_wine(wine), full or prod, False
    c = _candidate_in_title(title, cands) or _candidate_in_title(title, tags or [])
    if c:
        return _clean_wine(_strip_words(title, c)), c, False
    wine, prod = _dash_producer(title, cands)
    if prod:
        full = next((c for c in cands if not _bad_producer(c) and _norm(prod) in _norm(c)), None)
        return _clean_wine(wine), full or prod, False
    up = _upper_prefix(title)
    if up:
        return _clean_wine(title[len(up):]), up, False
    ay = _after_year(title) or _upper_after_year(title)
    if ay:
        return _clean_wine(_strip_words(title, ay)), ay, False
    up = _upper_suffix(title)
    if up:
        return _clean_wine(_strip_words(title, up)), up, False
    if not re.search(r"[a-zà-ÿ]", title):
        return _clean_wine(title), None, False   # all capitals: no reliable way to tell the producer
    if lex:
        toks = _title_core(title)
        for n in range(min(4, len(toks) - 1), 0, -1):
            suf, pre = " ".join(toks[-n:]), " ".join(toks[:n])
            if suf in lex[1] and not _bad_guess(suf) and \
                    not re.search(r"(?:&|\b(?:et|di|de|du|des|della|del|e))\s*$", " ".join(toks[:-n]), re.I):
                return _clean_wine(_strip_words(title, suf)), suf, True
            if pre in lex[0] and not _bad_guess(pre):
                return _clean_wine(_strip_words(title, pre)), pre, True
    if desc:
        w, p = _producer_from_text(title, desc)
        if p and not _bad_guess(p):
            return _clean_wine(_strip_words(title, p)), p, True
    if splitter is not None:
        p = splitter._repeated_prefix(title.split())
        if p and len(p) < len(title.split()):
            prod = " ".join(p)
            if not _bad_guess(prod):
                return _clean_wine(title[len(prod):] if title.startswith(prod) else _strip_words(title, prod)), prod, True
    return _clean_wine(title), None, False


def _cl_to_ml(s: str) -> str:
    """'Cl.150' / 'CL 75' / 'Mgm' -> '1500 ml' / '750 ml' / 'Magnum' (so that _format reads them)."""
    s = re.sub(r"(?i)\bcl\.?\s*(\d+(?:[.,]\d+)?)\b",
               lambda m: f" {int(round(float(m.group(1).replace(',', '.')) * 10))} ml", s)
    return re.sub(r"(?i)\b(?:mgm|mg)\b", "Magnum", s)



def _skip_product(title: str, cats: list[str]) -> bool:
    if EXTRA_NOT_WINE.search(title) or _is_not_wine(title):
        return True
    if _format(title) == 700:
        return True
    wine_cat = any(WINE_CAT.search(c) for c in cats)
    if any(NOT_WINE_CAT.search(c) for c in cats) and not wine_cat:
        return True
    if cats and any(re.search(r"sfus|bag ?in ?box|regal|gift|cesti", c, re.I) for c in cats):
        return True
    return False


# ==========================================================================
# 1. Shopify
# ==========================================================================
def shopify_lom(venue_id: str, raw: bytes) -> list[WineRow]:
    """Shopify /products.json blob (fetcher ``shopify`` of shops.py).

    The vendor is the producer unless it is the shop itself: a vendor on more
    than 40% of the products, a placeholder, or a non-producer word. Then the
    producer comes from the title ('Wine – PRODUCER', 'PRODUCER Wine', a
    trailing upper-case name) or a prefix shared by several products."""
    prods = _shopify_products(raw)
    vend = Counter(clean_space(p.get("vendor") or "") for p in prods)
    shop_vendors = {v for v, k in vend.items() if v and k > 0.4 * len(prods) and len(prods) > 20}
    splitter = ProducerSplitter([clean_space(p["title"]) for p in prods])
    side = dash_side([clean_space(p["title"]) for p in prods])
    rows: list[WineRow] = []
    for p in prods:
        title = clean_space(p["title"])
        ptype = clean_space(p.get("type") or "")
        tags = p.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",")]
        vendor = clean_space(p.get("vendor") or "")
        cats = [ptype] if ptype else []
        if _skip_product(title, cats) or (ptype and NOT_WINE_CAT.search(ptype) and not WINE_CAT.search(ptype)):
            continue
        if any(re.fullmatch(r"(?:menu (?:food|drink)|idee regalo|food|distillati|birra|gin|liquori)", _norm(t)) for t in tags):
            continue
        if not _looks_like_wine(ptype, " ".join(tags), title, (p.get("body") or "")[:300]):
            continue
        explicit = None if (vendor in shop_vendors or _bad_producer(vendor) or _norm(vendor) == _norm(ptype)) else vendor
        wine, producer, guessed = _resolve(title, explicit, [], splitter, side=side)
        section = _section_from_words(ptype)
        if section == "Vini":
            section = _section_from_words(title, " ".join(tags))
        for v in p.get("variants") or [{"title": "Default Title", "price": None}]:
            vt = clean_space(v.get("title") or "")
            if re.search(r"\b(?:\d+|sei|tre)\s*(?:bottiglie|bt|x)\b|cartone|cassa da", vt, re.I):
                continue                              # multi-bottle variants
            extra = "" if vt.lower() in ("default title", "") else vt
            price = parse_price(v.get("price") or "") or None
            vsrc = extra if find_vintage(extra) else title
            r = _row(venue_id, section, wine + (f" ({extra})" if extra and not find_vintage(extra) else ""),
                     producer, f"{title} | {vendor} | {ptype} | {vt} | {v.get('price')}",
                     price=price, vintage_src=vsrc, fmt_src=_cl_to_ml(f"{title} {extra}"))
            rows.append(_guess_row(r, guessed))
    return rows


# ==========================================================================
# 2. WooCommerce Store API (also in a sub-folder)
# ==========================================================================
def _woo_base(list_url: str) -> str:
    """Store API root: the WordPress folder of the shop.

    https://x.it/negozio/categoria-prodotto/enoteca/ -> https://x.it/negozio
    https://vinadoo.com/enotecacattaneo/negozio/     -> https://vinadoo.com/enotecacattaneo
    https://x.it/shop/  or  https://x.it/            -> https://x.it
    Give the WordPress root itself for any other layout."""
    p = urlparse(list_url)
    path = p.path
    m = re.search(r"/(?:categoria-prodotto|product-category)/", path)
    if m:
        path = path[:m.start()]
    else:
        path = re.sub(r"/(?:negozio|shop|store|prodotti|products)/?$", "", path.rstrip("/") + "/")
    path = path.rstrip("/")
    return f"{p.scheme}://{p.netloc}{path}"


def woo_store_lom_fetch(list_url: str) -> bytes:
    """Every product of a WooCommerce shop through the public Store API."""
    base = _woo_base(list_url) + "/wp-json/wc/store/v1/products"
    out = []
    s = requests.Session()
    for page in range(1, MAX_PAGES + 1):
        r = _get(f"{base}?per_page=100&page={page}", s)
        if r.status_code == 400:
            break
        r.raise_for_status()
        if "json" not in r.headers.get("content-type", ""):
            raise Blocked(f"Store API answered with {r.headers.get('content-type')}")
        prods = json.loads(r.content.decode("utf-8-sig"))
        if not prods:
            break
        for x in prods:
            out.append({
                "name": htmllib.unescape(x.get("name") or ""),
                "permalink": x.get("permalink"),
                "price": x.get("prices", {}).get("price"),
                "minor": x.get("prices", {}).get("currency_minor_unit", 2),
                "categories": [htmllib.unescape(c["name"]) for c in x.get("categories", [])],
                "tags": [htmllib.unescape(t["name"]) for t in x.get("tags", [])],
                "brands": [htmllib.unescape(b["name"]) for b in x.get("brands", []) or []],
                "attributes": {a["name"]: [htmllib.unescape(t["name"]) for t in a.get("terms", [])]
                               for a in x.get("attributes", [])},
                "short": _text(x.get("short_description"))[:500],
                "desc": _text(x.get("description"))[:800],
                "in_stock": x.get("is_in_stock"),
            })
        if len(prods) < 100:
            break
    return json.dumps({"source": base, "products": out}, ensure_ascii=False).encode()


PRODUCER_ATTR = re.compile(r"produttor|cantina|azienda|producer|winery|brand|marca|maison|domaine|marchio", re.I)
VINTAGE_ATTR = re.compile(r"annata|vintage|anno", re.I)
FORMAT_ATTR = re.compile(r"formato|capacit|size|bottiglia|volume", re.I)


def woo_store_lom(venue_id: str, raw: bytes) -> list[WineRow]:
    prods = json.loads(raw)["products"]
    splitter = ProducerSplitter([clean_space(p["name"]) for p in prods])
    side = dash_side([clean_space(p["name"]) for p in prods])
    lex = _producer_lexicon([_clean_wine(clean_space(p["name"])) for p in prods])
    rows = []
    for p in prods:
        name = clean_space(p["name"])
        cats = p.get("categories") or []
        tags = p.get("tags") or []
        if _skip_product(name, cats):
            continue
        attrs = p.get("attributes") or {}
        if not _looks_like_wine(" ".join(cats), name, " ".join(tags),
                                " ".join(k + " " + " ".join(v) for k, v in attrs.items())):
            continue
        explicit = None
        vintage_txt = fmt_txt = ""
        for k, v in attrs.items():
            if PRODUCER_ATTR.search(k) and v:
                explicit = v[0]
            elif VINTAGE_ATTR.search(k) and v:
                vintage_txt = v[0]
            elif FORMAT_ATTR.search(k) and v:
                fmt_txt = v[0]
        if not explicit and p.get("brands"):
            explicit = p["brands"][0]
            if re.search(r"\s[–—-]\s", explicit):        # brand = 'WINE TITLE – Producer'
                explicit = re.split(r"\s[–—-]\s", explicit)[-1].strip()
        short_tags = [t for t in tags if len(t.split()) <= 3 and not find_vintage(t)]
        wine, producer, guessed = _resolve(name, explicit, cats, splitter, short_tags,
                                           p.get("short", "") + " " + p.get("desc", ""), side, lex)
        price = None
        if p.get("price"):
            price = int(p["price"]) / (10 ** int(p.get("minor") or 2)) or None
        section = _section_from_words(" ".join(cats))
        if section == "Vini":
            section = _section_from_words(name, p.get("short", ""))
        vsrc = name if find_vintage(name) else vintage_txt
        r = _row(venue_id, section, wine, producer, f"{name} | {', '.join(cats)} | {p.get('price')}",
                 price=price, vintage_src=vsrc, fmt_src=_cl_to_ml(f"{name} {fmt_txt}"))
        rows.append(_guess_row(r, guessed))
    return rows


# ==========================================================================
# 3. PrestaShop themes without product-brand / product-price
# ==========================================================================
def presta_lom(venue_id: str, raw: bytes) -> list[WineRow]:
    """PrestaShop miniatures (blob of shops.prestashop_fetch): title in
    .product-title, price in span.price, producer from .product-brand, an
    upper-case prefix ('BOLLINGER Champagne ...') or a prefix shared by
    several products of the shop."""
    soup = _soup(raw)
    items = []
    for blk in soup.select("section[data-cat]") or [soup]:
        cat = blk.get("data-cat") or ""
        for a in blk.select("article.js-product-miniature, article.product-miniature"):
            t = a.select_one(".product-title")
            if not t:
                continue
            title = clean_space(t.get_text())
            b = a.select_one(".product-brand, .manufacturer, [itemprop=brand]")
            brand = clean_space(b.get_text()) if b else None
            pe = a.select_one("span.price, .product-price")
            price = parse_price(pe.get("content") or pe.get_text()) if pe is not None else None
            fm = a.select_one(".formato_cat")
            items.append((cat, title, brand, price, clean_space(fm.get_text()) if fm else ""))
    splitter = ProducerSplitter([t for _, t, _, _, _ in items])
    side = dash_side([t for _, t, _, _, _ in items])
    rows, seen = [], set()
    for cat, title, brand, price, fmt in items:
        if (title, price) in seen or _skip_product(title, [cat]):
            continue
        seen.add((title, price))
        wine, producer, guessed = _resolve(title, brand, [], splitter, side=side)
        wine = clean_space(re.sub(r"^(magnum|jeroboam|mezza bottiglia|mezza)\s+", "", wine, flags=re.I)) or wine
        sec = _section_from_words(cat)
        if sec == "Vini":
            sec = _section_from_words(title)
        fsrc = _cl_to_ml(f"{title} {fmt}")
        r = _row(venue_id, sec, wine, producer, f"{title} | {brand} | {cat} | {price}",
                 price=price, vintage_src=title, fmt_src=fsrc)
        if r.format_ml == 370:              # 'cl.37'
            r.format_ml = 375
        rows.append(_guess_row(r, guessed))
    return rows


# ==========================================================================
# 4. Paginated HTML catalogues: one fetcher, one importer per platform
# ==========================================================================
NEXT_TEXT = re.compile(r"^\s*(?:succ\.?|successiv[oa]|next|avanti|pagina successiva|›|»|>|→)\s*$", re.I)


def _slim(html: str) -> str:
    """Drop scripts (except JSON-LD), styles and SVGs: smaller blobs, same data."""
    html = re.sub(r"(?is)<script(?![^>]*ld\+json)[^>]*>.*?</script>", "", html)
    html = re.sub(r"(?is)<style[^>]*>.*?</style>|<svg[^>]*>.*?</svg>|<noscript[^>]*>.*?</noscript>", "", html)
    return re.sub(r"\n\s*\n+", "\n", html)


def _next_url(soup, url: str) -> str | None:
    host = urlparse(url).netloc
    cands = soup.select('link[rel=next], a[rel=next], a.next, li.next > a, a.succ, .pagination-next a, '
                        'a.page-numbers.next, a[aria-label="Next"], a[aria-label="Pagina successiva"]')
    cands += [a for a in soup.find_all("a", href=True) if NEXT_TEXT.match(a.get_text(" ", strip=True) or "")]
    for a in cands:
        href = a.get("href")
        if not href or href.startswith(("#", "javascript")):
            continue
        u = urljoin(url, href)
        if urlparse(u).netloc == host and u != url:
            return u
    return None


def tile_pages_fetch(list_url: str) -> bytes:
    """Every page of one or more catalogue listings ('url1 | url2'), following
    the 'next' link of each page (rel=next, a.next, 'Successivo', '»'...).
    Stops when a page repeats or after MAX_PAGES per listing."""
    s = requests.Session()
    pages, seen = [], set()
    for start in _split_urls(list_url):
        url = start
        for _ in range(MAX_PAGES):
            if url in seen:
                break
            seen.add(url)
            try:
                r = _get(url, s)
            except Blocked:
                if url == start:
                    raise
                break
            if r.status_code == 404:
                break
            r.raise_for_status()
            html = _decode(r)
            pages.append({"url": url, "html": _slim(html)})
            url = _next_url(_soup(html), url)
            if not url:
                break
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def scroll_post_fetch(list_url: str) -> bytes:
    """Catalogues that add products on scroll with a POST to 'save.php'
    (oggetto=caricaProdotti, index=N), the same request the page's own
    script sends (Drink Shop). Reads the first page, then asks for the next
    batches until the server says there is nothing more."""
    s = requests.Session()
    r = _get(list_url, s)
    r.raise_for_status()
    html = _decode(r)
    pages = [{"url": list_url, "html": _slim(html)}]
    m = re.search(r"data:\s*\{\s*oggetto:\s*\"caricaProdotti\"(.*?)\}", html, re.S)
    if not m:
        return json.dumps({"pages": pages}, ensure_ascii=False).encode()
    data = {"oggetto": "caricaProdotti"}
    for k, v in re.findall(r"(\w+):\s*'?([^,'\n]*)'?\s*,?", m.group(1)):
        data[k] = v.strip()
    post_url = urljoin(list_url, "save.php")
    if not allowed_by_robots(post_url):
        raise Blocked(f"robots.txt disallows {post_url}")
    for index in range(1, 200):
        data["index"] = str(index)
        _wait(post_url)
        r = s.post(post_url, data=data, headers={"User-Agent": UA, "Referer": list_url}, timeout=TIMEOUT)
        if r.status_code in (401, 403, 429):
            raise Blocked(f"HTTP {r.status_code} for {post_url}")
        try:
            d = json.loads(r.content.decode("utf-8-sig"))
        except ValueError:
            break
        if d.get("stato") != "OK" or not d.get("html_products"):
            break
        pages.append({"url": f"{post_url}#index={index}", "html": _slim(d["html_products"])})
        if str(d.get("to_reloaded")) == "0":
            break
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def _pages(raw: bytes) -> list[tuple[str, str]]:
    try:
        return [(p["url"], p["html"]) for p in json.loads(raw)["pages"]]
    except (ValueError, KeyError, TypeError):
        return [("", raw.decode("utf-8", errors="replace"))]


def _txt(el) -> str:
    return clean_space(el.get_text(" ")) if el is not None else ""


TILE_CONFIGS = {
    # Passweb (Passepartout) e-commerce: BSWine
    "passweb": dict(card=".ecCatalogComp-cell", title=".ecFieldtitleComp", price=".ecFieldpriceComp .price, .ecFieldpriceComp"),
    # OpenCart (Journal theme): In Vino Veritas
    "opencart": dict(card=".product-thumb", title=".name a, .caption h4 a", price=".price-new, .price-normal, .price"),
    # WebObjects shop 'product__inner' (Oltrebolla 2.0)
    "product_inner": dict(card="a.product__inner", title=".product__title", price=".price", section=".product__subtitle"),
    # Drink Shop: producer and wine in separate fields
    "thumb_txt": dict(card=".thumb-cont-01", producer=".thumb-txt-tit", title=".thumb-txt-txt", price=".thumb-pri"),
    # Elementor 'wine-card' map (Al Convivio): name + 'Appellation · Producer', no prices
    "wine_card": dict(card=".wine-card", title="h4", sub_dot=".wine-details > span", price=".price"),
    # Cremavini-style tiles: '<div class=text>Wine Year Producer <small>75cl - 14%</small>', price, 'esaurito'
    "lastitem": dict(card=".lastitem", title=".text", price=".price", sold_out=".esaurito"),
    # WebSite X5 product lists: name, then 'Producer<br><br>Appellation', list price
    "x5": dict(card="x5engine-card.im-cc-products-card", title=".im-cc-products-name",
               desc_lines=".im-cc-products-description", price=".product_fullprice, .product_price"),
}


def _tile_rows(venue_id: str, raw: bytes, cfg: dict) -> list[WineRow]:
    items, seen = [], set()
    for url, html in _pages(raw):
        soup = _soup(html)
        page_sec = _txt(soup.select_one("h1")) or url
        for card in soup.select(cfg["card"]):
            title = _txt(card.select_one(cfg["title"]))
            if not title or (cfg.get("sold_out") and card.select_one(cfg["sold_out"]) is not None):
                continue
            prod = _txt(card.select_one(cfg["producer"])) if cfg.get("producer") else None
            if cfg.get("sub_dot"):
                sub = _txt(card.select_one(cfg["sub_dot"]))
                if "·" in sub:
                    den, _, prod = sub.rpartition("·")
                    den, prod = den.strip(), prod.strip() or None
                    if den and _norm(den) not in _norm(title):
                        title = f"{title} {den}"
            if cfg.get("desc_lines"):
                d = card.select_one(cfg["desc_lines"])
                if d is not None:
                    for x in d.select("div"):
                        x.decompose()
                    dl = [clean_space(x) for x in d.get_text("\n").split("\n") if clean_space(x)]
                    if dl:
                        prod = dl[0]
                        if len(dl) > 1 and _norm(dl[1]) not in _norm(title):
                            title = f"{title} {dl[1]}"
            pe = next((x for x in card.select(cfg["price"]) if re.search(r"\d", _txt(x))), None)
            price = None
            if pe is not None:
                m = re.search(r"\d{1,3}(?:\.\d{3})*(?:,\d{1,2})|\d+(?:[.,]\d{1,2})?", (pe.get("content") or _txt(pe)).replace("€", ""))
                price = parse_price(m.group(0)) if m else None
            sec = _txt(card.select_one(cfg["section"])) if cfg.get("section") else page_sec
            key = (title, prod, price)
            if key in seen:
                continue
            seen.add(key)
            items.append((sec, title, prod, price))
    splitter = ProducerSplitter([t for _, t, _, _ in items])
    side = dash_side([t for _, t, _, _ in items])
    lex = _producer_lexicon([_clean_wine(t) for _, t, p, _ in items if not p])
    rows = []
    for sec, title, prod, price in items:
        full = f"{prod} {title}" if prod else title
        if _skip_product(full, [sec]):
            continue
        if prod:
            wine, producer, guessed = _clean_wine(title), prod, False
        else:
            wine, producer, guessed = _resolve(title, None, [], splitter, side=side, lex=lex)
        wine = clean_space(re.sub(r"^(magnum|jeroboam|mezza bottiglia)\s+", "", wine, flags=re.I)) or wine
        section = _section_from_words(sec)
        if section == "Vini":
            section = _section_from_words(full)
        fsrc = _cl_to_ml(full)
        r = _row(venue_id, section, wine, producer, f"{full} | {sec} | {price}", price=price,
                 vintage_src=full, fmt_src=fsrc)
        rows.append(_guess_row(r, guessed))
    return rows


def _tile_importer(name: str):
    def imp(venue_id: str, raw: bytes) -> list[WineRow]:
        return _tile_rows(venue_id, raw, TILE_CONFIGS[name])
    imp.__name__ = f"tiles_{name}"
    imp.__doc__ = f"Catalogue tiles, platform '{name}': {TILE_CONFIGS[name]}"
    return imp


# ==========================================================================
# 5. Text PDFs
# ==========================================================================
from .shops import _pdf_text  # noqa: E402  (kept next to the PDF parsers)

EURO_TAIL = re.compile(r"^(?P<body>.*?\S)\s*€\s*(?P<price>\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)"
                       r"(?:\s+€\s*[\d.,]+)?\s*$")
PDF_SKIP_SECTION = re.compile(r"whisk|distillat|\brum\b|grapp|amar[io]|liquor|olio|aceto|birr|gin\b|cognac|armagnac|"
                              r"calvados|brandy|vodka|tequila|sake|spirit|analcol|gastronom|acqua|caff", re.I)
ID_RX = re.compile(r"\bID\s?\d{5,}\b")
NM_RX = re.compile(r"\b(?:N\.\s?M\.|S\.\s?A\.|n\.v\.)\s*$", re.I)


def column_table_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Price lists laid out as a table 'PRODUTTORE | PRODOTTO | ANNATA |
    FORMATO | PREZZO [| TAX FREE]' (Enoteca Castiglioni). Cells may wrap on
    several lines; pdftotext -layout puts the row's price line in the middle,
    so every wrapped line goes to the nearest price line of the same page.
    The section is the line above 'NNN referenze disponibili'; spirits, oil
    and vinegar sections are skipped."""
    rows: list[WineRow] = []
    for page in _pdf_text(raw).split("\f"):
        lines = page.splitlines()
        hdr = next((i for i, l in enumerate(lines) if re.search(r"PRODUTTORE\s+PRODOTTO", l)), None)
        if hdr is None:
            continue
        h = lines[hdr]
        c_wine, c_year = h.index("PRODOTTO"), h.index("ANNATA")
        section = ""
        for i in range(hdr - 1, -1, -1):
            if re.search(r"\d+\s+referenz", lines[i]) and i > 0:
                section = clean_space(lines[i - 1])
                break
        if not section:
            prev = [r for r in rows]
            section = prev[-1].section if prev else ""
        body = [(i, l) for i, l in enumerate(lines) if i > hdr and l.strip()
                and not re.search(r"Pag\.\s*\d+|Listino Prodotti|Via Rovelli|referenze disponibili", l)]
        anchors = {i: EURO_TAIL.match(l.rstrip()) for i, l in body}
        anchors = {i: m for i, m in anchors.items() if m}
        if not anchors:
            continue
        cells = {i: ([], []) for i in anchors}
        for i, l in body:
            prod, wine = l[:c_wine].strip(), l[c_wine:c_year].strip()
            if i in anchors:
                cells[i][0].append((i, prod))
                cells[i][1].append((i, wine))
        akeys = sorted(anchors)
        for i, l in body:
            if i in anchors or re.fullmatch(r"\s*(?:\d+\s+referenze.*)?", l):
                continue
            above = max((a for a in akeys if a < i), default=None)
            below = min((a for a in akeys if a > i), default=None)
            for col, text in ((0, l[:c_wine].strip()), (1, l[c_wine:c_year].strip())):
                if not text:
                    continue
                opts = [a for a in (above, below) if a is not None]
                # a wrapped cell belongs to a row whose own line has that cell empty or
                # also wrapped; otherwise to the nearest row (ties: the row above)
                def score(a):
                    own_empty = not cells[a][col][0][1]
                    return (0 if own_empty else 1, abs(a - i), a > i)
                j = min(opts, key=score)
                cells[j][col].append((i, text))
        if PDF_SKIP_SECTION.search(section):
            continue
        for i, m in sorted(anchors.items()):
            line = lines[i]
            prod = clean_space(" ".join(t for _, t in sorted(cells[i][0]) if t))
            wine = clean_space(" ".join(t for _, t in sorted(cells[i][1]) if t))
            tail = line[c_year:]
            year = re.search(r"\b(?:19|20)\d{2}\b", tail)
            fmt = re.search(r"(\d+(?:[.,]\d+)?)\s*L\b", tail)
            fml = None
            if fmt:
                n = float(fmt.group(1).replace(",", "."))
                fml = int(round(n * 1000 if n < 20 else n))
                fml = fml if 180 <= fml <= 18000 else None
            if not wine or _is_not_wine(wine) or EXTRA_NOT_WINE.search(wine):
                continue
            price = parse_price(m.group("price"))
            wine_c = wine if not year or year.group(0) in wine else f"{wine} {year.group(0)}"
            rows.append(_row(venue_id, section, wine_c, prod or None, f"{prod} | {wine} | {clean_space(tail)}",
                             price=price, vintage_src=(year.group(0) if year else wine),
                             fmt=fml, fmt_src=wine))
    return rows


def _heading_producer(line: str) -> str:
    """'Dhondt-Grellet -Flavigny-' -> 'Dhondt-Grellet'; 'Pascal Mazet-Chigny les Roses-' -> 'Pascal Mazet'."""
    t = clean_space(line).rstrip(":")
    m = re.search(r"\s[-–]", t)
    if m:
        return t[:m.start()].strip(" -–")
    if re.search(r"[-–]\s*$", t):
        return t.split("-")[0].strip(" –")
    return t


def producer_heading_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Wine lists grouped by producer: a heading line (the producer, often
    with the village: 'Egly Ouriet -Ambonnay-') followed by one wine per line
    ending with '€ price' (Enoteca Perlage, Al Carroponte). Centred upper-case
    lines are sections, flush-left region names ('PIEMONTE:') regions; a line
    is a producer heading only when the next line is a priced wine."""
    lines = [l.rstrip() for l in _pdf_text(raw).splitlines()]
    lines = [l for l in lines if l.strip() and not re.fullmatch(r"\s*\d{1,3}\s*", l)
             and not TOC_DOTS.search(l)]
    rows: list[WineRow] = []
    section, region, producer, appellation = "", None, None, None
    item_bodies = [EURO_TAIL.match(l.strip()).group("body") for l in lines if EURO_TAIL.match(l.strip())]
    splitter = ProducerSplitter([_strip_abv(ID_RX.sub(" ", b)) for b in item_bodies])
    for k, line in enumerate(lines):
        s = line.strip()
        m = EURO_TAIL.match(s)
        if m and not s.startswith("("):
            body = m.group("body")
            if PDF_SKIP_SECTION.search(section) or not (producer or appellation):
                continue
            if _is_not_wine(body) or EXTRA_NOT_WINE.search(body):
                continue
            body_c = clean_space(ID_RX.sub(" ", body))
            fmt_src = _cl_to_ml(re.sub(r"(?i)\blt\.?\s*(\d+(?:[.,]\d+)?)", r"\1 lt", _strip_abv(body_c)))
            wine = _strip_abv(body_c)
            wine = re.sub(r"\s*-\s*(?:\d+[.,]?\d*\s*(?:ml|lt?|cl)\b.*)$", "", wine, flags=re.I)   # '- 750 ml, cassa legno'
            wine = re.sub(r"\s+(?:\d{2}-)+\d{2}\s*$", "", wine)                             # '13-14-15-16-18'
            wine = clean_space(NM_RX.sub("", re.sub(r"\bLt\.?\s*\d+(?:[.,]\d+)?\b", "", wine)))
            guessed, prod = False, producer
            if appellation:          # 'BORGOGNA - “Chablis”' then 'Producer label 12% 2021 € 45'
                rest, prod, guessed = splitter.split(re.sub(r"\s*\b(?:19|20)\d{2}\s*$", "", wine))
                yr = re.search(r"\b(?:19|20)\d{2}\s*$", wine)
                wine = clean_space(f"{appellation} {rest if prod else ''} {yr.group(0) if yr else ''}")
            sec = section.title()
            if _section_from_words(sec) == "Vini":
                sec = _section_from_words(wine)
            r = _row(venue_id, sec, wine, prod, f"{prod} | {s}", price=parse_price(m.group("price")),
                     vintage_src=body_c, fmt_src=fmt_src, region=region)
            rows.append(_guess_row(r, guessed))
            continue
        indent = len(line) - len(line.lstrip())
        letters = [c for c in s if c.isalpha()]
        upper = bool(letters) and sum(c.isupper() for c in letters) >= 0.9 * len(letters)
        nxt = next((x.strip() for x in lines[k + 1:k + 2]), "")
        next_is_item = bool(EURO_TAIL.match(nxt))
        if upper and indent >= 15 and not next_is_item:
            section, producer, appellation = s, None, None
            continue
        q = re.match(r"^(?P<reg>[A-ZÀ-Ý' ]+?)\s*[-–]\s*[“\x22](?P<app>[^”\x22]+)[”\x22]", s)
        if q and _is_region(q.group("reg")):
            region, producer, appellation = q.group("reg").title(), None, q.group("app")
            continue
        if (s.endswith(":") or _is_region(s.rstrip(":"))) and upper:
            region, producer, appellation = s.rstrip(":").title(), None, None
            continue
        if next_is_item and len(s) <= 70 and not s.endswith(".") and not s.startswith("("):
            producer, appellation = _heading_producer(s), None
            continue
        if len(s) > 70 or s.endswith("."):
            producer = None if not next_is_item else producer
    return rows


ART_LINE = re.compile(r"^\s{0,6}(?P<code>\S{3,12})\s{3,}(?P<desc>\S.*?\S)\s{3,}(?P<um>ml|lt|pz|cl)\s+(?P<qty>\d+(?:[.,]\d+)?)\s", re.I)
FAMILY_LINE = re.compile(r"^\s{0,6}(?P<code>\d+[A-Z]+)\s{3,}(?P<name>[A-Z][A-Z .&'/-]+?)\s*$")


def article_list_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Shop-system article lists ('Listino Articoli Famiglie per Negozio':
    code, DESCRIPTION, unit, size; no prices), grouped in families
    ('30VINI  VINI VENETI'). Only wine families are read (code or name with
    VINI / CHAMPAGNE / SPUMANTI). Descriptions are 'PRODUCER WINE' in capitals:
    the producer is a prefix shared by several articles, else a guess
    (flag producer_guess)."""
    items, fam = [], ""
    for line in _pdf_text(raw).splitlines():
        f = FAMILY_LINE.match(line)
        if f and not ART_LINE.match(line):
            fam = f"{f.group('code')} {f.group('name')}"
            continue
        m = ART_LINE.match(line)
        if not m or not re.search(r"VINI|CHAMPAGNE|SPUMANT|BOLLICIN", fam):
            continue
        um, qty = m.group("um").lower(), float(m.group("qty").replace(",", "."))
        ml = int(qty * 1000) if um == "lt" else int(qty * 10) if um == "cl" else int(qty) if um == "ml" else None
        desc = clean_space(m.group("desc")).lstrip("*").strip()
        if um == "pz" or _is_not_wine(desc) or EXTRA_NOT_WINE.search(desc):
            continue
        if ml == 7500 and not re.search(r"\bLT\b|MAGNUM|JERO|MATHU|BALTH|NABUC|SALMAN", desc, re.I):
            ml = 750                     # '7500' in the ml column is 75.00 cl (no big size in the name)
        items.append((fam, desc, ml))
    def core(d):        # sizes written in the description: 'CA DEI FRATI 1.5 LT. I FRATI'
        return clean_space(re.sub(r"\b\d+(?:[.,]\d+)?\s*LT\.?|\bMAGNUM\b|\bSCATOLA\b|\bASTUCCIO\b|\bCASS\w*\b", " ", d, flags=re.I))
    splitter = ProducerSplitter([core(d) for _, d, _ in items])
    rows = []
    for fam, desc, ml in items:
        wine, producer, guessed = splitter.split(core(desc))
        name = re.sub(r"^\d+[A-Z]+\s+", "", fam).title()
        r = _row(venue_id, _section_from_words(name + " " + desc), wine.title() if wine.isupper() else wine,
                 producer.title() if producer and producer.isupper() else producer, f"{fam} | {desc} | {ml}",
                 fmt=ml if ml and 180 <= ml <= 18000 else None, fmt_src=desc, region=None)
        r.flags = [f for f in r.flags if f != "price_missing"] + ["price_missing"]
        rows.append(_guess_row(r, guessed))
    return rows


TOC_DOTS = re.compile(r"\.{5,}\s*\d+\s*$")


# ==========================================================================
# 6. HTML tables with a header row ('Regione | Vino | Etichetta | Cap. | Prezzo')
# ==========================================================================
HDR_WINE = re.compile(r"^(?:vin[oi]|prodotto|nome|denominazione|wine|descrizione|articolo)\b", re.I)
HDR_PROD = re.compile(r"^(?:etichetta|produttore|cantina|azienda|producer|maison|winery)\b", re.I)
HDR_YEAR = re.compile(r"^(?:annata|anno|vintage|year)$", re.I)
HDR_FMT = re.compile(r"^(?:cap\.?|capacit\w*|formato|cl\.?|size|bottiglia|contenuto)\b", re.I)
HDR_PRICE = re.compile(r"^(?:prezzo|price|€|euro|prezzo €)$", re.I)
HDR_REG = re.compile(r"^(?:regione|region|zona|nazione|paese)$", re.I)
HDR_STOCK = re.compile(r"^(?:disponibilit\w*|giacenza|stock)", re.I)


def header_table(venue_id: str, raw: bytes) -> list[WineRow]:
    """Every <table> whose first row names the columns (wine, producer,
    vintage, size in cl, price, region). Section = the heading above the
    table; rows marked sold out ('es', 'esaurito') are skipped."""
    rows: list[WineRow] = []
    for url, html in _pages(raw):
        soup = _soup(html)
        for t in soup.select("table"):
            trs = t.select("tr")
            if len(trs) < 2:
                continue
            hdr = [_txt(c) for c in trs[0].select("th, td")]
            col = {}
            for i, h in enumerate(hdr):
                for key, rx in (("wine", HDR_WINE), ("prod", HDR_PROD), ("year", HDR_YEAR), ("fmt", HDR_FMT),
                                ("price", HDR_PRICE), ("reg", HDR_REG), ("stock", HDR_STOCK)):
                    if rx.match(h.strip()) and key not in col:
                        col[key] = i
            if "wine" not in col or "price" not in col:
                continue
            head = t.find_previous(["h1", "h2", "h3", "h4"])
            section = _txt(head) if head else url
            if PDF_SKIP_SECTION.search(section):
                continue
            for tr in trs[1:]:
                cells = [_txt(c) for c in tr.select("td, th")]
                if len(cells) < len(hdr) or cells == hdr:
                    continue
                get = lambda k: cells[col[k]] if k in col and col[k] < len(cells) else ""
                wine, prod, ptxt = get("wine"), get("prod") or None, get("price")
                wine = clean_space(re.sub(r"\bCOD\s*:\s*\w+", " ", wine))
                if prod:                                  # 'A. A. PINOT BIANCO 2016 PFITSCHER' / 'Pfitscher Montagna BZ'
                    first = prod.split()[0]
                    if len(first) >= 4 and wine.upper().endswith(" " + first.upper()):
                        wine = wine[:-len(first)].strip()
                if not wine or re.search(r"\besaurit|^\s*es\s*$|sold ?out|n\.?d\.?$", ptxt, re.I):
                    continue
                if "stock" in col and re.fullmatch(r"0+", get("stock").strip()):
                    continue                              # out of stock
                if _is_not_wine(wine) or EXTRA_NOT_WINE.search(wine):
                    continue
                price = parse_price(ptxt) if re.search(r"\d", ptxt) else None
                fml = None
                ftxt = get("fmt").replace(",", ".")
                mf = re.match(r"(\d+(?:\.\d+)?)\s*(lt?|cl|ml)\b", ftxt, re.I)
                if mf:
                    n, u = float(mf.group(1)), mf.group(2).lower()
                    fml = int(round(n * 1000 if u.startswith("l") else n * 10 if u == "cl" else n))
                    fml = fml if 180 <= fml <= 18000 else None
                elif re.fullmatch(r"\d+(?:\.\d+)?", ftxt):
                    n = float(ftxt)
                    fml = int(round(n * 10 if n < 1000 else n)) if n >= 1 else int(round(n * 1000))
                    fml = fml if 180 <= fml <= 18000 else None
                year = get("year")
                wine_c = wine if not find_vintage(year) or year in wine else f"{wine} {year}"
                sec = _section_from_words(section)
                rows.append(_row(venue_id, sec if sec != "Vini" else _section_from_words(wine), wine_c, prod,
                                 " | ".join(cells), price=price, fmt=fml, fmt_src=wine,
                                 region=get("reg") or None))
    return rows


# ==========================================================================
# 7. Tasto digital wine lists (qr.tasto.io/c/<venue>/.../listgroup)
# ==========================================================================
def tasto_menu(venue_id: str, raw: bytes) -> list[WineRow]:
    """One '.product' card per wine: size label, '2020 Wine' (h3), producer
    (h4), appellation (h5), prices with a bottle or a glass icon. Regions are
    the <h2> above, countries the <h1>."""
    rows: list[WineRow] = []
    for url, html in _pages(raw):
        soup = _soup(html)
        for card in soup.select("div.product"):
            title = _txt(card.select_one(".product-title h3, .product-title"))
            if not title:
                continue
            producer = _txt(card.select_one(".product-desc > h4")) or None
            denom = _txt(card.select_one(".product-desc > h5"))
            size = _txt(card.select_one(".sale-flash"))
            bottle = glass = None
            for lab in card.select(".product-price .label"):
                v = parse_price(_txt(lab))
                if v is None:
                    continue
                if lab.select_one(".fa-wine-glass, .fa-wine-glass-alt, .fa-glass-martini"):
                    glass = v
                else:
                    bottle = v
            reg = card.find_previous("h2")
            country = card.find_previous("h1")
            sec_txt = f"{_txt(country)} {title} {denom}"
            if _is_not_wine(title, denom) or EXTRA_NOT_WINE.search(title):
                continue
            wine = clean_space(f"{title} {denom}") if denom and _norm(denom) not in _norm(title) else title
            fml = None
            m = re.search(r"(\d+(?:[.,]\d+)?)\s*L\b", size)
            if m:
                fml = int(round(float(m.group(1).replace(",", ".")) * 1000))
                fml = fml if 180 <= fml <= 18000 else None
            rows.append(_row(venue_id, _section_from_words(sec_txt), wine, producer,
                             f"{size} | {title} | {producer} | {denom} | {bottle} | calice {glass}",
                             price=bottle, glass=glass, fmt=fml, fmt_src=wine,
                             region=_txt(reg) or None))
    return rows


# ==========================================================================
# 8. HTML text lists 'Wine Year - Producer - € 45,00' (wrapped lines joined)
# ==========================================================================
DASH_PRICE = re.compile(r"^(?P<body>.*?)\s*[-–]?\s*€\s*(?P<price>\d{1,4}(?:[.,]\d{1,2})?)\s*$")


def dash_price_text(venue_id: str, raw: bytes) -> list[WineRow]:
    """Blog / CMS pages with one wine per paragraph line:
    'Barolo “Brunate” 2004 Magnum - Marcarini - € 100,00'. A wine may wrap
    on several lines; a line without a price is a section heading when the
    next line is a complete wine (else it is the start of a wrapped wine).
    The producer is the last ' - ' part before the price."""
    rows: list[WineRow] = []
    for url, html in _pages(raw):
        soup = _soup(re.sub(r"\s*\n\s*", " ", html))       # raw newlines are soft wraps
        for x in soup(["script", "style", "nav", "header", "footer"]):
            x.decompose()
        for br in soup.find_all("br"):
            br.replace_with("\n")
        for blk in soup.find_all(["p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"]):
            blk.append("\n")
        root = soup.select_one(".post-body, .entry-content, article, main") or soup
        lines = [clean_space(l) for l in root.get_text("").split("\n") if clean_space(l)]
        section, buf = "", []
        for k, line in enumerate(lines):
            m = DASH_PRICE.match(line)
            if not m:
                nxt = lines[k + 1] if k + 1 < len(lines) else ""
                complete_next = bool(DASH_PRICE.match(nxt)) and re.search(r"\s[-–]\s", nxt) \
                    and not re.match(r"^[“\"'‘(\d\-–]", nxt)
                unbalanced = line.count("“") > line.count("”") or line.count('"') % 2 or line.endswith(("&", ","))
                if not buf and len(line) < 50 and complete_next and not unbalanced \
                        and not re.search(r"\s[-–]\s|\b(?:19|20)\d{2}\b", line):
                    section = line
                    continue
                buf.append(line)
                if len(buf) > 3:        # prose, not a wrapped wine
                    buf = buf[-1:]
                continue
            text = clean_space(" ".join(buf + [m.group("body")]))
            buf = []
            text = re.sub(r"\s*[-–]\s*$", "", text)
            parts = [p.strip() for p in re.split(r"\s+[-–]\s*|\s*[-–]\s+", text) if p.strip()]
            if len(parts) < 2 or PDF_SKIP_SECTION.search(section) or _is_not_wine(text) or len(text) > 160:
                continue
            producer, wine = parts[-1], " - ".join(parts[:-1])
            sec = _section_from_words(section)
            rows.append(_row(venue_id, sec if sec != "Vini" else _section_from_words(wine), wine, producer,
                             f"{section} | {text} | {m.group('price')}", price=parse_price(m.group("price")),
                             vintage_src=wine, fmt_src=wine.replace("Doppio Magnum", "Jeroboam")))
    return rows


# ==========================================================================
# Registry
# ==========================================================================
REGION_IMPORTERS = {
    "shopify_lom": shopify_lom,
    "woo_store_lom": woo_store_lom,
    "presta_lom": presta_lom,
    **{f"tiles_{k}": _tile_importer(k) for k in TILE_CONFIGS},
    "column_table_pdf": column_table_pdf,
    "producer_heading_pdf": producer_heading_pdf,
    "header_table": header_table,
    "tasto_menu": tasto_menu,
    "dash_price_text": dash_price_text,
    "article_list_pdf": article_list_pdf,
}

REGION_FETCHERS = {
    "woo_store_lom": woo_store_lom_fetch,
    "tile_pages": tile_pages_fetch,
    "scroll_post": scroll_post_fetch,
}
