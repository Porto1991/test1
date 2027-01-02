"""Static portal generator: out/index.json + sources.json -> site/ (Italian at /, English at /en/, Spanish at /es/)

  index.html            search (client-side, web/app.js)
  enoteche.html         venues ordered by distance
  carta/<venue>.html    every carta in the same format, with source and check date
  carte.html, about.html, for-venues.html, report.html, privacy.html, cookies.html, terms.html, contact.html
  data/venues.json      venues, the per-city files and town names that are wine names (shared by the languages)
  data/c/<city>.json    compact rows of one city: the search loads only the cities it needs
  _redirects            Netlify: "/" goes to /en/ for visitors outside Italy (IP country), unless they chose a language
  sitemap.xml, robots.txt

Usage: python -m dovino.site [--base-url https://dovino.it] [--noindex]
"""
from __future__ import annotations

import argparse
import collections
import html
import json
import re
import urllib.parse
import shutil
import unicodedata
from pathlib import Path

from .i18n import DRAFT, LANGS, PAGES, T
from .winecat import venue_cats
from .normalize import apostrophes, clean_name, normalize_rows
from .textutil import strip_accents

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
OUT = ROOT / "out"
SITE = ROOT / "site"
AROUND_KM = 10          # radius for "N vini intorno a te" (not shown to users)
RADIUS_KM = 50          # with a position set, results stop here unless the user widens it (Paolo 22/11, 11)
RADII = (5, 10, 25, 50, 100)

NOINDEX = False         # preview deploys: keep search engines out until launch
BASE = ""
COMPANY: dict = {}
CITIES: list[str] = []                      # cities on the site, from sources.json
# Map limits per city (municipality bounding box): the map never leaves the user's city.
CITY_BOUNDS = json.loads((Path(__file__).resolve().parent.parent / "cities.json").read_text()) \
    if (Path(__file__).resolve().parent.parent / "cities.json").exists() else {}
CITY_EN = {"Den Haag": "The Hague", "Milano": "Milan", "Roma": "Rome", "Torino": "Turin", "Firenze": "Florence", "Napoli": "Naples", "Venezia": "Venice",
           "Genova": "Genoa", "Mantova": "Mantua", "Padova": "Padua", "Siracusa": "Syracuse",
           "København": "Copenhagen", "Copenaghen": "Copenhagen"}
CITY_ES = {"Milano": "Milán", "Torino": "Turín", "Firenze": "Florencia", "Napoli": "Nápoles", "Venezia": "Venecia",
           "Genova": "Génova", "Mantova": "Mantua", "Padova": "Padua", "Bologna": "Bolonia", "Siracusa": "Siracusa",
           "København": "Copenhague", "Copenaghen": "Copenhague", "Copenhagen": "Copenhague", "London": "Londres", "Paris": "París", "New York": "Nueva York", "Vienna": "Viena", "Den Haag": "La Haya"}
CITY_IT = {"Copenhagen": "Copenaghen", "København": "Copenaghen", "Barcelona": "Barcellona", "London": "Londra", "Paris": "Parigi", "Den Haag": "L'Aia"}
# Cities outside Italy (a venue can also say "country": "DK" in sources.json)
CITY_COUNTRY = {"Copenhagen": "DK", "København": "DK", "Copenaghen": "DK", "Frederiksberg": "DK", "Aarhus": "DK",
                "Madrid": "ES", "Barcelona": "ES", "London": "GB", "Paris": "FR", "New York": "US",
                "Amsterdam": "NL", "Vienna": "AT", "San Francisco": "US"}
COUNTRY_NAME = {"it": {"IT": "Italia", "DK": "Danimarca", "ES": "Spagna", "GB": "Regno Unito", "FR": "Francia", "US": "Stati Uniti", "NL": "Paesi Bassi", "AT": "Austria"},
                "en": {"IT": "Italy", "DK": "Denmark", "ES": "Spain", "GB": "United Kingdom", "FR": "France", "US": "United States", "NL": "Netherlands", "AT": "Austria"},
                "es": {"IT": "Italia", "DK": "Dinamarca", "ES": "España", "GB": "Reino Unido", "FR": "Francia", "US": "Estados Unidos", "NL": "Países Bajos", "AT": "Austria"}}
CURRENCY_OF = {"DK": "DKK", "GB": "GBP", "US": "USD"}
COUNTRIES: list[str] = []                   # countries on the site, Italy first
CITY_CC: dict = {}                          # city -> country code, from its venues
EUR_PER = {"EUR": 1, "DKK": 0.134, "GBP": 1.17, "USD": 0.92}          # rough rates, only to order mixed-currency prices
HOURS_FILE = ROOT / "hours.json"            # {venue_id: OSM opening_hours}, filled by tools/hours.py


def city_name(c: str, lang: str) -> str:
    if lang == "es":
        return CITY_ES.get(c, c)
    return CITY_EN.get(c, c) if lang == "en" else CITY_IT.get(c, c)


def country_of(s: dict) -> str:
    return (s.get("country") or CITY_COUNTRY.get(s.get("city") or "") or
            ("DK" if (s.get("currency") or "").upper() == "DKK" else "IT")).upper()


def cities_txt(lang: str) -> str:
    if len(CITIES) > 4:                      # many towns: say the country (or countries) instead of a long list
        names = [COUNTRY_NAME[lang].get(c, c) for c in COUNTRIES or ["IT"]]
    else:
        names = [city_name(c, lang) for c in CITIES]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + f' {T[lang]["and"]} ' + names[-1]


def everywhere(lang: str) -> str:
    """Label of the widest radius: 'Tutta Italia' while the site is Italy-only, else neutral."""
    return T[lang]["all_italy"] if COUNTRIES in ([], ["IT"]) else T[lang]["everywhere"]

e = html.escape

ICON_SEARCH = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/></svg>'
ICON_FILTER = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M4 8h9M17 8h3M4 16h3M11 16h9"/><circle cx="15" cy="8" r="2"/><circle cx="9" cy="16" r="2"/></svg>'
ICON_PIN = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M12 21s-6.5-6.2-6.5-11a6.5 6.5 0 0 1 13 0c0 4.8-6.5 11-6.5 11z"/><circle cx="12" cy="10" r="2.2"/></svg>'
ICON_X = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>'
ICON_LIST = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.5" cy="6" r=".6"/><circle cx="4.5" cy="12" r=".6"/><circle cx="4.5" cy="18" r=".6"/></svg>'
ICON_TARGET = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/><circle cx="12" cy="12" r="6.5"/><circle cx="12" cy="12" r="2"/></svg>'
ICON_CHECK = '<svg class="ck" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg>'
ICON_MAP = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M3 6.5l6-2.5 6 2.5 6-2.5v13.5l-6 2.5-6-2.5-6 2.5z"/><path d="M9 4v13.5M15 6.5V20"/></svg>'


def nice(s: str | None) -> str:
    """Title-case names that the source wrote all upper or all lower case."""
    if not s:
        return ""
    if s == s.upper() or s == s.lower():
        return re.sub(r"(^|[\s\-'’(«\"“])([a-zà-ú])", lambda m: m.group(1) + m.group(2).upper(), s.lower())
    return s


