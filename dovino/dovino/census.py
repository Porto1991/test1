"""Automatic census: which venues publish a wine list (with prices) on their own site.

Input : OSM export (overpass JSON) of Milan wine shops / wine bars.
Output: out/census.json with one verdict per venue:
  html_prices | pdf_text | pdf_image | platform:<name> | no_list | site_error | suspicious_site

Rule from Paolo: only venues with a real wine list on their own website go in.

Usage: python -m dovino.census path/to/osm.json
"""
from __future__ import annotations

import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from .fetch import UA, allowed_by_robots
from .importers import enoweb, minerale_json, pdf_to_text, squarespace_menu

GENERIC = {"squarespace_menu": squarespace_menu, "minerale_json": minerale_json}
ENOWEB_URL = re.compile(r"https?://app\.enoweb\.com/carte/[\w.-]+/\d+(?:/\w\w/?)?", re.I)


def try_generic(url: str, body: bytes, auto: dict) -> None:
    """Run the format-generic importers on a page; keep the one that extracts most rows."""
    for name, fn in GENERIC.items():
        try:
            rows = fn("x", body)
        except Exception:
            continue
        if len(rows) > auto.get("rows", 0):
            auto.update(importer=name, url=url, rows=len(rows),
                        priced=sum(1 for r in rows if r.price_bottle or r.price_glass))


def try_enoweb(html: str, auto: dict) -> None:
    for link in sorted(set(ENOWEB_URL.findall(html)))[:2]:
        r = _get(link)
        if r is None:
            continue
        try:
            rows = enoweb("x", r.content)
        except Exception:
            continue
        if len(rows) > auto.get("rows", 0):
            auto.update(importer="enoweb", url=link, rows=len(rows),
                        priced=sum(1 for x in rows if x.price_bottle or x.price_glass))

OUT = Path(__file__).resolve().parent.parent / "out"
TIMEOUT = 20

LINK_WORDS = re.compile(r"carta[\s_-]*(dei[\s_-]*)?vini|cartavini|wine[\s_-]*list|\bvini\b|\bwines?\b|cantina|bottiglie|enoteca|menu|carta", re.I)
STRONG_LINK = re.compile(r"carta[\s_-]*(dei[\s_-]*)?vini|cartavini|wine[\s_-]*list|lista[\s_-]*vini", re.I)
PLATFORMS = {
    "leggimenu": "leggimenu", "enoweb": "enoweb", "taac": "taac", "menumal": "menumal",
    "plateform.app": "plateform", "menudigitale": "menudigitale", "dish.co": "dish",
    "glideapps": "glide", "qrmenu": "qrmenu", "mymenu": "mymenu",
}
SPAM = re.compile(r"casin[oò]|slot|scommess|poker|plinko|viagra|bonus di benvenuto", re.I)
WINE_WORDS = re.compile(
    r"\b(doc|docg|igt|igp|aoc|brut|extra brut|pas dos[eé]|riserva|barolo|barbaresco|chianti|brunello|"
    r"franciacorta|champagne|prosecco|nebbiolo|sangiovese|chardonnay|pinot|riesling|sauvignon|"
    r"barbera|merlot|cabernet|vermentino|fiano|greco|aglianico|syrah|grenache|chenin|annata|\d{4})\b", re.I)
PRICE = re.compile(r"(€\s*\d{1,4}(?:[.,]\d{2})?|\b\d{1,4}(?:[.,]\d{2})?\s*€|\b\d{2,3}[.,]00\b)")


def _get(url: str) -> requests.Response | None:
    try:
        if not allowed_by_robots(url):
            return None
        r = requests.get(url, headers={"User-Agent": UA}, timeout=TIMEOUT)
        if r.encoding is None or r.encoding.lower() == "iso-8859-1":
            r.encoding = "utf-8"      # no charset header: assume UTF-8, not Latin-1 ("€" broke)
        return r if r.status_code == 200 else None
    except requests.RequestException:
        return None


def score_text(text: str) -> tuple[int, int]:
    """(wine-ish lines with a price, wine-ish lines). A real list has dozens."""
    lines = [l for l in text.splitlines() if l.strip()]
    winey = [l for l in lines if WINE_WORDS.search(l)]
    priced = 0
    for i, l in enumerate(lines):
        if WINE_WORDS.search(l) and (PRICE.search(l) or any(PRICE.search(x) for x in lines[i + 1:i + 7])):
            priced += 1
    return priced, len(winey)


def html_text(html: str) -> str:
    s = BeautifulSoup(html, "lxml")
    for t in s(["script", "style", "noscript"]):
        t.decompose()
    return s.get_text("\n")


def candidate_links(base: str, html: str) -> list[str]:
    s = BeautifulSoup(html, "lxml")
    host = urlparse(base).netloc.removeprefix("www.")
    strong, weak = [], []
    for a in s.find_all("a", href=True):
        href = urljoin(base, a["href"])
        label = f'{a.get_text(" ", strip=True)} {a["href"]}'
        if href.startswith(("mailto:", "tel:")) or "#" in a["href"][:1]:
            continue
        same_site = urlparse(href).netloc.removeprefix("www.") == host
        platform = any(p in href for p in PLATFORMS)
        if not (same_site or platform or href.lower().endswith(".pdf")):
            continue
        if STRONG_LINK.search(label) or (href.lower().endswith(".pdf") and LINK_WORDS.search(label)):
            strong.append(href)
        elif LINK_WORDS.search(label) or platform:
            weak.append(href)
    seen, out = set(), []
    for h in strong + weak:
        if h not in seen:
            seen.add(h)
            out.append(h)
    return out[:8]


