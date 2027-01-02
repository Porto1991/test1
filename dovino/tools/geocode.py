"""Fill lat/lon of sources and the map limits of every city (OpenStreetMap Nominatim, 1 request/s).

Usage: python tools/geocode.py            # only what is missing
Writes sources.json (lat, lon) and cities.json ({city: [[south, west], [north, east]]}).
"""
import json
import re
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
UA = {"User-Agent": "DovinoBot/0.1 (prototype; daily wine-list check)"}
BIG = {"Milano", "Roma", "Torino", "Napoli", "Bologna", "Firenze", "Bari", "Verona", "Genova", "Madrid", "Barcelona", "London", "Paris", "New York", "Amsterdam", "Vienna", "San Francisco"}
URL = "https://nominatim.openstreetmap.org/search"


def ask(**params):
    for wait in (1.2, 10, 60, 180):
        time.sleep(wait)
        r = requests.get(URL, params={"format": "json", "limit": 1, "countrycodes": "it,dk,es,gb,fr,us,nl,at", **params}, headers=UA, timeout=30)
        if r.ok and r.text.lstrip().startswith("["):
            return r.json()
        print("  nominatim busy (HTTP", r.status_code, "), retrying")
    return []


def main() -> None:
    sources = json.loads((ROOT / "sources.json").read_text())
    cities_path = ROOT / "cities.json"
    cities = json.loads(cities_path.read_text()) if cities_path.exists() else {}
    for c in sorted({s.get("city") or "Milano" for s in sources if s.get("importer")}):
        if c in cities:
            continue
        res = ask(city=c, featuretype="city") or ask(q=c)
        if res:
            s_, n_, w_, e_ = map(float, res[0]["boundingbox"])
            cities[c] = [[round(s_, 4), round(w_, 4)], [round(n_, 4), round(e_, 4)]]
            print("city", c, cities[c])
        else:
            print("city NOT FOUND", c)
    for s in sources:
        if s.get("lat") or not s.get("address") or not s.get("importer"):
            continue
        city = s.get("city") or "Milano"
        b = cities.get(city)
        street = s["address"].split(",")[0]
        res = ask(street=street, city=city)
        if not res:
            res = ask(q=s["address"])
        if not res and re.search(r"\d", street):
            res = ask(street=re.sub(r"\s*\d+\w*(/\w+)?\s*$", "", street), city=city)
        if res:
            lat, lon = float(res[0]["lat"]), float(res[0]["lon"])
            if b and not (b[0][0] - 0.05 <= lat <= b[1][0] + 0.05 and b[0][1] - 0.05 <= lon <= b[1][1] + 0.05):
                print("OUTSIDE CITY", s["id"], s["address"], lat, lon)
                if city in BIG:
                    continue
                lat, lon = (b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2
                s["geo_approx"] = True
            s["lat"], s["lon"] = round(lat, 5), round(lon, 5)
        elif b and city not in BIG:
            # small town: its centre is close enough for a map pin and a distance
            s["lat"], s["lon"] = round((b[0][0] + b[1][0]) / 2, 5), round((b[0][1] + b[1][1]) / 2, 5)
            s["geo_approx"] = True
            print("TOWN CENTRE", s["id"], s["address"])
        else:
            print("NOT FOUND", s["id"], s["address"])
    (ROOT / "sources.json").write_text(json.dumps(sources, ensure_ascii=False, indent=2))
    cities_path.write_text(json.dumps(cities, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