def euro(n: float | None, cur: str = "EUR", lang: str = "it") -> str:
    """Price in the venue's currency: '45 €', '7,50 €' (Italian), '€45' (English), '450 kr'."""
    if n is None:
        return ""
    v = str(int(n)) if n == int(n) else f"{n:.2f}"
    if lang != "en":
        v = v.replace(".", ",")
    if cur == "EUR":
        return v + "\u00a0€" if lang != "en" else "€" + v
    if cur in ("DKK", "SEK", "NOK"):
        return v + "\u00a0kr"
    if cur == "GBP":
        return "£" + v
    if cur == "USD":
        return "$" + v
    return f"{cur}\u00a0{v}"


def price_html(r: dict, t: dict, cur: str = "EUR", lang: str = "it", tag: str = "div") -> str:
    """Bottle price on the right; when the list also gives the take-away price, 'asporto 34 €' under it (Paolo 22/11, 16)."""
    pb, pt = r.get("price_bottle"), r.get("price_takeaway")
    if pb is not None:
        sub = f'<small>{t["asporto"]} {euro(pt, cur, lang)}</small>' if pt is not None else ""
        return f'<{tag} class="price">{euro(pb, cur, lang)}{sub}</{tag}>'
    if pt is not None:
        return f'<{tag} class="price"><small class="only">{t["asporto"]}</small>{euro(pt, cur, lang)}</{tag}>'
    return f'<{tag} class="price nd">{t["price_nd"]}</{tag}>'


def hours_btn(v: dict, lang: str) -> str:
    """(i) next to a venue name; it opens the opening days and hours inline, under the name (Paolo 22/11, 12)."""
    t = T[lang]
    return (f'<button type="button" class="ibtn" aria-expanded="false" aria-label="{e(t["hours_label"])}" '
            f'title="{e(t["hours_label"])}">i</button>')


def maps_url(v: dict) -> str:
    """The venue's page on Google Maps (a search by name and address: free, no API key)."""
    where = v.get("address") or city_name(v.get("city") or "", "it")
    return "https://www.google.com/maps/search/?api=1&query=" + urllib.parse.quote(f'{v["name"]}, {where}')


def hours_box(v: dict, lang: str) -> str:
    """What the (i) opens (Paolo, second round, 2): the hours known from OpenStreetMap, if any (app.js turns
    the OSM syntax into a table of the week), and always the link «Orari su Google Maps»."""
    raw = v.get("hours") or ""
    return (f'<div class="hrs-box" hidden><div class="hrs" data-hours="{e(raw)}"></div>'
            f'<a class="gmaps" href="{e(maps_url(v))}" target="_blank" rel="noopener">{e(T[lang]["hours_maps"])}</a></div>')


def fmt_name(ml: int | None) -> str:
    """Bottle size as on the mockup: '75 cl', '37,5 cl', 'Magnum 1,5 l'."""
    if not ml:
        return ""
    if ml < 1000:
        return f"{ml / 10:g} cl".replace(".", ",")
    return ("Magnum " if ml == 1500 else "") + f"{ml / 1000:g} l".replace(".", ",")


def date_fmt(iso: str | None, lang: str) -> str:
    if not iso:
        return ""
    return f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}"


def prefix(lang: str) -> str:
    return "" if lang == "it" else f"{lang}/"


def type_class(ty: str | None) -> str:
    """CSS class of a venue type: its colour (bordeaux restaurants, gold wine shops, green wine bars)."""
    return "t-" + (ty or "enoteca").replace(" ", "")


def tdot(ty: str | None) -> str:
    return f'<i class="tdot {type_class(ty)}" aria-hidden="true"></i>'


def venue_meta(v: dict, lang: str, with_phone: bool = False) -> str:
    """Type line under a venue name, with the type's coloured dot: '● Enoteca' (and the phone)."""
    t = T[lang]
    name = t["types"].get(v.get("type") or "", "")
    out = (tdot(v.get("type")) + e(name)) if name else ""
    if with_phone and v.get("phone"):
        tel = re.sub(r"[^\d+]", "", v["phone"])
        out += f'<a class="tel" href="tel:{tel}">{e(v["phone"])}</a>'
    return out


def num(n: int, lang: str) -> str:
    return f"{n:,}".replace(",", "." if lang != "en" else ",")


def radius_options(lang: str, selected=RADIUS_KM) -> str:
    t = T[lang]
    return ("".join(f'<option value="{k}"{" selected" if k == selected else ""}>{t["within_km"].format(n=k)}</option>' for k in RADII)
            + f'<option value="all"{" selected" if selected == "all" else ""}>{e(everywhere(lang))}</option>')


def sheet_head(title: str, sub: str, lang: str) -> str:
    return (f'<div class="sh-head"><div><h2>{title}</h2><p class="sh-sub">{sub}</p></div>'
            f'<button type="button" class="xbtn" data-close aria-label="{e(T[lang]["close"])}">{ICON_X}</button></div>')


def sheets(lang: str) -> str:
    """Position sheet «Dove sei?» (Paolo, second round, 9): first thing on opening the site while no position
    is set; «Usa la mia posizione» asks the browser, or an address with suggestions."""
    t = T[lang]
    return f"""
<dialog id="posSheet" class="sheet lsheet" aria-labelledby="posTitle">
<button type="button" class="xbtn" id="posX" data-close aria-label="{e(t["close"])}">{ICON_X}</button>
<h2 id="posTitle" tabindex="-1" autofocus>{t["pos_title"]}</h2><p class="ls-intro">{t["pos_intro"]}</p>
<button type="button" class="btn-p" id="geo">{ICON_TARGET}<span>{t["use_mine"]}</span></button>
<p class="addr-msg" id="addrMsg" aria-live="polite"></p>
<span class="or">{t["or"]}</span>
<form id="addrForm" autocomplete="off"><div class="ac"><span class="ic">{ICON_PIN}</span><input id="addr" type="text" autocomplete="off" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="addrList" placeholder="{e(t["address_ph"])}" aria-label="{e(t["address_label"])}"><ul id="addrList" class="ac-list" role="listbox" hidden></ul></div></form>
<small class="ls-note">{t["pos_small"]}</small></dialog>"""


def type_chips(lang: str, counts: dict | None = None) -> str:
    """Venue type chips (all on at the start, at least one stays on), each with its colour."""
    t = T[lang]
    return "".join(f'<button type="button" class="tchip" data-type="{k}" aria-pressed="true">{ICON_CHECK}{tdot(k)}{e(lbl)}'
                   + (f' <small data-n>{counts.get(k, 0)}</small>' if counts is not None else "") + '</button>'
                   for k, lbl in t["type_chips"])


def legend(lang: str) -> str:
    t = T[lang]
    return ('<div class="legend">' + "".join(f'<span>{tdot(k)}{e(lbl)}</span>' for k, lbl in t["type_chips"])
            + f'<span><i class="tdot t-me" aria-hidden="true"></i>{e(t["you"])}</span></div>')


