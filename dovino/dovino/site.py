"""Static portal generator: out/index.json + sources.json -> site/ (Italian at /, English at /en/)

  index.html            search (client-side, web/app.js)
  enoteche.html         venues ordered by distance
  carta/<venue>.html    every carta in the same format, with source and check date
  vino/<slug>.html      "Dove trovare <vino> a Milano" (wines found in 2+ venues)
  carte.html, about.html, for-venues.html, report.html, privacy.html, cookies.html, terms.html, contact.html
  data/index.json       compact index the search runs on (shared by both languages)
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
from pathlib import Path

from .i18n import DRAFT, LANGS, PAGES, T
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
CITY_EN = {"Milano": "Milan", "Roma": "Rome", "Torino": "Turin", "Firenze": "Florence", "Napoli": "Naples", "Venezia": "Venice",
           "Genova": "Genoa", "Mantova": "Mantua", "Padova": "Padua", "Siracusa": "Syracuse",
           "København": "Copenhagen", "Copenaghen": "Copenhagen"}
CITY_IT = {"Copenhagen": "Copenaghen", "København": "Copenaghen"}
# Cities outside Italy (a venue can also say "country": "DK" in sources.json)
CITY_COUNTRY = {"Copenhagen": "DK", "København": "DK", "Copenaghen": "DK", "Frederiksberg": "DK", "Aarhus": "DK"}
COUNTRY_NAME = {"it": {"IT": "Italia", "DK": "Danimarca"}, "en": {"IT": "Italy", "DK": "Denmark"}}
CURRENCY_OF = {"DK": "DKK"}
COUNTRIES: list[str] = []                   # countries on the site, Italy first
EUR_PER = {"EUR": 1, "DKK": 0.134}          # rough rates, only to order mixed-currency prices
HOURS_FILE = ROOT / "hours.json"            # {venue_id: OSM opening_hours}, filled by tools/hours.py


def city_name(c: str, lang: str) -> str:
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
    if lang == "it":
        v = v.replace(".", ",")
    if cur == "EUR":
        return v + "\u00a0€" if lang == "it" else "€" + v
    if cur in ("DKK", "SEK", "NOK"):
        return v + "\u00a0kr"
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


def hours_box(v: dict, lang: str) -> str:
    """The box the (i) opens; app.js turns the OSM syntax into 'Lun–sab 10–24, dom 18–24'."""
    raw = v.get("hours") or ""
    return f'<div class="hrs-box" data-hours="{e(raw)}" hidden>{e(raw) if raw else e(T[lang]["hours_nd"])}</div>'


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


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", strip_accents(s.lower())).strip("-")[:70]


def prefix(lang: str) -> str:
    return "" if lang == "it" else f"{lang}/"


def venue_meta(v: dict, lang: str, with_phone: bool = False) -> str:
    """Type line under a venue name: 'Enoteca', 'Ristorante · verifica se l'asporto è disponibile', phone."""
    t = T[lang]
    bits = [t["types"].get(v.get("type") or "", "")]
    if v.get("type") == "ristorante":
        bits.append(t["takeaway_check"])
    out = " · ".join(b for b in bits if b)
    if with_phone and v.get("phone"):
        tel = re.sub(r"[^\d+]", "", v["phone"])
        out += f'<a class="tel" href="tel:{tel}">{e(v["phone"])}</a>'
    return out


def num(n: int, lang: str) -> str:
    return f"{n:,}".replace(",", "." if lang == "it" else ",")


def radius_options(lang: str, selected=RADIUS_KM) -> str:
    t = T[lang]
    return ("".join(f'<option value="{k}"{" selected" if k == selected else ""}>{t["within_km"].format(n=k)}</option>' for k in RADII)
            + f'<option value="all">{e(everywhere(lang))}</option>')


def sheet_head(title: str, sub: str, lang: str) -> str:
    return (f'<div class="sh-head"><div><h2>{title}</h2><p class="sh-sub">{sub}</p></div>'
            f'<button type="button" class="xbtn" data-close aria-label="{e(T[lang]["close"])}">{ICON_X}</button></div>')


