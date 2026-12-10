"""Uniform wine and producer names across lists (Paolo's second round, point 11).

Conservative by design: it only changes capitalisation, punctuation, the order of the
fields (a producer written inside the wine name) and the spelling of a producer, by
matching it against the producers the lists themselves already contain. It never adds
anything a list does not say; when a name could belong to more than one producer it is
left as printed. Every changed row keeps the text as printed in `wine_orig` /
`producer_orig`, and the wine card ("scheda") always shows it.

  normalize_rows(rows) -> (rows, stats)     the index step (pipeline.py, site.py for older indexes)
  clean_name(wine, producer, vintage)        display only: the name without the vintage year and the
                                             producer it repeats ("Barolo Monvigliero - 2021" -> "Barolo
                                             Monvigliero"); web/app.js has the same function (cleanName)

Examples (rules in order):
  "CANTINA FONTANA - barolo", producer None   -> "Barolo", producer "Cantina Fontana" (if that producer
                                                 is already in the lists, and no other producer fits)
  "BRUNELLO DI MONTALCINO", "CASTELLARE DI CASTELLINA" -> "Brunello di Montalcino", "Castellare di Castellina"
  producer "Scavino Paolo" (3 rows) / "Paolo Scavino" (40 rows) -> "Paolo Scavino"
  producer "PALAMA'" -> "Palamà" (only all-capital words: the apostrophe stands for the accent)
"""
from __future__ import annotations

import collections
import html
import re

from .textutil import strip_accents

ACRONYMS = {"doc", "docg", "igt", "igp", "aoc", "aop", "dop", "do", "doca", "vsq", "vdt", "vdp", "lv", "nv", "sa", "xo",
            "vs", "vsop", "aa", "usa", "ddr", "bdb", "ii", "iii", "iv", "vi", "vii", "viii", "ix", "xi", "xii", "dlc", "vqprd"}
LOWER = {"di", "del", "della", "delle", "dei", "degli", "dello", "da", "dal", "dalla", "dalle", "dai", "dagli", "e", "ed",
         "in", "sul", "sulla", "sui", "con", "per", "de", "des", "du", "et", "en", "von", "vom", "und", "of", "and", "sur",
         "aux", "au", "y", "zu", "zum", "ai", "al", "alla", "alle", "agli", "a"}
ARTICLES = {"la", "le", "il", "lo", "i", "gli", "l"}
ELIDED = {"d", "l", "dell", "nell", "all", "sull", "dall", "un", "quell", "s", "c", "j", "n", "qu"}
SEP = {"-", "–", "—", ",", ";", ":", "/", "|", "·"}
UNITS = {"ml", "cl", "lt", "l", "ltr"}
ACCENT = {"A": "À", "E": "È", "I": "Ì", "O": "Ò", "U": "Ù"}


def key(s: str | None) -> str:
    """Spelling key: case, accents, punctuation and spaces do not count."""
    return re.sub(r"[^a-z0-9]", "", strip_accents((s or "").lower()))


def _has_letters(s: str) -> bool:
    return bool(re.search(r"[^\W\d_]", s))


def is_flat(s: str) -> bool:
    """Written all in capitals or all in lower case (with at least three letters)."""
    letters = re.sub(r"[^\w]|[\d_]", "", s or "")
    return len(letters) >= 3 and (letters == letters.upper() or letters == letters.lower())


def apostrophes(s: str, names: bool = False) -> str:
    """Typographic apostrophe inside words: "Nero d'Avola" -> "Nero d’Avola". With names=True also at the
    end of a word when it is the only straight quote ("Ca' del Bosco" -> "Ca’ del Bosco"; never 'Perno')."""
    s = re.sub(r"(?<=[^\W\d_])'(?=[^\W\d_])", "’", s)
    if names and s.count("'") == 1:
        s = re.sub(r"(?<=[^\W\d_])'(?=\s|$)", "’", s)
    return s


def _cap(w: str) -> str:
    return w[:1].upper() + w[1:]


def _title_word(w: str, first: bool, prev: str) -> str:
    low = w.lower()
    if "-" in w and len(w) > 1 and not w.startswith("-"):
        return "-".join(_title_word(p, first and i == 0, prev) if p else p for i, p in enumerate(w.split("-")))
    m = re.match(r"^([^\W\d_]+)[’'`]([^\W\d_].*)$", low)
    if m:                                                       # D'ALBA -> d’Alba, L'ALCHIMIA -> L’Alchimia
        head = m.group(1) if (m.group(1) in ELIDED and not first) else _cap(m.group(1))
        return head + "’" + _cap(m.group(2))
    core = re.sub(r"[^\w]", "", low)
    if re.search(r"\d", core) or core in UNITS:
        return low                                              # 1er, 0,75l, cl.75, 375 ml
    if core in ACRONYMS and (len(core) > 2 or core in {"ii", "iv", "vi", "ix", "xi", "aa", "do", "lv", "nv", "sa", "xo", "vs"}):
        if core == "do" and not first:
            return w.upper()
        if core != "do":
            return w.upper()
    if not first and (core in LOWER or (core in ARTICLES and key(prev) in LOWER)):
        return low
    low = re.sub(r"(?<=[^\W\d_]\.)([^\W\d_])(?=[^\W\d_])", lambda x: x.group(1).upper(), low)   # class.gran -> class.Gran
    return re.sub(r"^([^\w]*)(\w)", lambda x: x.group(1) + x.group(2).upper(), low, count=1)