def check_venue(v: dict) -> dict:
    site = v["website"]
    if not site.startswith("http"):
        site = "https://" + site
    res = {**v, "website": site, "verdict": "no_list", "list_url": None, "priced_lines": 0}
    home = _get(site)
    if home is None:
        res["verdict"] = "site_error"
        return res
    htext = html_text(home.text)
    if SPAM.search(htext[:5000]) and not WINE_WORDS.search(htext[:5000]):
        res["verdict"] = "suspicious_site"
        return res
    best = ("no_list", None, 0, 0)
    auto: dict = {}
    try_enoweb(home.text, auto)
    hints = [v["list_hint"]] if v.get("list_hint") else []
    for link in hints + [home.url] + candidate_links(home.url, home.text):
        plat = next((n for k, n in PLATFORMS.items() if k in link), None)
        if plat == "enoweb":
            try_enoweb(link, auto)
        if plat and link != home.url:
            if best[0] == "no_list":
                best = (f"platform:{plat}", link, 0, 0)
            continue
        r = home if link == home.url else _get(link)
        if r is None:
            continue
        ctype = r.headers.get("Content-Type", "")
        if "pdf" in ctype or link.lower().endswith(".pdf"):
            try:
                txt = pdf_to_text(r.content)
            except Exception:
                txt = ""
            priced, winey = score_text(txt)
            kind = "pdf_text" if len(txt.strip()) > 200 else "pdf_image"
        else:
            priced, winey = score_text(html_text(r.text))
            kind = "html_prices"
            try_generic(link, r.content, auto)
            if link != home.url:
                try_enoweb(r.text, auto)
            # page that only embeds a platform widget
            for k, n in PLATFORMS.items():
                if k in r.text and priced < 10:
                    kind, priced = f"platform:{n}", max(priced, 0)
        if kind == "pdf_image" and best[0] == "no_list":
            best = (kind, link, 0, 0)
        if priced > best[2] or (kind.startswith("platform") and best[0] == "no_list"):
            best = (kind, link, priced, winey)
    kind, link, priced, winey = best
    # e-commerce platforms our generic shop importers read (whole catalogue, not one page)
    h = home.text.lower()
    shop = ("shopify" if "cdn.shopify.com" in h else "woocommerce" if "woocommerce" in h
            else "prestashop" if "prestashop" in h else "ecwid" if "ecwid" in h else None)
    if shop:
        res["shop"] = shop
    # a real carta: at least 15 priced wine lines (a few glasses on a food menu is not a carta)
    if kind in ("html_prices", "pdf_text") and priced < 15:
        kind = "no_list" if priced < 5 else "few_wines"
    res.update(verdict=kind, list_url=link, priced_lines=priced, wine_lines=winey)
    if auto.get("rows", 0) >= 15:          # a generic importer already reads this carta
        res["auto"] = auto
        res["verdict"] = f'auto:{auto["importer"]}'
        res["list_url"] = auto["url"]
        res["priced_lines"] = auto["priced"]
    return res


def load_osm(path: Path) -> list[dict]:
    els = json.loads(path.read_text())["elements"]
    out, seen = [], set()
    for e in els:
        t = e.get("tags", {})
        site = t.get("website") or t.get("contact:website")
        if not site or site in seen:
            continue
        seen.add(site)
        out.append({
            "name": t.get("name", "?"), "website": site,
            "lat": e.get("lat") or e.get("center", {}).get("lat"),
            "lon": e.get("lon") or e.get("center", {}).get("lon"),
            "address": " ".join(filter(None, [t.get("addr:street"), t.get("addr:housenumber")])),
            "osm_type": t.get("shop") and "shop" or t.get("amenity"),
        })
    return out


def load_list(path: Path) -> list[dict]:
    """Hand-made list: [{"name", "website", "wine_list_url"}]."""
    out = []
    for e in json.loads(path.read_text()):
        if e.get("website") or e.get("wine_list_url"):
            out.append({"name": e["name"], "website": e.get("website") or e["wine_list_url"],
                        "list_hint": e.get("wine_list_url")})
    return out


def main() -> None:
    src = Path(sys.argv[1])
    data = json.loads(src.read_text())
    venues = load_osm(src) if isinstance(data, dict) else load_list(src)
    with ThreadPoolExecutor(max_workers=6) as ex:     # different hosts, so still polite per site
        results = list(ex.map(check_venue, venues))
    OUT.mkdir(exist_ok=True)
    (OUT / "census.json").write_text(json.dumps(results, ensure_ascii=False, indent=1))
    from collections import Counter
    print(Counter(r["verdict"].split(":")[0] for r in results))
    for r in sorted(results, key=lambda r: -r["priced_lines"]):
        print(f'{r["verdict"]:22} {r["priced_lines"]:4}  {r["name"][:32]:32} {r["list_url"] or r["website"]}')


if __name__ == "__main__":
    main()