def country_select(lang: str, sel_id: str) -> str:
    """«Stato» before «Città» (Paolo 29/12): it narrows the city menu; the script picks the user's country."""
    t = T[lang]
    opts = "".join(f'<option value="{c}">{e(COUNTRY_NAME[lang].get(c, c))}</option>'
                   for c in sorted(COUNTRIES, key=lambda c: strip_accents(COUNTRY_NAME[lang].get(c, c))))
    return f'<label for="{sel_id}">{t["country_label"]}</label><select id="{sel_id}"><option value="">{t["all_countries"]}</option>{opts}</select>'


def CITIES_SORTED(lang: str) -> list[str]:   # noqa: N802
    return sorted(CITIES, key=lambda c: strip_accents(city_name(c, lang)).lower())


def posline(lang: str) -> str:
    t = T[lang]
    return (f'<p class="posline"><span class="ic">{ICON_PIN}</span><span id="posLabel">{t["pos_not_set"]}</span> '
            f'<button type="button" class="link" id="posBtn">{t["set"]}</button></p>')


def searchbar(lang: str, up: str, home: bool) -> str:
    t = T[lang]
    action = "" if home else f' action="{up}{prefix(lang)}index.html"'
    filt = (f'<button type="button" class="icbtn" id="filterBtn" aria-label="{t["filters"]}">{ICON_FILTER}</button>' if home else "")
    return (f'<form class="sbar" id="form" role="search"{action}><span class="ic">{ICON_SEARCH}</span>'
            f'<input id="q" name="q" type="search" inputmode="search" enterkeyhint="search" autocomplete="off" '
            f'placeholder="{t["try_with"]} Mascarello" aria-label="{e(t["search_label"])}">{filt}</form>')


def shared_cfg(lang: str) -> str:
    return "window.DVC=" + json.dumps({"lang": lang, "aroundKm": AROUND_KM, "radiusKm": RADIUS_KM, "everywhere": everywhere(lang),
                                       "t": T[lang]["js"], "countries": {cc: COUNTRY_NAME[lang].get(cc, cc) for cc in COUNTRIES},
                                       "cities": {c: {"name": city_name(c, lang), "bounds": CITY_BOUNDS.get(c), "cc": CITY_CC.get(c, "IT")}
                                                                      for c in CITIES}}, ensure_ascii=False) + ";\n"


def page(lang: str, path: str, title: str, desc: str, body: str, *, home: bool = False, head: str = "",
         scripts: str = "", alt: bool = True) -> str:
    """path: site-relative path of this page without language prefix, e.g. 'carta/x.html'."""
    t = T[lang]
    full = prefix(lang) + path
    up = "../" * full.count("/")
    me = f"{BASE}/{full}".replace("/index.html", "/") if BASE else ""
    links = ""
    if BASE:
        links = f'<link rel="canonical" href="{e(me)}">'
        if alt:
            for l2 in LANGS:
                links += f'<link rel="alternate" hreflang="{l2}" href="{e((BASE + "/" + prefix(l2) + path).replace("/index.html", "/"))}">'
            links += f'<link rel="alternate" hreflang="x-default" href="{e((BASE + "/en/" + path).replace("/index.html", "/"))}">'
    # the shared part of the settings (texts, cities) is one file per language (cfg.js), not repeated in every page
    cfg = json.dumps({"root": up, "home": up + prefix(lang)}, ensure_ascii=False)
    if home:
        header = ""
    else:
        header = (f'<header class="top"><div class="wrap"><a class="logo" href="{up}{prefix(lang)}index.html" aria-label="Dovino">'
                  f'<img src="{up}logo.svg" alt="Dovino™" width="111" height="32"></a>{searchbar(lang, up, False)}</div>'
                  f'<div class="wrap">{posline(lang)}</div></header>')
    foot_links = "".join(f'<a href="{up}{prefix(lang)}{k}.html">{e(lbl)}</a>' for k, lbl in t["footer"])
    office = COMPANY.get("registered_office") or ""
    place = re.sub(r"^.*\d{5}\s+", "", office) or office
    switch = " ".join(
        f'<a href="{up}{prefix(l2)}{path}" data-lang="{l2}" hreflang="{l2}"{" aria-current=\"true\"" if l2 == lang else ""}>{l2.upper()}</a>'
        for l2 in LANGS)
    c = COMPANY
    na = f'<i>{t["tbd"]}</i>'
    company_rows = "".join(f"<dt>{lbl}</dt><dd>{e(str(val)) if val else na}</dd>" for lbl, val in (
        (t["office"], c.get("registered_office")), (t["cf_vat"], c.get("vat")), (t["register"], c.get("register")),
        (t["rea"], c.get("rea")), (t["capital"], c.get("share_capital")), (t["pec"], c.get("pec"))))
    return f"""<!doctype html>
<html lang="{t["html_lang"]}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="format-detection" content="telephone=no">
{'<meta name="robots" content="noindex">' if NOINDEX else ''}<title>{e(title)}</title><meta name="description" content="{e(desc)}">{links}
<link rel="icon" href="{up}favicon.ico" sizes="48x48"><link rel="icon" href="{up}icon.svg" type="image/svg+xml"><link rel="icon" href="{up}icon-192.png" type="image/png" sizes="192x192"><link rel="apple-touch-icon" href="{up}apple-touch-icon.png">
<link rel="stylesheet" href="{up}fonts.css"><link rel="stylesheet" href="{up}style.css">{head}
<script src="{up}{prefix(lang)}cfg.js"></script><script>window.DV=Object.assign({{}},window.DVC,{cfg})</script></head>
<body class="{'is-home' if home else 'is-page'}">
{header}
<main class="wrap">{body}</main>
{sheets(lang)}
<footer><div class="wrap">
<nav class="flinks">{foot_links}</nav>
<p class="langs" aria-label="{t["lang_label"]}">{switch}</p>
<p class="legal">{e(t["service_line"].format(name=c.get("name", ""), place=place))} · {e(t["tm_line"])}<br>
{t["vat"]} <button type="button" class="link small" id="coBtn" aria-label="{e(t["company_data"])}">{e(c.get("vat", ""))}</button> · <a href="{up}{prefix(lang)}cookies.html">{e(t["cookie_link"])}</a></p>
</div></footer>
<dialog id="coSheet" class="sheet"><h2>{t["company_data"]}</h2><p>{e(t["service_of"].format(name=c.get("name", "")))}</p><dl class="co">{company_rows}</dl>
<p class="co-links"><a href="{up}{prefix(lang)}terms.html">{e(t["terms"])}</a> · <a href="{up}{prefix(lang)}cookies.html">{e(t["cookie_link"])}</a></p>
<div class="sheet-actions"><button type="button" class="ghost" data-close>{t["close"]}</button></div></dialog>
{scripts}<script src="{up}app.js"></script></body></html>"""


# ---------------------------------------------------------------- pages
def view_tabs(lang: str, tid: str, icons: bool) -> str:
    t = T[lang]
    il, im = (f'{ICON_LIST}', f'{ICON_MAP}') if icons else ("", "")
    return (f'<div class="tabs big" id="{tid}"><button type="button" data-view="list" aria-pressed="true">{il}{t["list"]}</button>'
            f'<button type="button" data-view="map" aria-pressed="false">{im}{t["map"]}</button></div>')