def smart_title(s: str) -> str:
    """"BRUNELLO DI MONTALCINO DOCG" -> "Brunello di Montalcino DOCG"; "PALAMA'" -> "Palamà"."""
    words, out, prev = s.split(" "), [], ""
    if s == s.upper():                                          # all capitals: A' E' ... at the end of a word = accent
        words = [re.sub(r"([AEIOU])'$", lambda m: ACCENT[m.group(1)], w) for w in words]
    real = [i for i, w in enumerate(words) if _has_letters(w)]
    for i, w in enumerate(words):
        if not w:
            out.append(w)
            continue
        out.append(_title_word(w, bool(real) and i == real[0], prev))
        if _has_letters(w):
            prev = w
    return " ".join(out)


def tidy(s: str | None) -> str:
    """Spaces and separators: "  Barolo  -  " -> "Barolo"; "Barolo ,Cannubi" -> "Barolo, Cannubi"."""
    s = s or ""
    if "&" in s and ";" in s:
        s = html.unescape(s)                                    # "Pira E. &amp; Figli"
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s+([,;])", r"\1", s)
    s = re.sub(r"([,;])(?=[^\s\d])", r"\1 ", s)
    s = re.sub(r"^(?:[-–—,;:/|·]\s*)+|(?:\s*[-–—,;:/|·])+$", "", s).strip()
    return s


def fix_text(s: str | None) -> str:
    s = tidy(s)
    if is_flat(s):
        s = smart_title(s)
    return apostrophes(s)


# ---------------------------------------------------------------- producers
def _cramped(s: str) -> bool:
    """"St.Michael", "H.Lun", "Venica&Venica": a word glued to a dot or an ampersand."""
    return bool(re.search(r"\.[^\W\d_]{3,}|[^\W\d_]&[^\W\d_]|[a-z][A-Z]", s))


def _lower_particles(s: str) -> int:
    ws = s.split()
    return sum(1 for w in ws[1:] if w in LOWER)


def best_spelling(variants: collections.Counter) -> str:
    """The display form among the spellings of one producer: first the most used way of writing it
    (case and accents aside, never one glued like "St.Michael"); then, among those, mixed case
    and the most used form (ties: lower-case particles, "Cascina delle Rose")."""
    sub: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for v, n in variants.items():
        sub[re.sub(r"\s+", " ", strip_accents(v.lower()).replace("-", " ")).strip()][v] += n
    top = max(sub.values(), key=lambda c: (not _cramped(next(iter(c))), sum(c.values()), next(iter(c))))
    best = max(top.items(), key=lambda x: (not is_flat(x[0]), x[1], _lower_particles(x[0]), x[0]))[0]
    return smart_title(tidy(best)) if is_flat(best) else best


def producer_map(rows: list[dict]) -> dict[str, str]:
    """Printed producer -> the spelling used for it everywhere.

    1. same key (case, accents, punctuation, spaces):   "CA' DEL BOSCO" -> "Ca' del Bosco"
    2. same words in another order (2+ words):           "Scavino Paolo" -> "Paolo Scavino"
    3. the same but for one doubled letter, when exactly one producer is so and it is at least
       3 times as common:                               "Bartolo Mascarelo" -> "Bartolo Mascarello"
       (never a different letter: Travaglino and Travaglini are two producers)
    """
    count = collections.Counter(r["producer"].strip() for r in rows if (r.get("producer") or "").strip())
    groups: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for p, n in count.items():
        if key(p):
            groups[key(p)][p] += n
    size = {k: sum(c.values()) for k, c in groups.items()}

    target = {k: k for k in groups}
    # 2: word order
    by_set: dict[str, list[str]] = collections.defaultdict(list)
    for k, c in groups.items():
        words = [key(w) for w in next(iter(c)).split() if key(w)]
        if len(words) >= 2:
            by_set[" ".join(sorted(words))].append(k)
    for ks in by_set.values():
        if len(ks) > 1:
            top = max(ks, key=lambda k: (size[k], k))
            for k in ks:
                target[k] = top
    # 3: a doubled letter
    single = lambda k: re.sub(r"(.)\1+", r"\1", k)           # noqa: E731
    by_single: dict[str, list[str]] = collections.defaultdict(list)
    for k in groups:
        by_single[single(k)].append(k)
    for ks in by_single.values():
        if len(ks) < 2:
            continue
        for k in ks:
            others = [o for o in ks if o != k and abs(len(o) - len(k)) == 1]
            if target[k] == k and len(k) >= 7 and len(others) == 1 and size[others[0]] >= 3 * size[k]:
                target[k] = others[0]
    for k in list(target):                                       # follow chains
        seen = {k}
        while target[target[k]] != target[k] and target[k] not in seen:
            seen.add(target[k])
            target[k] = target[target[k]]
    shown = {k: best_spelling(groups[k]) for k in groups}
    return {p: shown[target[key(p)]] for p in count if key(p)}


