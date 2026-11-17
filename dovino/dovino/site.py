"""Static portal generator: out/index.json + sources.json -> site/

  site/index.html              search + map (client-side, web/app.js)
  site/data/index.json         compact index the search runs on
  site/carta/<venue>.html      every carta in the same format, with source and check date
  site/vino/<slug>.html        "Dove trovare <vino> a Milano" (wines found in 2+ venues)
  site/carte.html, sitemap.xml, robots.txt

Usage: python -m dovino.site [--base-url https://dovino.it]
"""
from __future__ import annotations

import argparse
import collections
import html
import json
import re
import shutil
from pathlib import Path

from .textutil import strip_accents

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
OUT = ROOT / "out"
SITE = ROOT / "site"
CITY = "Milano"
FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
         '<link href="https://fonts.googleapis.com/css2?family=Besley:ital,wght@0,500;0,600;1,500&family=Instrument+Sans:wght@400;500;600&display=swap" rel="stylesheet">')
DISCLAIMER = ("Dovino cerca nelle carte dei vini che enoteche e wine bar pubblicano online e le ricontrolla ogni giorno. "
              "Non verifica la disponibilità: una bottiglia presente in carta può essere terminata.")

NOINDEX = False     # preview deploys: keep search engines out until launch

e = html.escape


def nice(s: str | None) -> str:
    """Title-case names that the source wrote all upper or all lower case."""
    if not s:
        return ""
    if s == s.upper() or s == s.lower():
        return re.sub(r"(^|[\s\-'’(«\"“])([a-zà-ú])", lambda m: m.group(1) + m.group(2).upper(), s.lower())
    return s


def euro(n: float | None) -> str:
    if n is None:
        return ""
    return "€ " + (str(int(n)) if n == int(n) else f"{n:.2f}".replace(".", ","))


def fmt_name(ml: int) -> str:
    return {750: "", 1500: "Magnum 1,5 L", 375: "Mezza 0,375 L"}.get(ml, f"{ml / 1000:g} L".replace(".", ","))


def date_it(iso: str | None) -> str:
    return f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}" if iso else ""


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", strip_accents(s.lower())).strip("-")[:70]


def page(title: str, desc: str, body: str, depth: int = 0, canonical: str = "", head: str = "", scripts: str = "",
         home: bool = False) -> str:
    up = "../" * depth
    canon = f'<link rel="canonical" href="{e(canonical)}">' if canonical else ""
    return f"""<!doctype html>
<html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{'<meta name="robots" content="noindex">' if NOINDEX else ''}<title>{e(title)}</title><meta name="description" content="{e(desc)}">{canon}
<link rel="icon" href="{up}logo.svg" type="image/svg+xml">{FONTS}
<link rel="stylesheet" href="{up}style.css">{head}</head>
<body{' class="is-home"' if home else ''}>
{'' if home else f'<header class="top"><div class="wrap"><a href="{up}index.html" aria-label="Dovino, pagina iniziale"><img src="{up}logo.svg" alt="Dovino" width="110" height="34"></a><nav><a href="{up}index.html">Cerca</a><a href="{up}enoteche.html">Enoteche</a></nav></div></header>'}
<main class="wrap">{body}</main>
<footer><div class="wrap"><p>{e(DISCLAIMER)}</p>
<p{' class="more"' if home else ''}>I dati (vino, produttore, annata, formato, prezzo) provengono dalle carte pubblicate dai locali; di ogni carta indichiamo fonte e data dell'ultimo controllo.
Sei il titolare di un locale e vuoi correggere o rimuovere la tua carta? Scrivici e lo facciamo subito. <a href="{up}carte.html">Tutte le carte</a></p></div></footer>
{scripts}</body></html>"""