def build_home(lang: str, venues: list[dict], n_rows: int) -> str:
    t = T[lang]
    prices = "".join(f'<option value="{p}">{t["up_to"].format(p=p)}</option>' for p in (30, 50, 80, 120, 200, 350))
    cities = "".join(f'<option value="{e(c)}" data-cc="{CITY_CC.get(c, "IT")}">{e(city_name(c, lang))}</option>' for c in CITIES_SORTED(lang))
    body = f"""
<div class="home" id="home">
<a class="biglogo" href="index.html" aria-label="Dovino"><img src="{"../" if lang != "it" else ""}logo.svg" alt="Dovino™"></a>
<p class="tagline">{t["tagline"]}</p>
{searchbar(lang, "", True)}
<div class="understood" id="understood" hidden></div>
<div class="active" id="active"></div>
<p class="around" id="around" hidden></p>
<p class="nearby"><a href="enoteche.html">{t["nearby_link"]}</a></p>
{posline(lang)}
</div>
<div class="rhead" id="bar" hidden><p class="count" id="count"></p>
<div class="rtools"><button type="button" class="ghost" id="filterBtn2">{t["filters"]}</button>
<select id="sort" aria-label="{t["count_bar"]}"><option value="dist">{t["sort_dist"]}</option><option value="price">{t["sort_price"]}</option></select></div>
<p class="arealine" id="areaLine"></p>
{view_tabs(lang, "tabs", False)}</div>
<div id="results" aria-live="polite"></div>
<div id="mapBox" hidden><div id="map"></div>{legend(lang)}</div>
<section id="wine" class="wine" hidden aria-live="polite"></section>
<dialog id="filterSheet" class="sheet">{sheet_head(t["filters"], t["filters_note"], lang)}
<div class="sh-body"><label>{t["venue_types"]}</label><div class="typechips" id="typeChips">{type_chips(lang)}</div>
{country_select(lang, "country")}
<label for="city">{t["city_label"]}</label><select id="city"><option value="">{t["all_cities"]}</option>{cities}</select>
<label for="annata">{t["vintage"]}</label><select id="annata"><option value="">{t["any_vintage"]}</option></select>
<label for="maxPrice">{t["max_price"]}</label><select id="maxPrice"><option value="">{t["any_price"]}</option>{prices}</select>
<label for="radius">{t["distance"]}</label><select id="radius">{radius_options(lang)}</select></div>
<div class="sh-foot"><button type="button" class="link" id="reset">{t["reset"]}</button><button type="button" data-close>{t["done"]}</button></div></dialog>
<noscript><p><a href="carte.html">{t["noscript"]}</a></p></noscript>"""
    head = '<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.css">'
    scripts = '<script src="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js"></script>'
    return page(lang, "index.html", t["home_title"].format(cities=cities_txt(lang)), t["home_desc"].format(cities=cities_txt(lang)), body, home=True, head=head, scripts=scripts)


def maps_link(v: dict) -> str:
    """Address that opens the venue in the phone's maps app."""
    if not v.get("address"):
        return ""
    return (f'<a class="maplink" href="{e(maps_url(v))}" target="_blank" rel="noopener">'
            f'{ICON_PIN}{e(v["address"])}</a>')


def tel_link(v: dict) -> str:
    if not v.get("phone"):
        return ""
    tel = re.sub(r"[^\d+]", "", v["phone"])
    return f'<a class="tel" href="tel:{tel}">{e(v["phone"])}</a>'


def build_venues(lang: str, venues: list[dict]) -> str:
    """«Locali vicino a te»: city, list or map; name + (i), type, phone, address · N vini, distance (Paolo 22/11, 2 3 8 12 13)."""
    t = T[lang]
    types = t["types"]
    items = "".join(
        f'<div class="ven" data-lat="{v["lat"] if v["lat"] is not None else ""}" data-lon="{v["lon"] if v["lon"] is not None else ""}" '
        f'data-city="{e(v["city"])}" data-type="{e(v.get("type") or "enoteca")}" data-type-name="{e(types.get(v.get("type") or "", ""))}">'
        f'<div class="vmain"><span class="vn"><a href="carta/{v["id"]}.html"><b>{e(v["name"])}</b></a>{hours_btn(v, lang)}</span>'
        f'{hours_box(v, lang)}<span class="vt">{venue_meta(v, lang)}</span>{tel_link(v)}'
        f'<span class="vaddr">{maps_link(v)} · {t["n_wines"].format(n=num(v["n"], lang))}{" · " + t["no_prices"] if v["labels_only"] else ""}</span></div>'
        f'<em class="dist"></em></div>' for v in venues)
    cities = "".join(f'<option value="{e(c)}" data-cc="{CITY_CC.get(c, "IT")}">{e(city_name(c, lang))}</option>' for c in CITIES_SORTED(lang))
    body = f"""<h1>{t["venues_h1"]}</h1>
<p class="lead">{t["venues_sub"]}</p>
<p class="cityrow">{country_select(lang, "vcountry")}</p>
<p class="cityrow"><label for="vcity">{t["city_label"]}</label><select id="vcity"><option value="">{t["all_cities"]}</option>{cities}</select></p>
<p class="cityrow" id="vradRow"><label for="vradius">{t["distance"]}</label><select id="vradius">{radius_options(lang)}</select></p>
<div class="typerow"><span id="vtypesLbl">{t["venue_types"]}</span><div class="typechips" id="vtypes" role="group" aria-labelledby="vtypesLbl">{type_chips(lang, {})}</div><p class="hint" id="vhint" aria-live="polite"></p></div>
{view_tabs(lang, "vtabs", True)}
<div class="venues" id="venues">{items}</div><div id="vmapBox" hidden><div id="vmap" class="vmap"></div>{legend(lang)}<p class="note">{t["map_note"]}</p></div>"""
    head = '<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.css">'
    scripts = '<script src="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js"></script>'
    return page(lang, "enoteche.html", t["venues_title"].format(cities=cities_txt(lang)), t["venues_desc"].format(cities=cities_txt(lang)),
                body, head=head, scripts=scripts)


CARTA_JS = """<script>
(function(){
 var norm=function(s){return (s||'').toLowerCase().normalize('NFD').replace(/[\\u0300-\\u036f]/g,'').replace(/[^a-z0-9]+/g,' ').trim()};
 var rows=[].slice.call(document.querySelectorAll('.wl .wr')), inp=document.getElementById('f');
 rows.forEach(function(r){r._t=' '+norm(r.textContent)});
 function apply(q,filter){var t=norm(q).split(' ').filter(function(x){return x&&!/^(19|20)\\d\\d$/.test(x)}),first=null;
  rows.forEach(function(r){var ok=t.length>0&&t.every(function(x){return r._t.indexOf(' '+x)>=0});
   r.classList.toggle('hit',ok&&!filter);r.classList.toggle('hide',filter&&t.length>0&&!ok);if(ok&&!first)first=r});
  [].forEach.call(document.querySelectorAll('h2.sec'),function(h){var l=h.nextElementSibling;h.hidden=l.hidden=filter&&t.length>0&&!l.querySelector('.wr:not(.hide)')});
  return first}
 var q=new URLSearchParams(location.search).get('w');
 if(q){inp.value=q;apply(q,true)}
 inp.addEventListener('input',function(){apply(inp.value,true)});
 var x=document.getElementById('back');
 if(x)x.addEventListener('click',function(ev){try{if(document.referrer&&new URL(document.referrer).origin===location.origin&&history.length>1){ev.preventDefault();history.back()}}catch(e){}});
})();
</script>"""


