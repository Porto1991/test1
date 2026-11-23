"""Opening hours of every venue from OpenStreetMap (Paolo 22/11, point 12).

For each venue in sources.json, looks the venue up by name near its lat/lon and keeps
the OSM `opening_hours` tag. Results go to hours.json ({venue_id: "Mo-Sa 10:00-20:00"}),
never into sources.json. site.py adds them to the search index.

Lookup: Nominatim search with extratags (name + city, then a shortened name), keeping
only a result within MAX_M metres of the venue whose name matches. With --overpass the
Overpass API is asked first (all named objects with opening_hours around the venue).
Polite: one request every PACE seconds, custom User-Agent, results cached in hours.json.

Usage: python tools/hours.py            # only venues not in hours.json yet
       python tools/hours.py --all      # look every venue up again
       python tools/hours.py --overpass # try Overpass first
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
import unicodedata
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
HOURS = ROOT / "hours.json"
UA = {"User-Agent": "DovinoBot/0.1 (wine-list search prototype; opening hours lookup)"}
NOMINATIM = "https://nominatim.openstreetmap.org/search"
OVERPASS = ["https://overpass-api.de/api/interpreter",              # main instance, then a public mirror
            "https://maps.mail.ru/osm/tools/overpass/api/interpreter"]
PACE = 2.0
MAX_M = 250
GENERIC = re.compile(r"\b(enoteca|enoteche|wine ?bar|vineria|ristorante|osteria|trattoria|bottega|cantina|bistrot|"
                     r"vini|vino|wine|shop|store|the|di|del|della|da|la|il|lo|le|e|and|&|s\.?r\.?l\.?)\b")

_last = 0.0
DEAD: set[str] = set()


def polite_get(url: str, **kw) -> requests.Response:
    global _last
    wait = PACE - (time.time() - _last)
    if wait > 0:
        time.sleep(wait)
    try:
        return requests.get(url, headers=UA, timeout=40, **kw)
    finally:
        _last = time.time()


def norm(s: str) -> str:
    s = unicodedata.normalize("NFD", (s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def core(s: str) -> str:
    return re.sub(r"\s+", " ", GENERIC.sub(" ", norm(s))).strip()


def metres(a: float, b: float, c: float, d: float) -> float:
    r = math.pi / 180
    x = math.sin((c - a) * r / 2) ** 2 + math.cos(a * r) * math.cos(c * r) * math.sin((d - b) * r / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(x))


def same_name(venue: str, osm: str, city: str = "") -> bool:
    """'Enoteca Rocchi' ~ 'Rocchi'; 'Wine Milano' is not 'Carrefour Milano' (city names do not count)."""
    drop = set(norm(city).split())
    a = " ".join(w for w in core(venue).split() if w not in drop)
    b = " ".join(w for w in core(osm).split() if w not in drop)
    if not a or not b:
        return norm(venue) == norm(osm)
    if f" {a} " in f" {b} " or f" {b} " in f" {a} ":
        return True
    wa, wb = {w for w in a.split() if len(w) >= 4}, {w for w in b.split() if len(w) >= 4}
    return bool(wa) and len(wa & wb) >= max(1, (len(wa) + 1) // 2)


def via_nominatim(v: dict) -> str | None:
    city = v.get("city") or ""
    names = [v["name"]]
    if core(v["name"]) and core(v["name"]) != norm(v["name"]):
        names.append(core(v["name"]))
    for name in names:
        params = {"format": "jsonv2", "q": f"{name}, {city}", "extratags": 1, "limit": 5, "countrycodes": "it,dk"}
        r = polite_get(NOMINATIM, params=params)
        if r.status_code in (429, 629):           # asked to slow down: wait, then try once more
            time.sleep(60)
            r = polite_get(NOMINATIM, params=params)
        if r.status_code != 200:
            print("  nominatim", r.status_code, file=sys.stderr)
            return None
        best = None
        for x in r.json():
            oh = (x.get("extratags") or {}).get("opening_hours")
            if not oh:
                continue
            d = metres(v["lat"], v["lon"], float(x["lat"]), float(x["lon"]))
            if d <= MAX_M and same_name(v["name"], x.get("name") or "", v.get("city") or "") and (best is None or d < best[0]):
                best = (d, oh)
        if best:
            return best[1]
    return None


def via_overpass(v: dict) -> str | None:
    q = (f'[out:json][timeout:25];nwr(around:{MAX_M},{v["lat"]},{v["lon"]})["name"]["opening_hours"];out tags center;')
    for url in OVERPASS:
        if url in DEAD:
            continue
        try:
            r = polite_get(url, params={"data": q})
            if r.status_code != 200:
                continue
            els = r.json().get("elements", [])
        except (requests.RequestException, ValueError):
            DEAD.add(url)                       # unreachable: use the next instance for the rest of the run
            continue
        best = None
        for el in els:
            t, c = el.get("tags", {}), el.get("center") or el
            if not same_name(v["name"], t.get("name", ""), v.get("city") or "") or "lat" not in c:
                continue
            d = metres(v["lat"], v["lon"], c["lat"], c["lon"])
            if best is None or d < best[0]:
                best = (d, t["opening_hours"])
        return best[1] if best else None
    return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="look every venue up again")
    ap.add_argument("--overpass", action="store_true", help="ask the Overpass API first")
    ap.add_argument("--only", nargs="*", help="venue ids")
    ap.add_argument("--pace", type=float, default=PACE, help="seconds between requests")
    a = ap.parse_args()
    globals()["PACE"] = a.pace
    sources = json.loads((ROOT / "sources.json").read_text())
    hours = json.loads(HOURS.read_text()) if HOURS.exists() else {}
    todo = [s for s in sources if s.get("lat") is not None and s.get("lon") is not None and s.get("importer")
            and (a.all or s["id"] not in hours) and (not a.only or s["id"] in a.only)]
    found = 0
    for i, v in enumerate(todo, 1):
        oh = None
        try:
            if a.overpass:
                oh = via_overpass(v)
            oh = oh or via_nominatim(v)
        except requests.RequestException as e:
            print(f"  error {v['id']}: {e}", file=sys.stderr)
        print(f"[{i}/{len(todo)}] {v['id']}: {oh or '-'}", flush=True)
        if oh:
            hours[v["id"]] = oh.strip()
            found += 1
            HOURS.write_text(json.dumps(dict(sorted(hours.items())), ensure_ascii=False, indent=1) + "\n")
    with_coords = [s for s in sources if s.get("importer") and s.get("lat") is not None]
    print(f"found {found} new; hours known for {sum(s['id'] in hours for s in with_coords)}/{len(with_coords)} venues")


if __name__ == "__main__":
    main()