def sheets(lang: str) -> str:
    """Position sheet «Dove sei?»: address with live suggestions, «Usa la mia posizione», radius, «Conferma» (Paolo 22/11, 11 15)."""
    t = T[lang]
    return f"""
<dialog id="posSheet" class="sheet">{sheet_head(t["pos_title"], t["pos_note"], lang)}
<form id="addrForm" class="sh-body" autocomplete="off"><div class="ac"><span class="ic">{ICON_PIN}</span><input id="addr" type="text" autocomplete="off" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="addrList" placeholder="{e(t["address_ph"])}" aria-label="{e(t["address_ph"])}"><ul id="addrList" class="ac-list" role="listbox" hidden></ul></div>
<p class="addr-msg" id="addrMsg" aria-live="polite"></p>
<p class="geo-line"><button type="button" class="link" id="geo">{t["use_mine"]}</button></p>
<label for="posRadius">{t["show_venues"]}</label><select id="posRadius">{radius_options(lang)}</select>
<div class="sh-foot"><span></span><button type="submit" id="posOk">{t["confirm"]}</button></div></form></dialog>"""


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
            f'placeholder="{t["try_with"]} Barolo" aria-label="{e(t["search_label"])}">{filt}</form>')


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
    cfg = json.dumps({"lang": lang, "root": up, "home": up + prefix(lang), "aroundKm": AROUND_KM, "radiusKm": RADIUS_KM,
                      "everywhere": everywhere(lang), "t": t["js"],
                      "cities": {c: {"name": city_name(c, lang), "bounds": CITY_BOUNDS.get(c)} for c in CITIES}}, ensure_ascii=False)
    if home:
        header = ""
    else:
        header = (f'<header class="top"><div class="wrap"><a class="logo" href="{up}{prefix(lang)}index.html" aria-label="Dovino">'
                  f'<img src="{up}logo.svg" alt="Dovino" width="104" height="32"></a>{searchbar(lang, up, False)}</div>'
                  f'<div class="wrap">{posline(lang)}</div></header>')
    foot_links = "".join(f'<a href="{up}{prefix(lang)}{k}.html">{e(lbl)}</a>' for k, lbl in t["footer"])
    small_links = " · ".join(f'<a href="{up}{prefix(lang)}{k}.html">{e(lbl)}</a>' for k, lbl in t["footer_small"])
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
<meta name="viewport" content="width=device-width, initial-scale=1">
{'<meta name="robots" content="noindex">' if NOINDEX else ''}<title>{e(title)}</title><meta name="description" content="{e(desc)}">{links}
<link rel="icon" href="{up}logo.svg" type="image/svg+xml">
<link rel="stylesheet" href="{up}fonts.css"><link rel="stylesheet" href="{up}style.css">{head}
<script>window.DV={cfg}</script></head>
<body class="{'is-home' if home else 'is-page'}">
{header}
<main class="wrap">{body}</main>
{sheets(lang)}
<footer><div class="wrap">
<nav class="flinks">{foot_links}</nav>
<p class="service">{e(t["service_line"].format(name=c.get("name", ""), place=place))}</p>
<div class="legal"><span>{t["vat"]} {e(c.get("vat", ""))}</span>{small_links}
<button type="button" class="link small" id="coBtn">{t["company_data"]}</button>
<span class="langs" aria-label="{t["lang_label"]}">{switch}</span></div>
</div></footer>
<dialog id="coSheet" class="sheet"><h2>{t["company_data"]}</h2><p>{e(t["service_of"].format(name=c.get("name", "")))}</p><dl class="co">{company_rows}</dl>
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
    cities = "".join(f'<option value="{e(c)}">{e(city_name(c, lang))}</option>' for c in CITIES_SORTED(lang))
    body = f"""
<div class="home" id="home">
<a class="biglogo" href="index.html" aria-label="Dovino"><img src="{"../" if lang != "it" else ""}logo.svg" alt="Dovino"></a>
<p class="tagline">{t["tagline"]}</p>
{searchbar(lang, "", True)}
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
<div id="map" hidden></div>
<dialog id="filterSheet" class="sheet">{sheet_head(t["filters"], t["filters_note"], lang)}
<div class="sh-body"><label>{t["venue_types"]}</label><div class="typechips" id="typeChips">{"".join(f'<button type="button" class="tchip" data-type="{k}" aria-pressed="true">{e(lbl)}</button>' for k, lbl in t["type_chips"])}</div>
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
    q = urllib.parse.quote(f'{v["name"]}, {v["address"]}')
    return (f'<a class="maplink" href="https://www.google.com/maps/search/?api=1&amp;query={q}" target="_blank" rel="noopener">'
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
        f'data-city="{e(v["city"])}" data-type="{e(v.get("type") or "")}" data-type-name="{e(types.get(v.get("type") or "", ""))}">'
        f'<div class="vmain"><span class="vn"><a href="carta/{v["id"]}.html"><b>{e(v["name"])}</b></a>{hours_btn(v, lang)}</span>'
        f'{hours_box(v, lang)}<span class="vt">{venue_meta(v, lang)}</span>{tel_link(v)}'
        f'<span class="vaddr">{maps_link(v)} · {t["n_wines"].format(n=num(v["n"], lang))}{" · " + t["no_prices"] if v["labels_only"] else ""}</span></div>'
        f'<em class="dist"></em></div>' for v in venues)
    cities = "".join(f'<option value="{e(c)}">{e(city_name(c, lang))}</option>' for c in CITIES_SORTED(lang))
    body = f"""<h1>{t["venues_h1"]}</h1>