def build_carta(lang: str, v: dict, rows: list[dict]) -> str:
    """Carta of a venue (Paolo 22/11, 6 7 16): by section, bottle price on the right and «asporto 34 €» under it."""
    t = T[lang]
    cur = v.get("currency", "EUR")
    sections: dict[str, list[dict]] = collections.OrderedDict()
    for r in rows:
        if "_secfix" in r:                          # section title carried over by the import: the wine's colour
            sec = t["js"]["cats"].get(r["_secfix"], "").capitalize() if r["_secfix"] else t["wines_word"].capitalize()
        else:
            sec = nice(r["section"]) or t["wines_word"].capitalize()
        sections.setdefault(sec, []).append(r)
    parts = []
    for i, (sec, rs) in enumerate(sections.items()):
        wrs = []
        for r in rs:
            sub = ", ".join(x for x in (nice(r["producer"]), str(r["vintage"]) if r["vintage"] else t["nv"], fmt_name(r["format_ml"])) if x)
            name = nice(clean_name(r["wine"], r["producer"], r["vintage"]))
            wrs.append(f'<div class="wr"><div class="wn"><b>{e(name)}</b><span>{e(sub)}</span></div>{price_html(r, t, cur, lang)}</div>')
        parts.append(f'<h2 class="sec" id="s{i}">{e(sec)}</h2><div class="wl">{"".join(wrs)}</div>')
    labels = f'<p class="note">{t["labels_only_note"]}</p>' if v.get("labels_only") else ""
    d = date_fmt(v["checked"], lang)
    meta = " · ".join(x for x in (venue_meta(v, lang), maps_link(v)) if x)
    body = f"""<section class="venue-head"><div class="vh-top"><h1>{e(v["name"])}{hours_btn(v, lang)}</h1>
<a class="xbtn" id="back" href="../enoteche.html" aria-label="{e(t["close"])}">{ICON_X}</a></div>
{hours_box(v, lang)}<p class="vh-meta">{meta}</p>
<p class="vh-meta"><span class="checked" data-date="{e((v["checked"] or "")[:10])}" data-n="{len(rows)}">{t["checked_line"].format(date=d, n=num(len(rows), lang))}</span></p>
<p class="source"><a href="{e(v["url"])}" rel="nofollow noopener">{t["original"]}</a>{" · " + tel_link(v) if v.get("phone") else ""}</p>{labels}</section>
<div class="search"><input id="f" type="search" placeholder="{t["search_in_carta"]}" aria-label="{t["search_in_carta"]}"></div>
{"".join(parts)}"""
    return page(lang, f'carta/{v["id"]}.html', t["carta_title"].format(name=v["name"], city=city_name(v["city"], lang)),
                t["carta_desc"].format(name=v["name"], n=len(rows), date=d, city=city_name(v["city"], lang)), body, scripts=CARTA_JS)


def build_static(lang: str, key: str) -> str:
    title, body = PAGES[lang][key]
    c = COMPANY
    email = f'<a href="mailto:{e(c["email"])}">{e(c["email"])}</a>' if c.get("email") else f'<i>{T[lang]["email_tbd"]}</i>'
    company = f'{e(c.get("name", ""))}, {T[lang]["vat"]} {e(c.get("vat", ""))}'
    body = body.replace("{email}", email).replace("{company}", company).replace("{draft}", DRAFT[lang])
    return page(lang, f"{key}.html", f"{title} | Dovino", title, f"<article class='text'><h1>{e(title)}</h1>{body}</article>")


def build_cartas(lang: str, venues: list[dict]) -> str:
    """All the cartas by city (the «Vini presenti in più locali» pages are gone: Paolo, second round, 7)."""
    t = T[lang]
    parts = []
    for c in CITIES:
        cartas = "".join(f'<a href="carta/{v["id"]}.html"><b>{t["carta_h1"].format(name=e(v["name"]))}</b> '
                         f'<span>· {t["n_wines"].format(n=num(v["n"], lang))} · {t["checked_on"].format(date=date_fmt(v["checked"], lang))}</span></a>'
                         for v in venues if v["city"] == c)
        hub = (f'<p class="vh-meta"><a href="vini/{slug(CITY_SLUG_NAME(c))}.html">{e(SEO_T[lang]["hub_link"].format(city=city_name(c, lang)))}</a></p>'
               if c in SEO_HUBS else "")
        parts.append(f'<h2>{e(city_name(c, lang))}</h2>{hub}<div class="list">{cartas}</div>')
    return page(lang, "carte.html", t["cartas_title"].format(cities=cities_txt(lang)), t["cartas_desc"].format(cities=cities_txt(lang)),
                f'<h1>{t["cartas_h1"]}</h1>{"".join(parts)}')


REDIRECTS = """# Home page language (Netlify): an explicit choice wins, then the IP country.
/  /en/  302!  Cookie=dv_en
/  /es/  302!  Cookie=dv_es
/  /index.html  200!  Cookie=dv_it
/  /index.html  200!  Country=it,sm,va
/  /es/  302!  Country=es,mx,ar,co,cl,pe,ve,ec,gt,cu,bo,do,hn,py,sv,ni,cr,pa,uy,pr,ad
/  /en/  302!
"""