ICON_SEARCH = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/></svg>'
ICON_FILTER = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M4 8h9M17 8h3M4 16h3M11 16h9"/><circle cx="15" cy="8" r="2"/><circle cx="9" cy="16" r="2"/></svg>'
ICON_PIN = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M12 21s-6.5-6.2-6.5-11a6.5 6.5 0 0 1 13 0c0 4.8-6.5 11-6.5 11z"/><circle cx="12" cy="10" r="2.2"/></svg>'

SHEETS = """
<dialog id="posSheet" class="sheet"><h2>La tua posizione</h2>
<p class="note" style="margin:0 0 12px">Serve solo a calcolare le distanze e resta sul tuo dispositivo.</p>
<button type="button" id="geo" style="width:100%">Usa la mia posizione</button>
<p class="sheet-or">oppure scegli una zona di Milano</p><div class="zones" id="zones"></div>
<div class="sheet-actions"><button type="button" class="ghost" id="posClear">Rimuovi posizione</button><button type="button" class="ghost" data-close>Chiudi</button></div></dialog>"""


def build_index_page(venues: list[dict], n_rows: int) -> str:
    prices = "".join(f'<option value="{p}">fino a € {p}</option>' for p in (30, 50, 80, 120, 200, 350))
    dists = "".join(f'<option value="{k}">{lab}</option>' for k, lab in ((0.5, "entro 500 m"), (1, "entro 1 km"), (2, "entro 2 km"), (5, "entro 5 km"), (10, "entro 10 km")))
    body = f"""
<div class="home" id="home">
<a class="biglogo" href="index.html" aria-label="Dovino"><img src="logo.svg" alt="Dovino"></a>
<p class="tagline">Il vino che cerchi, intorno a te</p>
<form class="sbar" id="form" role="search"><span class="ic">{ICON_SEARCH}</span>
<input id="q" type="search" inputmode="search" enterkeyhint="search" autocomplete="off" placeholder="Prova con Barolo" aria-label="Cerca un vino per produttore, etichetta o denominazione">
<button type="button" class="icbtn" id="filterBtn" aria-label="Filtri">{ICON_FILTER}</button></form>
<div class="active" id="active"></div>
<p class="posline"><span class="ic">{ICON_PIN}</span><span id="posLabel">Posizione non impostata</span> <button type="button" class="link" id="posBtn">Imposta</button></p>
<p class="nearby"><a href="enoteche.html">Guarda le enoteche vicino a te</a></p>
</div>
<div class="bar" id="bar" hidden><span id="count"></span>
<span class="bar-r"><button type="button" class="ghost small" id="filterBtn2">Filtri</button>
<select id="sort" aria-label="Ordina"><option value="dist">Vicinanza</option><option value="price">Prezzo</option></select></span></div>
<div class="tabs" id="tabs" hidden><button type="button" data-view="list" aria-pressed="true">Elenco</button><button type="button" data-view="map" aria-pressed="false">Mappa</button></div>
<div id="results" aria-live="polite"></div>
<div id="map" hidden></div>
<dialog id="filterSheet" class="sheet"><h2>Filtri</h2>
<label for="annata">Annata</label><select id="annata"><option value="">Qualsiasi</option></select>
<label for="maxPrice">Prezzo massimo</label><select id="maxPrice"><option value="">Qualsiasi</option>{prices}</select>
<label for="maxKm">Distanza</label><select id="maxKm"><option value="">Qualsiasi</option>{dists}</select>
<label for="priced">Prezzo</label><select id="priced"><option value="">Tutti i vini</option><option value="1">Solo con prezzo indicato</option></select>
<div class="sheet-actions"><button type="button" class="ghost" id="reset">Azzera</button><button type="button" data-close>Mostra risultati</button></div></dialog>
{SHEETS}
<noscript><p>Per cercare serve JavaScript. Puoi comunque consultare <a href="carte.html">tutte le carte</a>.</p></noscript>"""
    head = '<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.css">'
    scripts = '<script src="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js"></script><script src="app.js"></script>'
    return page(f"Dovino – Il vino che cerchi, intorno a te ({CITY})",
                f"Cerca una bottiglia e scopri quali enoteche e wine bar di {CITY} ce l'hanno in carta, a che prezzo e a che distanza. "
                f"{len(venues)} locali, {n_rows} vini.", body, head=head, scripts=scripts, home=True)


