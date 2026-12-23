"""Daily run: fetch -> import -> diff/guard -> index -> matching -> report.

Usage:  python -m dovino.pipeline [--offline DIR]
  --offline DIR  read raw sources from DIR/<venue_id>.(html|pdf) instead of the web

Index output (out/index.json): one dict per listing with the WineRow fields (see model.py)
plus venue_name, lat, lon, address, labels_only, checked_at, wine_id and:

  wine_orig, producer_orig  only on rows whose names normalize.py made uniform (point 11 of Paolo's second
                  round): the wine and producer as the list printed them. wine/producer hold the uniform form.

  price_takeaway  optional (float | None, Paolo 22/11 point 16 bis). When a list gives two
                  bottle prices, price_bottle is the price "in sala" (on site) and
                  price_takeaway the price "da asporto" (take-away). None = only one price.
                  Importers can fill it in any of these ways (checked in this order):
                    1. a "price_takeaway" key on the row dict;
                    2. a flag "takeaway:<price>" (e.g. "takeaway:23.5") with price_bottle = on-site price;
                    3. the existing convention: flag "takeaway_price" with price_bottle = take-away
                       price and the on-site price written in `raw` as "sala N", "bottiglia N",
                       "seated N" or "somministrazione N" (prices are then split here).
                  Rows without it are unchanged, so older indexes and importers keep working.
                  site.py appends it as the 10th column of the compact rows (only when present).
"""
from __future__ import annotations

import argparse
import collections
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from .producers import guess as guess_producer
from .audit import coverage, grounding, source_text
from .diffguard import diff_rows, suspicious
import hashlib
import subprocess

from .fetch import FetchResult, StateStore, fetch, polite_sleep, rediscover_pdf
from .importers import IMPORTERS
from .roma import ROMA_FETCHERS, ROMA_IMPORTERS
from .shops import SHOP_FETCHERS, SHOP_IMPORTERS, _is_not_wine

ALL_IMPORTERS = {**IMPORTERS, **SHOP_IMPORTERS, **ROMA_IMPORTERS}
ALL_FETCHERS = {**SHOP_FETCHERS, **ROMA_FETCHERS}

# Region modules (dovino/region_*.py) each expose REGION_IMPORTERS and REGION_FETCHERS.
import importlib  # noqa: E402
import pkgutil  # noqa: E402
for _m in pkgutil.iter_modules([str(Path(__file__).resolve().parent)]):
    if _m.name.startswith("region_"):
        _mod = importlib.import_module(f"dovino.{_m.name}")
        for _reg, _new in ((ALL_IMPORTERS, getattr(_mod, "REGION_IMPORTERS", {})),
                           (ALL_FETCHERS, getattr(_mod, "REGION_FETCHERS", {}))):
            _clash = [k for k in _new if k in _reg and _reg[k] is not _new[k]]
            if _clash:   # two modules with the same name: one would silently replace the other
                raise RuntimeError(f"{_m.name}: importer/fetcher names already used: {_clash}")
            _reg.update(_new)
from .match import build_catalog
from .normalize import normalize_rows

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = ROOT / "out"


MIN_WINES = 40

GLASS_SECTION = re.compile(r"calice|al bicchiere|by the glass|mescita", re.I)
NOT_WINE_SECTION = re.compile(r"distillat|birr|beer|cocktail|liquori\b|liqueur|amari\b|spirit|grapp|gin\b|rum\b|whisk|analcolic|"
                              r"soft drink|caff[eè]|gastronom|food|cucina|gift|regal|degustaz|vermouth|sake", re.I)
GLASS_NAME = re.compile(r"^\s*(calice|bicchiere|glass of)\b|\((?:al\s+)?(?:calice|bicchiere)\)|\bal (?:calice|bicchiere)\b|\bby the glass\b", re.I)


def keep_row(r: dict) -> bool:
    """Bottles of wine only: no by-the-glass offers, spirits, beer, food, gift cards or tastings."""
    if r.get("price_bottle") is None and r.get("price_glass") is not None:
        return False                                   # by-the-glass only
    sec = r.get("section") or ""
    if GLASS_SECTION.search(sec) and r.get("price_bottle") is None:
        return False
    if NOT_WINE_SECTION.search(sec) or GLASS_NAME.search(r["wine"]):
        return False
    return not _is_not_wine(r["wine"])