<p class="lead">{t["venues_sub"]}</p>
<p class="cityrow"><label for="vcity">{t["city_label"]}</label><select id="vcity"><option value="">{t["all_cities"]}</option>{cities}</select></p>
{view_tabs(lang, "vtabs", True)}
<div class="venues" id="venues">{items}</div><div id="vmap" class="vmap" hidden></div><p class="note" id="vmapNote" hidden>{t["map_note"]}</p>"""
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
        sections.setdefault(nice(r["section"]) or t["wines_word"].capitalize(), []).append(r)
    parts = []
    for i, (sec, rs) in enumerate(sections.items()):
        wrs = []
        for r in rs:
            sub = ", ".join(x for x in (nice(r["producer"]), str(r["vintage"]) if r["vintage"] else t["nv"], fmt_name(r["format_ml"])) if x)
            wrs.append(f'<div class="wr"><div class="wn"><b>{e(nice(r["wine"]))}</b><span>{e(sub)}</span></div>{price_html(r, t, cur, lang)}</div>')
        parts.append(f'<h2 class="sec" id="s{i}">{e(sec)}</h2><div class="wl">{"".join(wrs)}</div>')
    labels = f'<p class="note">{t["labels_only_note"]}</p>' if v.get("labels_only") else ""
    d = date_fmt(v["checked"], lang)
    meta = ", ".join(x for x in (t["types"].get(v.get("type") or "", ""), maps_link(v)) if x)
    take = f'<p class="vh-meta">{t["takeaway_check"].capitalize()}</p>' if v.get("type") == "ristorante" else ""
    body = f"""<section class="venue-head"><div class="vh-top"><h1>{e(v["name"])}{hours_btn(v, lang)}</h1>
<a class="xbtn" id="back" href="../enoteche.html" aria-label="{e(t["close"])}">{ICON_X}</a></div>
{hours_box(v, lang)}<p class="vh-meta">{meta}</p>{take}
<p class="vh-meta"><span class="checked" data-date="{e((v["checked"] or "")[:10])}" data-n="{len(rows)}">{t["checked_line"].format(date=d, n=num(len(rows), lang))}</span></p>
<p class="source"><a href="{e(v["url"])}" rel="nofollow noopener">{t["original"]}</a>{" · " + tel_link(v) if v.get("phone") else ""}</p>{labels}</section>
<div class="search"><input id="f" type="search" placeholder="{t["search_in_carta"]}" aria-label="{t["search_in_carta"]}"></div>
{"".join(parts)}"""
    return page(lang, f'carta/{v["id"]}.html', t["carta_title"].format(name=v["name"], city=city_name(v["city"], lang)),
                t["carta_desc"].format(name=v["name"], n=len(rows), date=d, city=city_name(v["city"], lang)), body, scripts=CARTA_JS)


def build_vino(lang: str, name: str, producer: str, listings: list[dict], vmap: dict, fname: str, city: str) -> str:
    t = T[lang]
    city = city_name(city, lang)
    def low(r: dict) -> float | None:
        ps = [p for p in (r["price_bottle"], r.get("price_takeaway")) if p is not None]
        return min(ps) * EUR_PER.get(vmap[r["venue_id"]].get("currency", "EUR"), 1) if ps else None
    listings = sorted(listings, key=lambda r: (low(r) is None, low(r) or 0))     # cheapest first
    cards = []
    for r in listings:
        v = vmap[r["venue_id"]]
        price = price_html(r, t, v.get("currency", "EUR"), lang)
        sub = ", ".join(x for x in (str(r["vintage"]) if r["vintage"] else t["nv"], fmt_name(r["format_ml"])) if x)
        q = html.escape(re.sub(r"\s+", "+", r["wine"]))
        cards.append(f'<article class="card"><div class="w">{e(v["name"])}</div><div class="vt">{venue_meta(v, lang)}</div>'
                     f'<div class="p">{e(v.get("address") or "")}</div>'
                     f'<div class="row"><div><div class="venue">{e(nice(r["wine"]))} · {e(sub)}</div>'
                     f'<div class="meta">{t["present_checked"].format(date=date_fmt(v["checked"], lang))}</div>'
                     f'<a class="btn ghost small" style="margin-top:8px" href="../carta/{v["id"]}.html?w={q}">{t["open_carta"]}</a></div>{price}</div></article>')
    n_ven = len({r["venue_id"] for r in listings})
    title = f"{nice(name)} {nice(producer)}".strip()
    body = f"""<h1>{t["vino_h1"].format(wine=e(title), city=city)}</h1>
