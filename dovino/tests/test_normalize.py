"""Point 11 (Paolo, second round): uniform wine and producer names, conservative."""
from dovino.normalize import apostrophes, clean_name, normalize_rows, smart_title


def row(venue, wine, producer, vintage=None):
    return {"venue_id": venue, "section": "Rossi", "wine": wine, "producer": producer, "vintage": vintage,
            "format_ml": 750, "price_bottle": 30.0, "price_glass": None, "raw": "", "flags": []}


def norm(rows):
    out, stats = normalize_rows(rows)
    return out, stats


def test_capitals_and_punctuation():
    assert smart_title("BRUNELLO DI MONTALCINO DOCG") == "Brunello di Montalcino DOCG"
    assert smart_title("NEBBIOLO D'ALBA") == "Nebbiolo d’Alba"
    assert smart_title("L'ALCHIMIA") == "L’Alchimia"
    assert smart_title("PALAMA'") == "Palamà"
    assert smart_title("RECIOTO 375 ML") == "Recioto 375 ml"
    assert apostrophes("Cos'è Dovino") == "Cos’è Dovino"
    assert apostrophes("Barolo 'Perno'") == "Barolo 'Perno'"            # quotes are not apostrophes
    assert apostrophes("Ca' del Bosco", names=True) == "Ca’ del Bosco"


def test_paolo_example_producer_in_the_name():
    rows = [row("a", "Barolo", "Cantina Fontana", 2018), row("b", "Langhe Nebbiolo", "Cantina Fontana"),
            row("c", "CANTINA FONTANA - barolo", None, 2019)]
    out, stats = norm(rows)
    assert (out[2]["wine"], out[2]["producer"]) == ("Barolo", "Cantina Fontana")
    assert out[2]["wine_orig"] == "CANTINA FONTANA - barolo" and out[2]["producer_orig"] is None
    assert stats["producer_from_name"] == 1
    assert "wine_orig" not in out[0]                                      # unchanged rows stay as they are


def test_ambiguous_or_unknown_producer_is_kept_as_printed():
    rows = [row("a", "Barolo", "Cascina Fontana"), row("b", "Barolo", "Cascina Fontana"),
            row("a", "Barolo", "Fontanafredda"), row("b", "Langhe", "Fontanafredda"),
            row("c", "Cascina Fontana Barolo Fontanafredda", None),         # two producers fit: keep
            row("c", "Barolo Rinaldi", None)]                              # Rinaldi is not in the lists: keep
    out, _ = norm(rows)
    assert out[4]["wine"] == "Cascina Fontana Barolo Fontanafredda" and not out[4]["producer"]
    assert out[5]["wine"] == "Barolo Rinaldi" and not out[5]["producer"]


def test_generic_words_are_never_producers():
    rows = [row("a", "Barolo", "Barolo"), row("b", "Barolo", "Barolo")] + \
           [row("x", f"Barolo {i}", f"Producer {i}") for i in range(6)] + [row("c", "Chinato Barolo", None)]
    out, _ = norm(rows)
    assert out[-1]["wine"] == "Chinato Barolo" and not out[-1]["producer"]


def test_producer_spelling_from_the_lists():
    rows = [row("a", "Barolo", "Bartolo Mascarello")] * 3 + [row("b", "Barolo", "MASCARELLO BARTOLO"),
                                                            row("c", "Barolo", "Bartolo Mascarelo"),
                                                            row("d", "Rosso", "Travaglini")] + \
           [row("e", "Rosso", "Travaglino")] * 4
    out, _ = norm(rows)
    assert out[3]["producer"] == "Bartolo Mascarello" and out[3]["producer_orig"] == "MASCARELLO BARTOLO"
    assert out[4]["producer"] == "Bartolo Mascarello"
    assert out[5]["producer"] == "Travaglini"                              # a different letter: another producer


def test_idempotent():
    rows = [row("a", "CANTINA FONTANA - barolo", None)] + [row("b", "Barolo", "Cantina Fontana")] * 2 + [row("c", "x", "Cantina Fontana")]
    once, _ = norm(rows)
    twice, stats = norm(once)
    assert [r["wine"] for r in once] == [r["wine"] for r in twice] and stats.get("rows_changed", 0) == 0


def test_clean_name_for_display():
    assert clean_name("Barolo Monvigliero - 2021", "G.B. Burlotto", 2021) == "Barolo Monvigliero"
    assert clean_name("Bolgheri Superiore Ornellaia", "Ornellaia", None) == "Bolgheri Superiore"
    assert clean_name("Le Volte dell’Ornellaia", "Ornellaia", None) == "Le Volte dell’Ornellaia"
    assert clean_name("Plozza", "Plozza", None) == "Plozza"
    assert clean_name("Barolo 2019", "X", 2018) == "Barolo 2019"           # another year stays
