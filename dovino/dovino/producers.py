"""Producer guessed from the wine name, for shops that print the producer inside the title only
(«GIOVANNI ROSSO LANGHE NEBBIOLO 2024», «Pago de Carraovejas Crianza 2021»).

The names come from dovino/producers.json: producers that at least two venues print in their own producer column.
A source opts in with "producer_from_name": true in sources.json. Rows get the flag producer_guess.
"""
from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

FILE = Path(__file__).resolve().parent.parent / "producers.json"
PREFIX = re.compile(r"^(?:bodegas?|bodegues|celler|cellers|vinos|vins|vinyes|domaine|domaines|chateau|maison|cantina|cantine|"
                    r"tenuta|azienda agricola|az agr|fattoria|podere|weingut|herdade|quinta)\s+")


def _n(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


@lru_cache(maxsize=1)
def _table() -> dict[str, str]:
    """normalized name (and its core without «Bodegas», «Domaine»...) -> producer as printed"""
    out: dict[str, str] = {}
    try:
        names = json.loads(FILE.read_text())
    except (OSError, ValueError):
        return out
    for printed in names:
        k = _n(printed)
        if len(k) >= 4:
            out.setdefault(k, printed)
        core = PREFIX.sub("", k)
        if core != k and len(core.split()) >= 2 and len(core) >= 6:
            out.setdefault(core, printed)
    return out


GENERIC = {"dominio", "tesoro", "bodega", "bodegas", "vina", "vinas", "castillo", "casa", "pago", "finca", "clos", "celler",
           "chateau", "domaine", "cantina", "tenuta", "reserva", "gran", "seleccion", "cosecha", "crianza", "brut", "nature"}


def guess(wine: str) -> str | None:
    """the longest known producer whose words appear in a row in the wine name; a one-word name («Numanthia»)
    only at the start of the name and never a generic word («Dominio», «Tesoro»)"""
    t = " " + _n(wine) + " "
    best = None
    for k, printed in _table().items():
        if (" " + k + " ") not in t:
            continue
        if " " not in k and (k in GENERIC or len(k) < 5 or not t.startswith(" " + k + " ")):
            continue
        if best is None or len(k) > len(best[0]):
            best = (k, printed)
    return best[1] if best else None
