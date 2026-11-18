"""Step 4 of the brief: bring different spellings of the same bottle to one wine.

"Barolo Mascarello 2019" and "B. Mascarello Barolo DOCG '19" -> same wine, vintage 2019.

Approach (no LLM):
1. Normalise producer and wine name (accents, case, DOC/DOCG, places in brackets...).
2. Group by producer with fuzzy similarity (typos, "Az. Agr." prefixes).
3. Inside a producer, compare wine names with token-set similarity:
   >= AUTO   -> same wine automatically
   >= REVIEW -> goes to the review queue (human decides once, decision is kept)
Vintage is NOT part of the wine identity: it is an attribute of each listing,
so a search for "Barolo 2019" can also show other vintages in a separate group.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from rapidfuzz import fuzz

from .textutil import norm_tokens

PRODUCER_SIM = 88
AUTO = 90
REVIEW = 75


@dataclass
class CanonicalWine:
    id: int
    producer: str
    name: str
    tokens: str
    producer_tokens: str
    listings: list[dict] = field(default_factory=list)

    @property
    def venues(self) -> set[str]:
        return {r["venue_id"] for r in self.listings}


def _ntext(s: str | None) -> str:
    return " ".join(norm_tokens(s or ""))


def _wine_tokens(row: dict) -> str:
    # Drop producer words from the wine name ("Barolo Mascarello" -> "barolo").
    prod = set(norm_tokens(row.get("producer") or ""))
    toks = [t for t in norm_tokens(row["wine"]) if t not in prod]
    for f in ("magnum", "50cl", "cl", "ml", "500", "375", "btg"):
        toks = [t for t in toks if t != f]
    return " ".join(toks)


def build_catalog(rows: list[dict]) -> tuple[list[CanonicalWine], list[dict]]:
    catalog: list[CanonicalWine] = []
    by_producer: dict[str, list[CanonicalWine]] = {}
    review: list[dict] = []

    for row in rows:
        ptoks = _ntext(row.get("producer"))
        wtoks = _wine_tokens(row)
        # find producer bucket
        bucket_key = None
        for k in by_producer:
            if ptoks and k and fuzz.token_set_ratio(ptoks, k) >= PRODUCER_SIM:
                bucket_key = k
                break
        if bucket_key is None:
            bucket_key = ptoks
            by_producer.setdefault(bucket_key, [])
        best, best_score = None, 0.0
        candidates = []
        for cw in by_producer[bucket_key]:
            s = fuzz.token_set_ratio(wtoks, cw.tokens) if wtoks and cw.tokens else (100.0 if wtoks == cw.tokens else 0.0)
            # token_set_ratio says 100 when one name is a subset of the other
            # ("franciacorta" vs "franciacorta rose"); penalise extra tokens.
            if s == 100 and wtoks != cw.tokens:
                s = fuzz.token_sort_ratio(wtoks, cw.tokens)
            candidates.append((s, cw))
            if s > best_score:
                best, best_score = cw, s
        if best and best_score >= AUTO:
            best.listings.append(row)
            continue
        cw = CanonicalWine(len(catalog) + 1, row.get("producer") or "?", row["wine"], wtoks, ptoks, [row])
        catalog.append(cw)
        by_producer[bucket_key].append(cw)
        doubtful = sorted(((sc, c) for sc, c in candidates
                           if REVIEW <= sc < AUTO and row["venue_id"] not in c.venues),
                          key=lambda x: -x[0])
        if doubtful:
            review.append({
                "new": f'{row["wine"]} — {row.get("producer")} ({row["venue_id"]})',
                "new_id": cw.id,
                "candidates": [{"id": c.id, "score": round(sc, 1),
                                "wine": f'{c.name} — {c.producer} ({", ".join(sorted(c.venues))})'}
                               for sc, c in doubtful[:3]],
            })
    return catalog, review