def _wine_word_spread(rows: list[dict]) -> dict[str, int]:
    """How many different producers use a word (or word pair) in their wine names: high = generic ("barolo")."""
    seen: dict[str, set] = collections.defaultdict(set)
    for r in rows:
        p = key(r.get("producer"))
        if not p:
            continue
        ws = [key(w) for w in (r["wine"] or "").split() if key(w)]
        for i, w in enumerate(ws):
            seen[w].add(p)
            if i + 1 < len(ws):
                seen[w + ws[i + 1]].add(p)
    return {w: len(s) for w, s in seen.items()}


def known_producers(rows: list[dict], pmap: dict[str, str]) -> dict[str, str]:
    """Producers a wine name may be matched against: key -> spelling. Only producers found in 2+ venues,
    and never a word many producers use in their wine names (a denomination, a grape...)."""
    venues: dict[str, set] = collections.defaultdict(set)
    for r in rows:
        p = (r.get("producer") or "").strip()
        if p and p in pmap:
            venues[key(pmap[p])].add(r["venue_id"])
    spread = _wine_word_spread(rows)
    out = {}
    for p in set(pmap.values()):
        k = key(p)
        if len(venues[k]) >= 2 and len(k) >= 4 and spread.get(k, 0) < 5:
            out[k] = p
    return out


def split_producer(wine: str, known: dict[str, str]) -> tuple[str, str] | None:
    """A producer written at the start or end of the wine name, when the list has no producer field:
    "CANTINA FONTANA - barolo" -> ("barolo", "Cantina Fontana"). None if no producer, or more than one, fits."""
    toks = wine.split()
    hits = set()
    for k in range(1, min(5, len(toks) - 1) + 1):
        for part, rest in ((toks[:k], toks[k:]), (toks[-k:], toks[:-k])):
            pk = "".join(key(t) for t in part)
            if key(part[0]) and key(part[-1]) and pk in known:
                left = tidy(" ".join(rest))
                if _has_letters(re.sub(r"\b(19|20)\d\d\b", "", left)):
                    hits.add((known[pk], left))
    producers = {p for p, _ in hits}
    if len(producers) != 1:
        return None
    p = producers.pop()
    left = min((w for q, w in hits if q == p), key=len)
    return left, p


def normalize_rows(rows: list[dict]) -> tuple[list[dict], dict]:
    """The index step: returns new row dicts and counts of what changed (see the module docstring)."""
    pmap = producer_map(rows)
    known = known_producers(rows, pmap)
    stats = collections.Counter()
    out = []
    for r in rows:
        if r.get("wine_orig") is not None or r.get("producer_orig") is not None:
            out.append(r)                                        # already normalised
            continue
        w0, p0 = r["wine"] or "", r.get("producer") or ""
        w, p = fix_text(w0), p0.strip()
        if p:
            p = pmap.get(p, fix_text(p))
        else:
            sp = split_producer(tidy(w0), known)
            if sp:
                w, p = fix_text(sp[0]), sp[1]
                stats["producer_from_name"] += 1
        p = apostrophes(p, names=True) if p else p
        nr = dict(r)
        if w != w0 or p != p0:
            nr.update(wine=w, producer=p or r.get("producer"), wine_orig=w0, producer_orig=r.get("producer"))
            stats["rows_changed"] += 1
            if w != w0:
                stats["wine_changed"] += 1
                if w.lower() != w0.lower():
                    stats["wine_punct_or_order"] += 1
                else:
                    stats["wine_case_only"] += 1
            if p and p != p0 and p0:
                stats["producer_changed"] += 1
                if key(p) != key(p0):
                    stats["producer_spelling"] += 1
        out.append(nr)
    stats["rows"] = len(rows)
    return out, dict(stats)


# ---------------------------------------------------------------- display
YEAR_TOKEN = re.compile(r"^[(\[]?((?:19|20)\d\d)[)\],;.]?$")


def clean_name(wine: str, producer: str | None, vintage: int | None) -> str:
    """The wine name as shown next to its vintage and producer: without the year when it is the vintage,
    and without the producer when the name starts or ends with it. Mirrors cleanName() in web/app.js."""
    toks = (wine or "").split()
    if vintage:
        for i, t in enumerate(toks):
            m = YEAR_TOKEN.match(t)
            if m and int(m.group(1)) == vintage:
                del toks[i]
                break
    pk = key(producer)
    if pk:
        for k in range(min(6, len(toks) - 1), 0, -1):
            if "".join(key(t) for t in toks[:k]) == pk and _has_letters(" ".join(toks[k:])):
                toks = toks[k:]
                break
            if "".join(key(t) for t in toks[-k:]) == pk and _has_letters(" ".join(toks[:-k])):
                toks = toks[:-k]
                break
    s = tidy(" ".join(t for t in toks))
    s = re.sub(r"\s+([-–—])\s+(?:[-–—]\s+)+", r" \1 ", s)
    return s or (wine or "")
