"""Try new sources without touching sources.json or the stored state.

    python tools/try_sources.py sources_es_mad_shops.json [venue_id ...]

For each source: fetch (robots.txt respected, same code as the daily run), import, then count the bottles the
site would publish (keep_row, distinct wine+producer; MIN_WINES needed) and show a few rows.
"""
from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from dovino import pipeline as P                      # noqa: E402  (loads every region_*.py)
from dovino.fetch import fetch                        # noqa: E402
from dovino.winecat import wine_cat                   # noqa: E402


def body_of(src: dict) -> bytes:
    url = src["list_url"]
    if src.get("pdf_link_pattern"):
        url = P.rediscover_pdf(src["page_url"], src["pdf_link_pattern"]) or url
    if src.get("fetcher"):
        return P.ALL_FETCHERS[src["fetcher"]](src["list_url"])
    fr = fetch(url, None, bool(src.get("ignore_robots")))
    if fr.status != "new":
        raise RuntimeError(f"fetch {fr.status}: {fr.error or ''}")
    return fr.body


def main() -> None:
    srcs = json.loads(Path(sys.argv[1]).read_text())
    only = set(sys.argv[2:])
    for src in srcs:
        if only and src["id"] not in only:
            continue
        try:
            body = body_of(src)
            rows = P.ALL_IMPORTERS[src["importer"]](src["id"], body)
            dicts = [r.__dict__ if hasattr(r, "__dict__") else dict(r) for r in rows]
            kept = [d for d in dicts if P.keep_row(d)]
            distinct = {(d["wine"], d.get("producer")) for d in kept}
            priced = sum(1 for d in kept if d.get("price_bottle"))
            cats = Counter(wine_cat(d.get("section"), d["wine"], d.get("grapes") or "") or "-" for d in kept)
            ok = "OK " if len(distinct) >= P.MIN_WINES else "LOW"
            print(f"{ok} {src['id']}: {len(rows)} rows, {len(kept)} kept, {len(distinct)} distinct, {priced} priced, "
                  f"types {dict(cats)}  sha {hashlib.sha256(body).hexdigest()[:8]}")
            for d in kept[:: max(1, len(kept) // 6)][:6]:
                print("     ", d.get("section"), "|", d["wine"], "|", d.get("producer"), "|", d.get("vintage"), "|",
                      d.get("format_ml"), "|", d.get("price_bottle"))
        except Exception as e:                       # noqa: BLE001
            print(f"ERR {src['id']}: {type(e).__name__}: {str(e)[:200]}")


if __name__ == "__main__":
    main()