def build_enoteche_page(venues: list[dict], base: str) -> str:
    items = "".join(
        f'<a class="ven" href="carta/{v["id"]}.html" data-lat="{v["lat"] or ""}" data-lon="{v["lon"] or ""}">'
        f'<span><b>{e(v["name"])}</b><span>{e(v.get("address") or CITY)} · {v["n"]} vini'
        f'{" · senza prezzi" if v["labels_only"] else ""}</span></span><em class="dist"></em></a>' for v in venues)
    body = f"""<h1>Enoteche e wine bar vicino a te</h1>
<p class="posline left"><span class="ic">{ICON_PIN}</span><span id="posLabel">Posizione non impostata</span> <button type="button" class="link" id="posBtn">Imposta</button></p>
<div class="list venues" id="venues">{items}</div>{SHEETS}"""
    return page(f"Enoteche e wine bar di {CITY} con la carta dei vini online | Dovino",
                f"Le enoteche e i wine bar di {CITY} con la carta dei vini consultabile su Dovino, ordinati per distanza.",
                body, canonical=f"{base}/enoteche.html" if base else "", scripts='<script src="app.js"></script>')


CARTA_JS = """<script>
(function(){
 var norm=function(s){return (s||'').toLowerCase().normalize('NFD').replace(/[\\u0300-\\u036f]/g,'').replace(/[^a-z0-9]+/g,' ').trim()};
 var rows=[].slice.call(document.querySelectorAll('table.carta tr')), inp=document.getElementById('f');
 rows.forEach(function(r){r._t=' '+norm(r.textContent)});
 function apply(q,filter){var t=norm(q).split(' ').filter(function(x){return x&&!/^(19|20)\\d\\d$/.test(x)}),first=null;
  rows.forEach(function(r){var ok=t.length>0&&t.every(function(x){return r._t.indexOf(' '+x)>=0});
   r.classList.toggle('hit',ok&&!filter);r.classList.toggle('hide',filter&&t.length>0&&!ok);if(ok&&!first)first=r});
  [].forEach.call(document.querySelectorAll('h2.sec'),function(h){var tb=h.nextElementSibling;h.hidden=tb.hidden=filter&&t.length>0&&!tb.querySelector('tr:not(.hide)')});
  return first}
 var q=new URLSearchParams(location.search).get('q');
 if(q){var f=apply(q,false);if(f)f.scrollIntoView({block:'center'})}
 inp.addEventListener('input',function(){apply(inp.value,true)});
})();
</script>"""


def build_carta(v: dict, rows: list[dict], base: str) -> str:
    sections: dict[str, list[dict]] = collections.OrderedDict()
    for r in rows:
        sections.setdefault(nice(r["section"]) or "Vini", []).append(r)
    toc = "".join(f'<a href="#s{i}">{e(s)}</a>' for i, s in enumerate(sections)) if len(sections) > 1 else ""
    parts = []
    for i, (sec, rs) in enumerate(sections.items()):
        trs = []
        for r in rs:
            sub = " · ".join(x for x in (nice(r["producer"]), nice(r.get("region")), fmt_name(r["format_ml"])) if x)
            pb, pg = r["price_bottle"], r["price_glass"]
            price = euro(pb) if pb is not None else (euro(pg) + "<small>calice</small>" if pg is not None else "")
            if pb is not None and pg is not None:
                price += f"<small>calice {euro(pg)}</small>"
            trs.append(f'<tr><td class="n"><b>{e(nice(r["wine"]))}</b><span>{e(sub)}</span></td>'
                       f'<td class="y">{r["vintage"] or ""}</td><td class="e">{price}</td></tr>')
        parts.append(f'<h2 class="sec" id="s{i}">{e(sec)} <span class="tag">{len(rs)}</span></h2><table class="carta">{"".join(trs)}</table>')
    labels = '<p class="note">Questo locale pubblica le etichette senza prezzi.</p>' if v.get("labels_only") else ""
    src = (f'<p class="source">Presente nella carta online, controllata il {date_it(v["checked"])}. '
           f'<a href="{e(v["url"])}" rel="nofollow noopener">Carta originale</a></p>')
    body = f"""<section class="venue-head"><h1>Carta dei vini {e(v["name"])}</h1>
<p class="addr">{e(v.get("address") or CITY)} · {len(rows)} vini</p>{src}{labels}</section>
<div class="search"><input id="f" type="search" placeholder="Cerca in questa carta" aria-label="Cerca in questa carta"></div>
<div class="toc">{toc}</div>{"".join(parts)}"""
    return page(f'Carta dei vini {v["name"]} – {CITY} | Dovino',
                f'La carta dei vini di {v["name"]} a {CITY}: {len(rows)} etichette con produttore, annata e prezzo. Aggiornata il {date_it(v["checked"])}.',
                body, depth=1, canonical=f'{base}/carta/{v["id"]}.html' if base else "", scripts=CARTA_JS)