# ---------------------------------------------------------------- build
# ---------------------------------------------------------------- search-engine pages (wine x city)
# One page per producer and per appellation in each city with enough venues, so that a search like
# «Barolo Milano» or «Bartolo Mascarello Roma» can land on Dovino. Paths: cantine/<city>/<producer>.html,
# vini/<city>/<appellation>.html, and a hub per city at vini/<city>.html.
SEO_HUBS: set = set()   # cities with a hub page (linked from carte.html)
SEO_MIN_VENUES = 3          # a page only when the wine is in at least this many venues of the city
PAGES_PER_LANG = 7650        # pages per language: 3 languages plus data and assets stay under Netlify's 25,000 files
SEO_MAX_PER_VENUE = 8       # appellation pages: wines shown per venue (the carta has the rest)
APPELLATIONS = [            # (name shown, regex on the accent-free lower-case text of wine + section)
    ("Barolo", r"\bbarolo\b"), ("Barbaresco", r"\bbarbaresco\b"), ("Brunello di Montalcino", r"\bbrunello\b"),
    ("Rosso di Montalcino", r"\brosso di montalcino\b"), ("Vino Nobile di Montepulciano", r"\bnobile di montepulciano\b"),
    ("Chianti Classico", r"\bchianti classico\b"), ("Bolgheri", r"\bbolgheri\b"), ("Sassicaia", r"\bsassicaia\b"),
    ("Tignanello", r"\btignanello\b"), ("Ornellaia", r"\bornellaia\b"), ("Amarone", r"\bamarone\b"),
    ("Valpolicella Ripasso", r"\bripasso\b"), ("Soave", r"\bsoave\b"), ("Lugana", r"\blugana\b"),
    ("Franciacorta", r"\bfranciacorta\b"), ("Trento DOC", r"\btrento ?doc\b|\btrentodoc\b"),
    ("Prosecco", r"\bprosecco\b|\bvaldobbiadene\b"), ("Champagne", r"\bchampagne\b"), ("Etna", r"\betna\b"),
    ("Taurasi", r"\btaurasi\b"), ("Fiano di Avellino", r"\bfiano di avellino\b"), ("Greco di Tufo", r"\bgreco di tufo\b"),
    ("Aglianico del Vulture", r"\baglianico del vulture\b"), ("Montepulciano d'Abruzzo", r"\bmontepulciano d.?abruzzo\b"),
    ("Trebbiano d'Abruzzo", r"\btrebbiano d.?abruzzo\b"), ("Verdicchio", r"\bverdicchio\b"),
    ("Primitivo", r"\bprimitivo\b"), ("Langhe Nebbiolo", r"\blanghe nebbiolo\b|\bnebbiolo langhe\b"),
    ("Barbera d'Alba", r"\bbarbera d.?alba\b"), ("Barbera d'Asti", r"\bbarbera d.?asti\b"), ("Dolcetto", r"\bdolcetto\b"),
    ("Roero Arneis", r"\barneis\b"), ("Gavi", r"\bgavi\b"), ("Timorasso", r"\btimorasso\b"),
    ("Valtellina", r"\bvaltellina\b|\bsforzato\b|\bsfursat\b"), ("Lambrusco", r"\blambrusco\b"),
    ("Sagrantino", r"\bsagrantino\b"), ("Cannonau", r"\bcannonau\b"), ("Vermentino", r"\bvermentino\b"),
    ("Riesling", r"\briesling\b"), ("Gewürztraminer", r"\bgewurztraminer\b"), ("Pinot Nero", r"\bpinot nero\b|\bpinot noir\b"),
    ("Chablis", r"\bchablis\b"), ("Sancerre", r"\bsancerre\b"), ("Châteauneuf-du-Pape", r"\bchateauneuf\b"),
    ("Rioja", r"\brioja\b"),
    ("Ribera del Duero", r"\bribera del duero\b"),
    ("Priorat", r"\bpriorat\b"),
    ("Albariño", r"\balbarino\b|\brias baixas\b"),
    ("Jerez", r"\bjerez\b|\bsherry\b|\bmanzanilla\b|\bamontillado\b|\boloroso\b"),
    ("Cava", r"\bcava\b|\bcorpinnat\b"),
    ("Bierzo", r"\bbierzo\b|\bmencia\b"),
]
_APP_RX = [(n, re.compile(rx)) for n, rx in APPELLATIONS]
SEO_T = {
    "it": {"prod_title": "Vini di {x} a {city}: dove trovarli e prezzi | Dovino",
           "app_title": "{x} a {city}: dove berlo e prezzi in carta | Dovino",
           "desc": "{n} vini {of}{x} in {m} enoteche, wine bar e ristoranti di {city}, con il prezzo in carta. Aggiornato il {date}.",
           "of_prod": "di ", "of_app": "", "h1": "{x} a {city}",
           "lead": "{n} vini in {m} locali di {city}, con il prezzo in carta. Aggiornato il {date}.",
           "search": "Cerca «{x}» su Dovino", "more": "altri {n} nella carta", "carta": "Vedi la carta",
           "hub_title": "Vini a {city}: cantine e denominazioni nelle carte dei locali | Dovino",
           "hub_desc": "Dove trovare i vini delle grandi cantine e denominazioni a {city}: enoteche, wine bar e ristoranti con il prezzo in carta.",
           "hub_h1": "Vini a {city}", "hub_apps": "Denominazioni", "hub_prods": "Cantine", "hub_link": "Cantine e denominazioni a {city}",
           "n_venues": "{m} locali"},
    "en": {"prod_title": "{x} wines in {city}: where to find them and prices | Dovino",
           "app_title": "{x} in {city}: where to drink it and wine-list prices | Dovino",
           "desc": "{n} {x} wines in {m} wine shops, wine bars and restaurants in {city}, with the wine-list price. Updated {date}.",
           "of_prod": "", "of_app": "", "h1": "{x} in {city}",
           "lead": "{n} wines in {m} venues in {city}, with the wine-list price. Updated {date}.",
           "search": "Search «{x}» on Dovino", "more": "{n} more on the wine list", "carta": "See the wine list",
           "hub_title": "Wines in {city}: producers and appellations on local wine lists | Dovino",
           "hub_desc": "Where to find the wines of great producers and appellations in {city}: wine shops, wine bars and restaurants with prices.",
           "hub_h1": "Wines in {city}", "hub_apps": "Appellations", "hub_prods": "Producers", "hub_link": "Producers and appellations in {city}",
           "n_venues": "{m} venues"},
    "es": {"prod_title": "Vinos de {x} en {city}: dónde encontrarlos y precios | Dovino",
           "app_title": "{x} en {city}: dónde beberlo y precios en carta | Dovino",
           "desc": "{n} vinos {of}{x} en {m} vinotecas, bares de vinos y restaurantes de {city}, con el precio en carta. Actualizado el {date}.",
           "of_prod": "de ", "of_app": "", "h1": "{x} en {city}",
           "lead": "{n} vinos en {m} locales de {city}, con el precio en carta. Actualizado el {date}.",
           "search": "Buscar «{x}» en Dovino", "more": "{n} más en la carta", "carta": "Ver la carta",
           "hub_title": "Vinos en {city}: bodegas y denominaciones en las cartas de los locales | Dovino",
           "hub_desc": "Dónde encontrar los vinos de las grandes bodegas y denominaciones en {city}: vinotecas, bares de vinos y restaurantes con el precio en carta.",
           "hub_h1": "Vinos en {city}", "hub_apps": "Denominaciones", "hub_prods": "Bodegas", "hub_link": "Bodegas y denominaciones en {city}",
           "n_venues": "{m} locales"},
}


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", strip_accents(s).lower()).strip("-") or "x"


def seo_groups(index: list[dict], venues: list[dict]) -> dict:
    """{city: {"prod": {slug: (name, rows)}, "app": {slug: (name, rows)}}} for groups with enough venues."""
    city_of = {v["id"]: v["city"] for v in venues}
    prod: dict = collections.defaultdict(list)
    app: dict = collections.defaultdict(list)
    for r in index:
        c = city_of.get(r["venue_id"])
        if not c:
            continue
        if r.get("producer"):
            prod[(c, slug(r["producer"]))].append(r)
        txt = strip_accents(f'{r["wine"]} {r.get("section") or ""}').lower()
        for n, rx in _APP_RX:
            if rx.search(txt):
                app[(c, slug(n))].append((n, r))
    out: dict = collections.defaultdict(lambda: {"prod": {}, "app": {}})
    for (c, s), pairs in app.items():
        rows = [r for _, r in pairs]
        if len({r["venue_id"] for r in rows}) >= SEO_MIN_VENUES:
            out[c]["app"][s] = (pairs[0][0], rows)
    # Netlify takes at most 25,000 files per deploy: producer pages fill what is left of the budget, the producers
    # found in the most venues first
    n_app = sum(len(g["app"]) for g in out.values())
    budget = max(0, PAGES_PER_LANG - len(venues) - n_app - 2 * len(out) - 40)
    cand = [(len({r["venue_id"] for r in rows}), c, s, rows) for (c, s), rows in prod.items()]
    cand = sorted((x for x in cand if x[0] >= SEO_MIN_VENUES), key=lambda x: (-x[0], x[1], x[2]))[:budget]
    for _, c, s, rows in cand:
        name = collections.Counter(nice(r["producer"]) for r in rows).most_common(1)[0][0]
        out[c]["prod"][s] = (name, rows)
    return out


