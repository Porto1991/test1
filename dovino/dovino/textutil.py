"""Small text helpers shared by importers and matching."""
from __future__ import annotations

import re
import unicodedata

YEAR_RE = re.compile(r"(?<!\d)(19[5-9]\d|20[0-3]\d)(?!\d)")
PRICE_RE = re.compile(r"(\d{1,4}(?:[.,]\d{1,2})?)")

FORMATS = [
    (re.compile(r"\bjeroboam\b", re.I), 3000),
    (re.compile(r"\bmagnum\b", re.I), 1500),
    (re.compile(r"\b(?:0[.,])?375\b|\b37[.,]5\s*cl\b|\bmezza\b|\bmezze\b", re.I), 375),
    (re.compile(r"\b50\s*cl\b|\b500\s*ml\b|\b0[.,]5\s*l\b", re.I), 500),
]


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def clean_space(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


THOUSANDS_RE = re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+)(?:,(\d{1,2}))?(?![\d])")
ODD_THOUSANDS_RE = re.compile(r"(?<![\d.,])(\d{1,3}(?:(?:[ \u00a0\u202f]|,)\d{3})+),(\d{2})(?![\d])")  # "1 120,00" / "2,100,00"
EN_THOUSANDS_RE = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{3})+)(?:\.(\d{1,2}))?(?![\d,])")  # "1,080.00"


def parse_price(s: str) -> float | None:
    s = (s or "").replace("€", "")
    m = ODD_THOUSANDS_RE.search(s)
    if m:
        return float(re.sub(r"\D", "", m.group(1)) + "." + m.group(2))
    m = THOUSANDS_RE.search(s)              # "1.490,00" / "1.245" (Italian thousands)
    if m:
        return float(m.group(1).replace(".", "") + "." + (m.group(2) or "0"))
    m = EN_THOUSANDS_RE.search(s)
    if m:
        return float(m.group(1).replace(",", "") + "." + (m.group(2) or "0"))
    m = PRICE_RE.search(s)
    if not m:
        return None
    return float(m.group(1).replace(",", "."))


SHORT_YEAR_RE = re.compile(r"[’'‘](\d{2})(?!\d)")


def find_vintage(s: str) -> int | None:
    m = YEAR_RE.search(s or "")
    if m:
        return int(m.group(1))
    m = SHORT_YEAR_RE.search(s or "")          # "Barolo '19"
    if m:
        y = int(m.group(1))
        return 2000 + y if y <= 40 else 1900 + y
    return None


LITRES_RE = re.compile(r"\b(\d{1,2}(?:[.,]\d)?)\s*(?:lt|l|litri)\b\.?", re.I)


def find_format(s: str, default: int = 750) -> int:
    m = LITRES_RE.search(s or "")
    if m:
        return int(float(m.group(1).replace(",", ".")) * 1000)
    for rx, ml in FORMATS:
        if rx.search(s or ""):
            return ml
    return default


# Words that do not identify a wine: removed before matching.
NOISE = {
    "doc", "docg", "igt", "igp", "aoc", "aop", "vdf", "dop",
    "vino", "di", "del", "della", "dei", "d", "la", "le", "il", "lo", "the",
    "az", "agr", "azienda", "agricola", "cantina", "cantine", "tenuta", "domaine", "chateau",
    "dom", "ch", "et", "e", "&",
}
KEEP = {"riserva", "superiore", "classico"}


def norm_tokens(s: str) -> list[str]:
    """Lower-case, strip accents, punctuation and noise words."""
    s = strip_accents((s or "").lower())
    s = re.sub(r"\(.*?\)", " ", s)             # "(Adro, Brescia)" -> place, not identity
    s = re.sub(r"[’'`\"“”«».,;:/\-–]", " ", s)
    toks = [t for t in s.split() if t]
    return [t for t in toks if (t not in NOISE or t in KEEP) and not YEAR_RE.fullmatch(t)
            and not re.fullmatch(r"\d{2}", t)]