ONSITE_IN_RAW = re.compile(r"\b(?:sala|bottiglia|seated|somministrazione)\s*:?\s*(?:€\s*)?(\d+(?:[.,]\d{1,2})?)", re.I)


def _num(s: str) -> float:
    return float(s.replace(",", "."))


def with_takeaway(r: dict) -> dict:
    """Fill price_takeaway (see the module docstring) and drop zero prices."""
    r = dict(r)
    for k in ("price_bottle", "price_glass", "price_takeaway"):
        if r.get(k) is not None and r[k] <= 0:
            r[k] = None                                 # "0" on a list means "ask", not free
    take = r.get("price_takeaway")
    flags = r.get("flags") or []
    if take is None:
        take = next((_num(f.split(":", 1)[1]) for f in flags if f.startswith("takeaway:")), None)
    if take is None and "takeaway_price" in flags and r.get("price_bottle") is not None:
        m = ONSITE_IN_RAW.search(r.get("raw") or "")
        onsite = _num(m.group(1)) if m else None
        if onsite and abs(onsite - r["price_bottle"]) > 0.001:
            take, r["price_bottle"] = r["price_bottle"], onsite
    r["price_takeaway"] = take if take and take > 0 else None
    return r


def prev_rows_exist(store: StateStore, vid: str) -> bool:
    return bool(store.load(vid, "rows"))


def group_of(src: dict) -> str:
    """Daily-run group a source belongs to (groups are checked in parallel)."""
    return src.get("group") or {"Milano": "milano", "Roma": "roma"}.get(src.get("city") or "Milano", "altro")