def build_seo_page(lang: str, city: str, kind: str, sl: str, name: str, rows: list[dict], vmap: dict) -> str:
    t, st = T[lang], SEO_T[lang]
    up = "../../"
    cn = city_name(city, lang)
    by_v: dict = collections.defaultdict(list)
    for r in rows:
        by_v[r["venue_id"]].append(r)
    # venues that print prices first, then the ones with the most matching wines
    order = sorted(by_v, key=lambda vid: (not any(r["price_bottle"] for r in by_v[vid]), -len(by_v[vid]), vmap[vid]["name"]))
    date = date_fmt(max(vmap[vid]["checked"] or "" for vid in order), lang)
    parts = []
    for vid in order:
        v, rs = vmap[vid], sorted(by_v[vid], key=lambda r: (nice(r["wine"]), r["vintage"] or 0, r["price_bottle"] or 0))
        cur = v.get("currency", "EUR")
        cap = SEO_MAX_PER_VENUE if kind == "app" else 40
        wrs = []
        for r in rs[:cap]:
            sub = ", ".join(x for x in (nice(r["producer"]) if kind == "app" else "",
                                        str(r["vintage"]) if r["vintage"] else t["nv"], fmt_name(r["format_ml"])) if x)
            wn = nice(clean_name(r["wine"], r["producer"], r["vintage"]))
            wrs.append(f'<div class="wr"><div class="wn"><b>{e(wn)}</b><span>{e(sub)}</span></div>{price_html(r, t, cur, lang)}</div>')
        more = f'<p class="vh-meta"><a href="{up}carta/{vid}.html">{st["more"].format(n=len(rs) - cap)}</a></p>' if len(rs) > cap else ""
        meta = venue_meta(v, lang)
        parts.append(f'<h2 class="sec"><a href="{up}carta/{vid}.html">{e(v["name"])}</a></h2>'
                     f'<p class="vh-meta">{meta}</p><div class="wl">{"".join(wrs)}</div>{more}')
    n, m = len(rows), len(order)
    q = urllib.parse.quote(name)
    body = (f'<section class="venue-head"><h1>{e(st["h1"].format(x=name, city=cn))}</h1>'
            f'<p class="vh-meta">{e(st["lead"].format(n=num(n, lang), m=num(m, lang), city=cn, date=date))}</p>'
            f'<p class="source"><a href="{up}index.html?q={q}">{e(st["search"].format(x=name))}</a> · '
            f'<a href="../{slug(CITY_SLUG_NAME(city))}.html">{e(st["hub_link"].format(city=cn))}</a></p></section>'
            + "".join(parts))
    title = st["prod_title" if kind == "prod" else "app_title"].format(x=name, city=cn)
    desc = st["desc"].format(n=num(n, lang), m=num(m, lang), x=name, city=cn, date=date,
                             of=st["of_prod" if kind == "prod" else "of_app"])
    folder = "cantine" if kind == "prod" else "vini"
    return page(lang, f"{folder}/{slug(CITY_SLUG_NAME(city))}/{sl}.html", title, desc, body)


def CITY_SLUG_NAME(c: str) -> str:   # noqa: N802  (paths use the Italian city name)
    return city_name(c, "it")


def build_seo_hub(lang: str, city: str, groups: dict) -> str:
    st = SEO_T[lang]
    cn = city_name(city, lang)
    cs = slug(CITY_SLUG_NAME(city))

    def links(kind: str, folder: str) -> str:
        items = sorted(groups[kind].items(), key=lambda kv: (-len({r["venue_id"] for r in kv[1][1]}), kv[1][0]))
        return "".join(f'<a href="../{folder}/{cs}/{s}.html"><b>{e(nm)}</b> '
                       f'<span>· {st["n_venues"].format(m=num(len({r["venue_id"] for r in rows}), lang))}</span></a>'
                       for s, (nm, rows) in items)
    body = (f'<h1>{e(st["hub_h1"].format(city=cn))}</h1>'
            + (f'<h2>{st["hub_apps"]}</h2><div class="list">{links("app", "vini")}</div>' if groups["app"] else "")
            + (f'<h2>{st["hub_prods"]}</h2><div class="list">{links("prod", "cantine")}</div>' if groups["prod"] else ""))
    return page(lang, f"vini/{cs}.html", st["hub_title"].format(city=cn), st["hub_desc"].format(city=cn), body)