<p class="lead">{t["vino_lead"].format(n=n_ven, city=city)}</p>{"".join(cards)}
<p><a class="btn" href="../index.html?q={e(title)}">{t["search_near"]}</a></p>"""
    return page(lang, f"vino/{fname}", t["vino_title"].format(wine=title, city=city), t["vino_desc"].format(wine=title, n=n_ven, city=city),
                body, alt=False)


def build_static(lang: str, key: str) -> str:
    title, body = PAGES[lang][key]
    c = COMPANY
    email = f'<a href="mailto:{e(c["email"])}">{e(c["email"])}</a>' if c.get("email") else f'<i>{T[lang]["email_tbd"]}</i>'
    company = f'{e(c.get("name", ""))}, {T[lang]["vat"]} {e(c.get("vat", ""))}'
    body = body.replace("{email}", email).replace("{company}", company).replace("{draft}", DRAFT[lang])
    return page(lang, f"{key}.html", f"{title} | Dovino", title, f"<article class='text'><h1>{e(title)}</h1>{body}</article>")


def build_cartas(lang: str, venues: list[dict], vino_links: list) -> str:
    t = T[lang]
    parts = []
    for c in CITIES:
        cartas = "".join(f'<a href="carta/{v["id"]}.html"><b>{t["carta_h1"].format(name=e(v["name"]))}</b> '
                         f'<span>· {t["n_wines"].format(n=num(v["n"], lang))} · {t["checked_on"].format(date=date_fmt(v["checked"], lang))}</span></a>'
                         for v in venues if v["city"] == c)
        vdir = "vino/" if lang == "it" else "../vino/"
        vini = "".join(f'<a href="{vdir}{f}"><b>{e(x)}</b> <span>· {t["n_venues"].format(n=n)}</span></a>'
                       for x, f, n, vc in [y for y in vino_links if y[3] == c][:300])
        parts.append(f'<h2>{e(city_name(c, lang))}</h2><div class="list">{cartas}</div>'
                     f'<h3>{t["cartas_multi"]}</h3><div class="list">{vini}</div>')
    return page(lang, "carte.html", t["cartas_title"].format(cities=cities_txt(lang)), t["cartas_desc"].format(cities=cities_txt(lang)),
                f'<h1>{t["cartas_h1"]}</h1>{"".join(parts)}')


REDIRECTS = """# Home page language (Netlify): an explicit choice wins, then the IP country.
/  /en/  302!  Cookie=dv_en
/  /index.html  200!  Cookie=dv_it
/  /index.html  200!  Country=it,sm,va
/  /en/  302!
"""


# ---------------------------------------------------------------- build
def build(base_url: str = "", noindex: bool = False) -> dict:
    global NOINDEX, BASE, COMPANY
    NOINDEX, BASE = noindex, base_url.rstrip("/")
    COMPANY = json.loads((ROOT / "company.json").read_text())
    index = json.loads((OUT / "index.json").read_text())
    from .pipeline import keep_row, with_takeaway
    index = [with_takeaway(r) for r in index if keep_row(r)]   # also applied in the pipeline; kept here for older indexes
    hours = json.loads(HOURS_FILE.read_text()) if HOURS_FILE.exists() else {}
    sources = {s["id"]: s for s in json.loads((ROOT / "sources.json").read_text())}
    if SITE.exists():
        shutil.rmtree(SITE)
    (SITE / "data").mkdir(parents=True)
    for lang in LANGS:
        for d in ("carta", "vino"):
            (SITE / prefix(lang) / d).mkdir(parents=True, exist_ok=True)
    for f in ("style.css", "fonts.css", "app.js", "logo.svg"):
        shutil.copy(WEB / f, SITE / f)
    shutil.copytree(WEB / "fonts", SITE / "fonts")

    by_venue: dict[str, list[dict]] = collections.defaultdict(list)
    for r in index:
        by_venue[r["venue_id"]].append(r)
    venues = []
    for vid, rows in by_venue.items():
        s = sources[vid]
        venues.append({"id": vid, "name": s["name"], "lat": s.get("lat"), "lon": s.get("lon"), "address": s.get("address"),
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
    venues.sort(key=lambda v: (CITIES.index(v["city"]), v["labels_only"], -v["n"]))
    vidx = {v["id"]: i for i, v in enumerate(venues)}
    vmap = {v["id"]: v for v in venues}

    # compact rows: [venue, wine, producer, vintage, format, price bottle (in sala), price glass, extra search text, wine id,
    #                price take-away (only when the list gives it)]
    rows = [[vidx[r["venue_id"]], r["wine"], r["producer"] or "", r["vintage"], r["format_ml"], r["price_bottle"], r["price_glass"],
             " ".join(x for x in (r.get("grapes"), r.get("region")) if x)[:80], r["wine_id"]]
            + ([r["price_takeaway"]] if r.get("price_takeaway") is not None else []) for r in index]
    (SITE / "data" / "index.json").write_text(json.dumps({"venues": venues, "rows": rows}, ensure_ascii=False, separators=(",", ":")))

    by_wine: dict[int, list[dict]] = collections.defaultdict(list)
    for r in index:
        by_wine[r["wine_id"]].append(r)
    vino_links = []
    for wid, all_ls in by_wine.items():
        by_city: dict[str, list[dict]] = collections.defaultdict(list)
        for r in all_ls:
            by_city[vmap[r["venue_id"]]["city"]].append(r)
        for c, ls in by_city.items():
            if len({r["venue_id"] for r in ls}) >= 2:          # one page per city: "Dove trovare X a <città>"
                first = ls[0]
                fname = f'{slug((first["producer"] or "") + " " + first["wine"])}-{slug(c)}-{wid}.html'
                vino_links.append((nice(f'{first["wine"]} {first["producer"] or ""}'), fname, len({r["venue_id"] for r in ls}), first, ls, c))
    vino_links.sort(key=lambda x: (-x[2], x[0].lower()))

    urls = []
    for lang in LANGS:
        p = SITE / prefix(lang)
        w = lambda rel, s: (p / rel).write_text(s)   # noqa: E731
        w("index.html", build_home(lang, venues, len(rows)))
        w("enoteche.html", build_venues(lang, venues))
        w("carte.html", build_cartas(lang, venues, [(a, b, c, city) for a, b, c, _, _, city in vino_links]))
        for key in PAGES[lang]:
            w(f"{key}.html", build_static(lang, key))
        for v in venues:
            w(f'carta/{v["id"]}.html', build_carta(lang, v, by_venue[v["id"]]))
        for _, fname, _, first, ls, city in (vino_links if lang == "it" else []):   # wine pages: Italian only (size)
            w(f"vino/{fname}", build_vino(lang, first["wine"], first["producer"] or "", ls, vmap, fname, city))
        urls += [prefix(lang) + x for x in ["", "enoteche.html", "carte.html", *(f"{k}.html" for k in PAGES[lang]),
                                             *(f'carta/{v["id"]}.html' for v in venues), *(f"vino/{f}" for _, f, _, _, _, _ in (vino_links if lang == "it" else []))]]

    (SITE / "_redirects").write_text(REDIRECTS)
    if BASE:
        (SITE / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                                          + "".join(f"<url><loc>{BASE}/{u}</loc></url>\n" for u in urls) + "</urlset>\n")
    (SITE / "robots.txt").write_text("User-agent: *\nDisallow: /\n" if noindex else
                                     "User-agent: *\nAllow: /\n" + (f"Sitemap: {BASE}/sitemap.xml\n" if BASE else ""))
    return {"venues": len(venues), "rows": len(rows), "vino_pages": len(vino_links), "pages": len(urls)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="")
    ap.add_argument("--noindex", action="store_true", help="preview: tell search engines not to index")
    a = ap.parse_args()
    print(build(a.base_url, a.noindex))


if __name__ == "__main__":
    main()
