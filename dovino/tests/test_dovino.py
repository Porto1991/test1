"""Unit tests on small hand-written fixtures (no network, no copied wine lists)."""
from dovino.diffguard import diff_rows, suspicious
from dovino.importers import _split_last_comma, squarespace_menu, veritas, VINODROMO_LINE
from dovino.match import build_catalog
from dovino.search import search
from dovino.textutil import find_format, find_vintage, parse_price


def row(venue, wine, producer, vintage=None, price=30.0, fmt=750, section="Rossi"):
    return {"venue_id": venue, "section": section, "wine": wine, "producer": producer,
            "vintage": vintage, "format_ml": fmt, "price_bottle": price, "price_glass": None,
            "region": None, "grapes": None, "raw": "", "flags": [], "checked_at": "2026-11-13"}


def test_vintage_and_format():
    assert find_vintage("Barolo 2019") == 2019
    assert find_vintage("B. Mascarello Barolo DOCG '19") == 2019
    assert find_vintage("Franciacorta Brut") is None
    assert find_format("Chenin goutte d'O magnum") == 1500
    assert find_format("Barolo Chinato 50cl") == 500


def test_split_producer():
    assert _split_last_comma('Alta Langa "Le rapide, bis", Roberto Garbarino') == ('Alta Langa "Le rapide, bis"', "Roberto Garbarino")
    assert _split_last_comma("Merlot") == ("Merlot", None)


def test_paolo_example_matches():
    rows = [row("a", "Barolo", "Mascarello", 2019), row("b", "Barolo DOCG '19", "B. Mascarello", 2019)]
    cat, _ = build_catalog(rows)
    assert len(cat) == 1 and cat[0].venues == {"a", "b"}


def test_different_wines_same_producer_stay_apart():
    rows = [row("a", "Franciacorta Brut", "Monzio Compagnoni"),
            row("b", "Franciacorta Rosé", "Monzio Compagnoni")]
    cat, _ = build_catalog(rows)
    assert len(cat) == 2


def test_vintages_are_listings_of_one_wine():
    rows = [row("a", "riesling steinweg", "vincent fleith", 2015),
            row("a", "riesling steinweg", "vincent fleith", 2016)]
    cat, _ = build_catalog(rows)
    assert len(cat) == 1 and len(cat[0].listings) == 2


def test_diff_ignores_order_and_detects_price():
    old = [row("a", "X", "P", price=30), row("a", "Y", "P")]
    new = [row("a", "Y", "P"), row("a", "X", "P", price=35), row("a", "Z", "P")]
    d = diff_rows(old, new)
    assert len(d.added) == 1 and len(d.price_changed) == 1 and not d.removed


def test_guard_blocks_empty_and_halved():
    old = [row("a", f"w{i}", "p") for i in range(300)]
    assert "zero" in suspicious(old, [], diff_rows(old, []))
    half = old[:100]
    assert suspicious(old, half, diff_rows(old, half))
    assert suspicious(old, old, diff_rows(old, old)) is None


def test_squarespace_importer():
    html = b'''<div class="menu" aria-label="Rossi"><div class="menu-section">
      <div class="menu-section-title">Piemonte</div>
      <div class="menu-item"><div class="menu-item-title">Barolo "Cannubi" 2019, Rinaldi</div>
      <div class="menu-item-description">Barolo (CN) - Nebbiolo 100%</div>
      <div class="menu-item-price-bottom"><span>\xe2\x82\xac</span>90</div></div></div></div>'''
    (r,) = squarespace_menu("x", html)
    assert (r.wine, r.producer, r.vintage, r.price_bottle, r.region) == ('Barolo "Cannubi" 2019', "Rinaldi", 2019, 90.0, "Piemonte")


def test_veritas_importer_skips_glasses():
    item = ('<div class="flex-raw flex justify-between"><div><h2>{n}</h2><h2>{p} (Alba)</h2>'
            '<h4>Nebbiolo 100%</h4></div><div><p>{pr}</p></div></div>')
    html = ('<div id="calice"><h2>Vini al Calice</h2>' + item.format(n="A", p="B", pr="8") + '</div>'
            '<div id="rossi"><h2>Rossi</h2><h3>Piemonte</h3>' + item.format(n="Barolo DOCG", p="Fontanafredda", pr="70") + '</div>')
    rows = veritas("v", html.encode())
    assert [(r.wine, r.producer, r.price_bottle, r.region) for r in rows] == [("Barolo DOCG", "Fontanafredda", 70.0, "Piemonte")]


def test_vinodromo_line():
    m = VINODROMO_LINE.match("   piemonte      nebbiolo      barolo      rinaldi     2019   €   90,00")
    assert m and m.group("year") == "2019" and m.group("price") == "90,00"
    m = VINODROMO_LINE.match("   veneto      bardolino      tramonto      mondator     21/22 €  20,00")
    assert m and m.group("year") == "21/22"


def test_search_groups_other_vintages():
    idx = [row("a", "Barolo", "Rinaldi", 2019, 90), row("b", "Barolo", "Rinaldi", 2018, 80),
           row("c", "Barbera d'Alba", "Rinaldi", 2019, 20)]
    exact, other = search(idx, "Barolo 2019")
    assert [r["venue_id"] for r, _ in exact] == ["a"]
    assert [r["venue_id"] for r, _ in other] == ["b"]


def test_prices():
    assert parse_price("€ 24.00") == 24.0
    assert parse_price("20,00") == 20.0
    assert parse_price("1.490,00") == 1490.0
    assert parse_price("1.245 €") == 1245.0
    assert parse_price("7.5") == 7.5
    assert parse_price("53") == 53.0
    assert parse_price("1,080.00 €") == 1080.0
    assert parse_price("2,250") == 2250.0
    assert parse_price("1 120,00 €") == 1120.0
    assert parse_price("€2,100,00") == 2100.0


def test_takeaway_price_split_and_glass_names():
    from dovino.pipeline import GLASS_NAME, with_takeaway
    r = with_takeaway({"price_bottle": 30.0, "flags": ["takeaway_price"], "raw": "X | 2022 | asporto 30 | sala 46"})
    assert (r["price_bottle"], r["price_takeaway"]) == (46.0, 30.0)
    assert with_takeaway(r) == r                                   # idempotent (site.py applies it again)
    r = with_takeaway({"price_bottle": 40.0, "flags": ["takeaway:31,5".replace(",", ".")], "raw": ""})
    assert r["price_takeaway"] == 31.5
    assert with_takeaway({"price_bottle": 0, "flags": [], "raw": ""})["price_bottle"] is None
    assert GLASS_NAME.search("Mastro Rosso IGT (Calice)") and not GLASS_NAME.search("Valpolicella Classico Il Calice")


def test_wine_cat():
    from dovino.winecat import wine_cat
    assert wine_cat("Rossi", "Barolo 2019") == "r"
    assert wine_cat("Bollicine", "Franciacorta Brut") == "s"
    assert wine_cat("Vini", "Champagne Brut Réserve") == "s"
    assert wine_cat("?", "Rosso di Montalcino") == "r"
    assert wine_cat("Bianchi", "Moscato d'Asti") == "d"
    assert wine_cat("Rosati", "Cerasuolo d'Abruzzo") == "p"
    assert wine_cat("Vini", "Zero Infinito") == ""