def build_vino(name: str, producer: str, listings: list[dict], venues: dict, base: str, fname: str) -> str:
    listings = sorted(listings, key=lambda r: ((r["price_bottle"] or r["price_glass"]) is None, r["price_bottle"] or r["price_glass"] or 0))
    cards = []
    for r in listings:
        v = venues[r["venue_id"]]
        pb, pg = r["price_bottle"], r["price_glass"]
        price = (f'<div class="price">{euro(pb)}<small>bottiglia</small></div>' if pb is not None else
                 f'<div class="price">{euro(pg)}<small>al calice</small></div>' if pg is not None else
                 '<div class="price nd">prezzo non indicato</div>')
        sub = " · ".join(x for x in (str(r["vintage"]) if r["vintage"] else "annata non indicata", fmt_name(r["format_ml"])) if x)
        cards.append(f'<article class="card"><div class="w">{e(v["name"])}</div><div class="p">{e(v.get("address") or "")}</div>'
                     f'<div class="row"><div><div class="venue">{e(nice(r["wine"]))} · {e(sub)}</div>'
                     f'<div class="meta">Presente nella carta online, controllata il {date_it(v["checked"])}</div>'
                     f'<a class="btn ghost small" style="margin-top:8px" href="../carta/{v["id"]}.html?q={e(r["wine"])}">Apri la carta</a></div>{price}</div></article>')
    n_ven = len({r["venue_id"] for r in listings})
    title = f"{nice(name)} {nice(producer)}".strip()
    body = f"""<h1>Dove trovare {e(title)} a {CITY}</h1>
<p class="lead">In carta in {n_ven} locali di {CITY}. Prezzi e annate come pubblicati dai locali.</p>{"".join(cards)}
<p><a class="btn" href="../index.html?q={e(title)}">Cerca vicino a te</a></p>"""
    return page(f"Dove trovare {title} a {CITY} | Dovino",
                f"{title}: in carta in {n_ven} enoteche e wine bar di {CITY}, con annata e prezzo.", body, depth=1,
                canonical=f"{base}/vino/{fname}" if base else "")