def run(offline: Path | None = None, only_city: str | None = None, only_group: str | None = None,
        index_only: bool = False) -> dict:
    sources = json.loads((ROOT / "sources.json").read_text())
    store = StateStore(DATA / "state")
    raw_dir = DATA / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(exist_ok=True)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    report: dict = {"run_at": now, "venues": []}
    all_rows: list[dict] = []
    fetched: dict = {}

    for src in sources:
        vid = src["id"]
        v = {"id": vid, "name": src["name"]}
        report["venues"].append(v)
        if not src.get("importer"):
            v.update(status="skipped", reason=src.get("notes"))
            continue
        if src.get("publish") is False and not prev_rows_exist(store, vid):
            v.update(status="unpublished", reason=src.get("notes"))
            continue
        is_pdf = bool(src.get("is_pdf") or (src["list_url"].lower().endswith(".pdf") and not src.get("fetcher")))
        prev_state = store.load(vid, "state") or {}
        rewritten = bool(prev_state) and prev_state.get("importer_rev") != src.get("importer_rev")
        if rewritten:
            # the importer was rewritten: read the list again even if it has not changed
            prev_state = {k: v for k, v in prev_state.items() if k not in ("etag", "last_modified", "sha256")}
        prev_rows = store.load(vid, "rows") or []
        if index_only or (only_city and (src.get("city") or "Milano") != only_city) \
                or (only_group and group_of(src) != only_group):
            # partial run (--city): keep the other cities as they were last checked
            all_rows += [dict(r, checked_at=prev_state.get("checked_at")) for r in prev_rows]
            v.update(fetch="not_checked", rows=len(prev_rows))
            continue

        # ---- 1-2: fetch (conditional) --------------------------------------
        if offline:
            p = offline / f"{vid}.{'pdf' if is_pdf else 'html'}"
            body = p.read_bytes()
            status, fr = "new", None
        else:
            url = src["list_url"]
            if src.get("pdf_link_pattern"):
                # follow the link on the venue's page every day: a new upload
                # (new file name, new Drive id) is picked up automatically
                url = rediscover_pdf(src["page_url"], src["pdf_link_pattern"]) or url
                if url != src["list_url"]:
                    v["list_url_now"] = url
            if src.get("fetcher"):
                # multi-page shops/catalogues: one fetch per list_url, shared by venues with several stores
                key = (src["fetcher"], src["list_url"])
                if key not in fetched:
                    try:
                        fetched[key] = ALL_FETCHERS[src["fetcher"]](src["list_url"])
                    except Exception as e:      # network, robots, blocked: keep last valid rows
                        fetched[key] = e
                out = fetched[key]
                if isinstance(out, Exception):
                    fr = FetchResult("error", src["list_url"], error=str(out)[:200])
                else:
                    sha = hashlib.sha256(out).hexdigest()
                    fr = FetchResult("unchanged" if prev_state.get("sha256") == sha else "new", src["list_url"], out, sha256=sha)
                status, body = fr.status, fr.body
            if src.get("render"):
                # platform without a downloadable page: a headless browser renders it
                tool = ROOT / "tools" / f'render_{src["render"]}.js'
                try:
                    out = subprocess.run(["node", str(tool), url], capture_output=True, timeout=300, check=True).stdout
                    sha = hashlib.sha256(out).hexdigest()
                    fr = FetchResult("unchanged" if prev_state.get("sha256") == sha else "new", url, out, sha256=sha)
                except (subprocess.SubprocessError, OSError) as e:
                    fr = FetchResult("error", url, error=str(e)[:200])
                status, body = fr.status, fr.body
            skip_robots = bool(src.get("ignore_robots"))
            if skip_robots:
                v["robots_exception"] = True
            if not src.get("render") and not src.get("fetcher"):
                fr = fetch(url, prev_state if prev_state.get("url") == url else None, skip_robots)
            if fr.status == "error" and is_pdf and src.get("pdf_link_pattern"):
                new_url = rediscover_pdf(src["page_url"], src["pdf_link_pattern"])
                if new_url and new_url != src["list_url"]:
                    v["pdf_rediscovered"] = new_url
                    fr = fetch(new_url, None, skip_robots)
            status, body = fr.status, fr.body
            polite_sleep()
        v["fetch"] = status
        if status in ("error", "blocked_robots"):
            v["error"] = fr.error if fr else None
            all_rows += [dict(r, checked_at=prev_state.get("checked_at")) for r in prev_rows]
            continue
        if status == "unchanged" and prev_rows:
            prev_state["checked_at"] = now
            store.save(vid, "state", prev_state)
            all_rows += [dict(r, checked_at=now) for r in prev_rows]
            v.update(rows=len(prev_rows), change="nessuna")
            continue

        (raw_dir / f"{vid}.{'pdf' if is_pdf else 'html'}").write_bytes(body)

        # ---- 3: import + diff ---------------------------------------------
        try:
            rows = [r.to_dict() for r in ALL_IMPORTERS[src["importer"]](vid, body)]
        except Exception as e:   # a venue that changed its page must not stop the whole group
            v["error"] = f"importer: {type(e).__name__}: {e}"
            all_rows += [dict(r, checked_at=prev_state.get("checked_at")) for r in prev_rows]
            continue
        if src.get("producer_from_name"):
            # shops that print the producer only inside the title: a producer known from other lists (producers.py)
            for r in rows:
                if not r.get("producer") and (p := guess_producer(r["wine"])):
                    r["producer"] = p
                    r["flags"] = [f for f in (r.get("flags") or []) if f != "producer_missing"] + ["producer_guess"]
        if src.get("fetcher"):
            # online shop catalogues mix wine with other goods: keep only rows with a producer
            # (Paolo's minimum: wine name + producer)
            rows = [r for r in rows if r.get("producer")]
        d = diff_rows(prev_rows, rows)
        v["rows"] = len(rows)
        v["change"] = "nessuna" if d.empty else d.summary()

        # ---- 4: guard -----------------------------------------------------
        # a rewritten importer changes many rows on purpose: only an empty or halved list is blocked
        reason = suspicious([] if rewritten and len(rows) >= 0.5 * len(prev_rows) else prev_rows, rows, d,
                            bool(src.get("labels_only")))
        if reason:
            v["blocked"] = reason          # keep last valid version, flag for a human
            all_rows += [dict(r, checked_at=prev_state.get("checked_at")) for r in prev_rows]
            continue

        # ---- quality metrics ----------------------------------------------
        text = source_text(body, is_pdf, "cantina" if vid == "bistrot66" else None,
                           keep_scripts=bool(src.get("render")) or src["importer"] in ("enoweb", "minerale_json"))
        if src.get("render"):
            text = "\n".join(l for ls in json.loads(body)["categories"].values() for l in ls)
        g = grounding(rows, text)
        v["grounded_pct"] = round(100 * g["grounded"] / max(1, g["rows"]), 1)
        v["ungrounded_examples"] = g["ungrounded"][:5]
        v["coverage"] = coverage(rows, text, is_pdf)
        v["with_vintage_pct"] = round(100 * sum(r["vintage"] is not None for r in rows) / max(1, len(rows)), 1)
        v["flags"] = dict(collections.Counter(f.split(":")[0] for r in rows for f in r["flags"]))

        store.save(vid, "rows", rows)
        store.save(vid, "state", {
            "url": fr.url if fr else src["list_url"],
            "etag": fr.etag if fr else None,
            "last_modified": fr.last_modified if fr else None,
            "sha256": fr.sha256 if fr else None,
            "checked_at": now,
            "importer_rev": src.get("importer_rev"),
        })
        all_rows += [dict(r, checked_at=now) for r in rows]

    # ---- 5: index + matching ----------------------------------------------
    # Paolo 19/11 (6, 7): bottles only, and nothing that is not wine
    before = len(all_rows)
    all_rows = [with_takeaway(r) for r in all_rows if keep_row(r)]
    report["dropped_glass_or_not_wine"] = before - len(all_rows)
    # Paolo 19/11: a location is published only with at least MIN_WINES distinct wines (name + producer)
    distinct: dict[str, set] = collections.defaultdict(set)
    for r in all_rows:
        if r.get("producer"):
            distinct[r["venue_id"]].add((r["wine"].lower(), r["producer"].lower()))
    small = {vid for vid in {r["venue_id"] for r in all_rows} if len(distinct[vid]) < MIN_WINES}
    report["below_threshold"] = sorted(small)
    all_rows = [r for r in all_rows if r["venue_id"] not in small]
    meta = {x["id"]: x for x in sources}
    all_rows = [dict(r, venue_name=meta[r["venue_id"]]["name"], lat=meta[r["venue_id"]].get("lat"),
                     lon=meta[r["venue_id"]].get("lon"), address=meta[r["venue_id"]].get("address"),
                     labels_only=bool(meta[r["venue_id"]].get("labels_only")))
                for r in all_rows if meta[r["venue_id"]].get("publish", True)]
    # Paolo, second round (11): uniform wine and producer names (conservative; the printed text is kept in
    # wine_orig / producer_orig on the rows it changes)
    all_rows, report["normalize"] = normalize_rows(all_rows)
    catalog, review = build_catalog(all_rows)
    multi = [c for c in catalog if len(c.venues) > 1]
    report["catalog"] = {
        "listings": len(all_rows),
        "canonical_wines": len(catalog),
        "wines_in_2plus_venues": len(multi),
        "cross_venue_examples": [
            {"wine": c.name, "producer": c.producer,
             "listings": [f'{r["venue_id"]}: {r["wine"]} {r["vintage"] or ""} €{r["price_bottle"] or r["price_glass"]}'
                          for r in c.listings]}
            for c in multi[:15]
        ],
        "review_queue": len(review),
    }
    index = [dict(r, wine_id=c.id) for c in catalog for r in c.listings]
    (OUT / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1))
    (OUT / "review_queue.json").write_text(json.dumps(review, ensure_ascii=False, indent=1))
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", type=Path)
    ap.add_argument("--city", help="check only this city's sources; keep the others as they are")
    ap.add_argument("--group", help="check only this group's sources (milano, roma, nord, centro-sud...)")
    ap.add_argument("--index-only", action="store_true", help="check nothing: rebuild the index from stored rows")
    ap.add_argument("--list-groups", action="store_true", help="print the groups as JSON and exit")
    a = ap.parse_args()
    if a.list_groups:
        srcs = json.loads((ROOT / "sources.json").read_text())
        print(json.dumps(sorted({group_of(x) for x in srcs if x.get("importer")})))
        return
    rep = run(a.offline, a.city, a.group, a.index_only)
    for v in rep["venues"]:
        if v.get("fetch") == "not_checked":
            continue
        print({k: v.get(k) for k in ("id", "fetch", "rows", "change", "blocked", "grounded_pct",
                                      "with_vintage_pct", "flags", "reason", "error") if k in v})
    c = rep["catalog"]
    print(f'\nlistings {c["listings"]} -> {c["canonical_wines"]} vini canonici; '
          f'{c["wines_in_2plus_venues"]} in 2+ locali; {c["review_queue"]} in revisione')


if __name__ == "__main__":
    main()