def build(base_url: str = "", noindex: bool = False) -> dict:
    global NOINDEX, BASE, COMPANY
    NOINDEX, BASE = noindex, base_url.rstrip("/")
    COMPANY = json.loads((ROOT / "company.json").read_text())
    index = json.loads((OUT / "index.json").read_text())
    from .pipeline import keep_row, with_takeaway
    index = [with_takeaway(r) for r in index if keep_row(r)]   # also applied in the pipeline; kept here for older indexes
    index, norm_stats = normalize_rows(index)                   # idem (point 11); rows already normalised are kept
    hours = json.loads(HOURS_FILE.read_text()) if HOURS_FILE.exists() else {}
    sources = {s["id"]: s for s in json.loads((ROOT / "sources.json").read_text())}
    if SITE.exists():
        shutil.rmtree(SITE)
    (SITE / "data").mkdir(parents=True)
    for lang in LANGS:
        (SITE / prefix(lang) / "carta").mkdir(parents=True, exist_ok=True)
    for f in ("style.css", "fonts.css", "app.js", "logo.svg", "icon.svg", "favicon.ico", "apple-touch-icon.png",
              "icon-48.png", "icon-96.png", "icon-192.png", "icon-512.png"):
        shutil.copy(WEB / f, SITE / f)
    shutil.copytree(WEB / "fonts", SITE / "fonts")
    for f in WEB.glob("google*.html"):      # Google Search Console ownership file (must stay online)
        shutil.copy(f, SITE / f.name)

    by_venue: dict[str, list[dict]] = collections.defaultdict(list)
    for r in index:
        by_venue[r["venue_id"]].append(r)
    venues = []
    for vid, rows in by_venue.items():
        s = sources[vid]
        venues.append({"id": vid, "name": apostrophes(s["name"], names=True), "lat": s.get("lat"), "lon": s.get("lon"),
                       "address": apostrophes(s["address"]) if s.get("address") else s.get("address"),
                       "type": s.get("type"), "phone": s.get("phone"),
                       "checked": max(r["checked_at"] or "" for r in rows), "url": s.get("page_url") or s["list_url"],
                       "labels_only": bool(s.get("labels_only")), "n": len(rows), "city": s.get("city") or "Milano"})
        cur = (s.get("currency") or CURRENCY_OF.get(country_of(s)) or "EUR").upper()
        if cur != "EUR":
            venues[-1]["currency"] = cur
        if hours.get(vid):
            venues[-1]["hours"] = hours[vid]
    global CITIES, COUNTRIES
    CITIES = sorted({v["city"] for v in venues}, key=lambda c: (c != "Milano", c))
    COUNTRIES = sorted({country_of(sources[v["id"]]) for v in venues}, key=lambda c: (c != "IT", c))
    CITY_CC.clear()
    CITY_CC.update({v["city"]: country_of(sources[v["id"]]) for v in venues})
    venues.sort(key=lambda v: (CITIES.index(v["city"]), v["labels_only"], -v["n"]))
    vidx = {v["id"]: i for i, v in enumerate(venues)}

    # compact rows: [venue, wine, producer, vintage, format, price bottle (in sala), price glass, extra search text, wine id,
    #                price take-away, [wine, producer] as printed]   (the last two only when present: take-away price
    #                when the list gives it, the printed text when point 11 changed the names)
    def compact(r: dict) -> list:
        a = [vidx[r["venue_id"]], r["wine"], r["producer"] or "", r["vintage"], r["format_ml"], r["price_bottle"], r["price_glass"],
             " ".join(x for x in (r.get("grapes"), r.get("region")) if x)[:80], r["wine_id"], r.get("price_takeaway")]
        if "wine_orig" in r:
            a.append([r["wine_orig"], r.get("producer_orig") or ""])
        while a[-1] is None:
            a.pop()
        return a
    # one file per city (the phone loads only the cities around it, Paolo 29/12 «da mobile molto lento»), rows grouped
    # by venue so a city is one run of global row numbers: data/c/<city>.json = {"o": first row number, "rows", "cat"}
    # one letter per row in cat: r red, w white, s sparkling, p rosé, d sweet, o orange, - unknown (phrase search)
    index = sorted(index, key=lambda r: vidx[r["venue_id"]])
    rows = [compact(r) for r in index]
    cat_of = {}
    for i0 in range(len(index)):                    # rows are grouped by venue: one check per list (venue_cats)
        if i0 and index[i0]["venue_id"] == index[i0 - 1]["venue_id"]:
            continue
        i1 = i0
        while i1 < len(index) and index[i1]["venue_id"] == index[i0]["venue_id"]:
            i1 += 1
        for k, (c, wrong) in enumerate(venue_cats(index[i0:i1])):
            cat_of[i0 + k] = c
            if wrong:                               # the carta shows these under their colour, not the wrong title
                index[i0 + k]["_secfix"] = c
    cat = "".join(cat_of[i] or "-" for i in range(len(index)))
    (SITE / "data" / "c").mkdir(parents=True)
    shards, i = [], 0
    for c in CITIES:
        j = i
        while j < len(rows) and venues[rows[j][0]]["city"] == c:
            j += 1
        f = slug(c)
        while any(x[1] == f for x in shards):   # two cities with the same slug
            f += "-2"
        (SITE / "data" / "c" / f"{f}.json").write_text(json.dumps({"o": i, "rows": rows[i:j], "cat": cat[i:j]},
                                                                  ensure_ascii=False, separators=(",", ":")))
        shards.append([c, f, i, j - i])
        i = j
    # town names found in at least 40 wine names («Barolo», «Montalcino»): a city only with «a» / «in» before it
    nw = lambda x: " " + " ".join(re.sub(r"[^a-z0-9]+", " ", unicodedata.normalize("NFD", x.lower())
                                                .encode("ascii", "ignore").decode()).split()) + " "   # noqa: E731
    names = {nw(n) for c in CITIES for n in (c, city_name(c, "it"), city_name(c, "en"), city_name(c, "es"))}
    wstrs = [nw((r.get("wine_orig") + " " if r.get("wine_orig") else "") + r["wine"] + " "
                + " ".join(x for x in (r.get("grapes"), r.get("region")) if x)[:80]) for r in index]
    one = collections.Counter(t for w in wstrs for t in set(w.split()))
    blob = "\n".join(wstrs)
    wn = sorted(n.strip() for n in names if n.strip()
                and (one[n.strip()] if " " not in n.strip() else blob.count(n)) >= 40)
    (SITE / "data" / "venues.json").write_text(json.dumps({"venues": venues, "shards": shards, "wn": wn, "nrows": len(rows)},
                                                          ensure_ascii=False, separators=(",", ":")))

    urls = []
    seo = seo_groups(index, venues)
    SEO_HUBS.clear()
    SEO_HUBS.update(c for c, g in seo.items() if g["prod"] or g["app"])
    for lang in LANGS:
        p = SITE / prefix(lang)
        w = lambda rel, s: (p / rel).write_text(s)   # noqa: E731
        w("cfg.js", shared_cfg(lang))
        w("index.html", build_home(lang, venues, len(rows)))
        w("enoteche.html", build_venues(lang, venues))
        w("carte.html", build_cartas(lang, venues))
        for key in PAGES[lang]:
            w(f"{key}.html", build_static(lang, key))
        for v in venues:
            w(f'carta/{v["id"]}.html', build_carta(lang, v, by_venue[v["id"]]))
        urls += [prefix(lang) + x for x in ["", "enoteche.html", "carte.html", *(f"{k}.html" for k in PAGES[lang]),
                                             *(f'carta/{v["id"]}.html' for v in venues)]]
        vmap = {v["id"]: v for v in venues}
        for c, g in seo.items():
            cs = slug(CITY_SLUG_NAME(c))
            for kind, folder in (("prod", "cantine"), ("app", "vini")):
                if g[kind]:
                    (p / folder / cs).mkdir(parents=True, exist_ok=True)
                for s, (nm, rs) in g[kind].items():
                    w(f"{folder}/{cs}/{s}.html", build_seo_page(lang, c, kind, s, nm, rs, vmap))
                    urls.append(prefix(lang) + f"{folder}/{cs}/{s}.html")
            if g["prod"] or g["app"]:
                (p / "vini").mkdir(parents=True, exist_ok=True)
                w(f"vini/{cs}.html", build_seo_hub(lang, c, g))
                urls.append(prefix(lang) + f"vini/{cs}.html")

    # own domain: the old netlify.app address sends visitors (and Google) to it
    own = "" if not BASE or "netlify.app" in BASE else \
        "".join(f"{s}://{h}/*  {BASE}/:splat  301!\n" for h in ("dovino-milano.netlify.app", "dovino.wine", "www.dovino.wine")
                for s in ("https", "http"))
    (SITE / "_redirects").write_text(own + REDIRECTS)
    if BASE:
        (SITE / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                                          + "".join(f"<url><loc>{BASE}/{u}</loc></url>\n" for u in urls) + "</urlset>\n")
    (SITE / "robots.txt").write_text("User-agent: *\nDisallow: /\n" if noindex else
                                     "User-agent: *\nAllow: /\n" + (f"Sitemap: {BASE}/sitemap.xml\n" if BASE else ""))
    return {"venues": len(venues), "rows": len(rows), "pages": len(urls), "normalize": norm_stats}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="")
    ap.add_argument("--noindex", action="store_true", help="preview: tell search engines not to index")
    a = ap.parse_args()
    print(build(a.base_url, a.noindex))


if __name__ == "__main__":
    main()