def build(base_url: str = "", noindex: bool = False) -> dict:
    global NOINDEX
    NOINDEX = noindex
    base = base_url.rstrip("/")
    index = json.loads((OUT / "index.json").read_text())
    sources = {s["id"]: s for s in json.loads((ROOT / "sources.json").read_text())}
    if SITE.exists():
        shutil.rmtree(SITE)
    for d in ("data", "carta", "vino"):
        (SITE / d).mkdir(parents=True)
    for f in ("style.css", "app.js", "logo.svg"):
        shutil.copy(WEB / f, SITE / f)

    by_venue: dict[str, list[dict]] = collections.defaultdict(list)
    for r in index:
        by_venue[r["venue_id"]].append(r)
    venues = []
    for vid, rows in by_venue.items():
        s = sources[vid]
        venues.append({"id": vid, "name": s["name"], "lat": s.get("lat"), "lon": s.get("lon"), "address": s.get("address"),
                       "checked": max(r["checked_at"] or "" for r in rows), "url": s.get("page_url") or s["list_url"],
                       "labels_only": bool(s.get("labels_only")), "n": len(rows)})
    venues.sort(key=lambda v: (v["labels_only"], -v["n"]))
    vidx = {v["id"]: i for i, v in enumerate(venues)}
    vmap = {v["id"]: v for v in venues}

    # compact rows: [venue, wine, producer, vintage, format, price bottle, price glass, extra search text, wine id]
    rows = [[vidx[r["venue_id"]], r["wine"], r["producer"] or "", r["vintage"], r["format_ml"], r["price_bottle"], r["price_glass"],
             " ".join(x for x in (r.get("grapes"), r.get("region")) if x)[:80], r["wine_id"]] for r in index]
    (SITE / "data" / "index.json").write_text(json.dumps({"venues": venues, "rows": rows}, ensure_ascii=False, separators=(",", ":")))

    (SITE / "index.html").write_text(build_index_page(venues, len(rows)))
    (SITE / "enoteche.html").write_text(build_enoteche_page(venues, base))
    urls = ["index.html", "enoteche.html", "carte.html"]
    for v in venues:
        (SITE / "carta" / f'{v["id"]}.html').write_text(build_carta(v, by_venue[v["id"]], base))
        urls.append(f'carta/{v["id"]}.html')

    by_wine: dict[int, list[dict]] = collections.defaultdict(list)
    for r in index:
        by_wine[r["wine_id"]].append(r)
    vino_links = []
    for wid, ls in by_wine.items():
        if len({r["venue_id"] for r in ls}) < 2:
            continue
        first = ls[0]
        fname = f'{slug((first["producer"] or "") + " " + first["wine"])}-{wid}.html'
        (SITE / "vino" / fname).write_text(build_vino(first["wine"], first["producer"] or "", ls, vmap, base, fname))
        urls.append(f"vino/{fname}")
        vino_links.append((nice(f'{first["wine"]} {first["producer"] or ""}'), fname, len({r["venue_id"] for r in ls})))

    vino_links.sort(key=lambda x: (-x[2], x[0].lower()))
    cartas = "".join(f'<a href="carta/{v["id"]}.html"><b>Carta dei vini {e(v["name"])}</b> <span>· {v["n"]} vini · controllata il {date_it(v["checked"])}</span></a>' for v in venues)
    vini = "".join(f'<a href="vino/{f}"><b>{e(t)}</b> <span>· {n} locali</span></a>' for t, f, n in vino_links[:400])
    (SITE / "carte.html").write_text(page(
        f"Le carte dei vini di {CITY} | Dovino", f"Tutte le carte dei vini di enoteche e wine bar di {CITY} su Dovino.",
        f'<h1>Le carte dei vini di {CITY}</h1><div class="list">{cartas}</div><h2>Vini presenti in più locali</h2><div class="list">{vini}</div>',
        canonical=f"{base}/carte.html" if base else ""))

    if base:
        (SITE / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                                          + "".join(f"<url><loc>{base}/{u}</loc></url>\n" for u in urls) + "</urlset>\n")
    (SITE / "robots.txt").write_text("User-agent: *\nDisallow: /\n" if noindex else
                                     "User-agent: *\nAllow: /\n" + (f"Sitemap: {base}/sitemap.xml\n" if base else ""))
    return {"venues": len(venues), "rows": len(rows), "carta_pages": len(venues), "vino_pages": len(vino_links)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="")
    ap.add_argument("--noindex", action="store_true", help="preview: tell search engines not to index")
    a = ap.parse_args()
    print(build(a.base_url, a.noindex))


if __name__ == "__main__":
    main()
