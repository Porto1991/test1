"""Minimal search over out/index.json, as the site would query it.

Usage: python -m dovino.search "barolo 2019" [--max-price 80]
Results with the requested vintage first; other vintages in a separate group.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from rapidfuzz import fuzz

from .textutil import find_vintage, norm_tokens

INDEX = Path(__file__).resolve().parent.parent / "out" / "index.json"


def km(lat1, lon1, lat2, lon2) -> float:
    from math import asin, cos, radians, sin, sqrt
    a = sin(radians(lat2 - lat1) / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(radians(lon2 - lon1) / 2) ** 2
    return 6371 * 2 * asin(sqrt(a))


def search(index: list[dict], query: str, max_price: float | None = None, min_score: int = 85,
           near: tuple[float, float] | None = None, max_km: float | None = None, sort: str = "price"):
    year = find_vintage(query)
    q = " ".join(norm_tokens(query))
    hits = []
    seen = set()
    for r in index:
        doc = " ".join(norm_tokens(f'{r["wine"]} {r.get("producer") or ""} {r.get("region") or ""} {r.get("grapes") or ""}'))
        score = fuzz.token_set_ratio(q, doc) if q else 0
        # every query word must be (approximately) present: avoids "barolo" matching "barbera"
        if score < min_score or not all(any(fuzz.ratio(w, d) >= 85 for d in doc.split()) for w in q.split()):
            continue
        price = r["price_bottle"] or r["price_glass"]
        if max_price is not None and (price is None or price > max_price):
            continue
        dist = km(near[0], near[1], r["lat"], r["lon"]) if near and r.get("lat") else None
        if max_km is not None and (dist is None or dist > max_km):
            continue
        r = dict(r, km=dist)
        dedup = (r["venue_id"], r.get("wine_id", r["wine"]), r["vintage"], r["format_ml"], price)
        if dedup in seen:           # same bottle listed in two sections of one carta
            continue
        seen.add(dedup)
        # relevance tier: query found in the wine name beats query found only in the
        # producer ("barolo" -> Barolo DOCG before "Marchesi di Barolo, Dolcetto")
        # (Vinodromo puts the denomination, e.g. "barolo", in the grape column)
        wine_toks = norm_tokens(f'{r["wine"]} {r.get("grapes") or ""}')
        in_wine = all(any(fuzz.ratio(w, d) >= 85 for d in wine_toks) for w in q.split())
        hits.append((r, price, 0 if in_wine else 1))
    if sort == "distance" and near:
        hits.sort(key=lambda h: (h[2], h[0]["km"] is None, h[0]["km"] or 0, h[1] is None, h[1] or 0))
    else:
        hits.sort(key=lambda h: (h[2], h[1] is None, h[1] or 0))
    hits = [(r, p) for r, p, _ in hits]
    exact = [h for h in hits if year is None or h[0]["vintage"] == year]
    other = [h for h in hits if year is not None and h[0]["vintage"] != year]
    return exact, other


def main() -> None:
    import signal
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument("--max-price", type=float)
    ap.add_argument("--near", help="lat,lon of the user, e.g. 45.4642,9.19 (Duomo)")
    ap.add_argument("--max-km", type=float)
    ap.add_argument("--sort", choices=["price", "distance"], default="price")
    a = ap.parse_args()
    index = json.loads(INDEX.read_text())
    near = tuple(float(x) for x in a.near.split(",")) if a.near else None
    exact, other = search(index, a.query, a.max_price, near=near, max_km=a.max_km, sort=a.sort)

    def show(rows):
        for r, p in rows[:25]:
            kind = "bott." if r["price_bottle"] is not None else ("calice" if r["price_glass"] is not None else "")
            ptxt = f"€{p:>7.2f}" if p is not None else " prezzo n.d."
            where = r.get("venue_name", r["venue_id"])[:16] + (f' {r["km"]:.1f}km' if r.get("km") is not None else "")
            print(f'  {ptxt} {kind:6} {where:23} {r["wine"]} — {r["producer"]} '
                  f'{r["vintage"] or "(annata n.d.)"} {"" if r["format_ml"] == 750 else str(r["format_ml"]) + "ml"}'
                  f'   (controllata {r["checked_at"][:10]})')

    print(f"{len(exact)} risultati")
    show(exact)
    if other:
        print(f"\nAltre annate ({len(other)})")
        show(other)


if __name__ == "__main__":
    main()
