"""Wine category of a listing: r red, w white, s sparkling, p rosé, d sweet, o orange ('' unknown).

From the list section first ('Rossi', 'Bollicine', 'Vini bianchi francesi', 'Rød'...), else from the wine name
(appellations and words such as 'Rosso', 'Brut', 'Passito'). Used by the phrase search («bollicine a Roma sotto 50 €»).
"""
from __future__ import annotations

import re
import unicodedata


def _n(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


SEC = [  # order matters: «rossi e rosati» → red, «champagne rosé» → sparkling, «bianchi dolci» → sweet
    ("s", r"bollicin|spumant|sparkl|bubbl|champagne|cremant|cava\b|franciacorta|trento ?doc|metodo classico|prosecco|"
          r"blanc de (?:blancs|noirs)|\bbrut\b|espumos|corpinnat|classic penedes|mousserende|bobler|frizzant|petnat|pet nat|col fondo|ancestral"),
    ("d", r"\bdolc|passit|dessert|sweet|vini da meditazione|meditazion|sauternes|muffat|vendemmia tardiva|fortified|"
          r"liquoros|generos|jerez|sherry|\bdulces?\b|\bfino\b|manzanilla|amontillado|oloroso|palo cortado|marsala|porto\b|\bport\b|sherry|madeira|tokaj|\bsød"),
    ("o", r"\borange|macerat|maceration|brisat|vinos? naranja|vins? taronja|ramato|skin contact|\bmacerazione"),
    ("p", r"rosat|\brose\b|\brosé|\brosati|rosado|rosats?\b|\brosa\b"),
    ("r", r"\bross[oi]\b|\bred\b|\breds\b|rouge|\brod\b|\brød|tinto|\bnegres?\b|vins? negres|\brotwein|\brot\b"),
    ("w", r"\bbianch|\bbianco|\bwhite|\bblanc\b|\bblancs\b|\bhvid|\bweiss|\bblancos?\b|\bblancs?\b"),
]
SEC = [(k, re.compile(p)) for k, p in SEC]

NAME = [
    ("s", r"champagne|franciacorta|trento ?doc|trentodoc|prosecco|cremant|\bcava\b|alta langa|oltrepo pavese metodo|"
          r"metodo classico|\bbrut\b|extra brut|pas dose|dosaggio zero|dosage zero|blanc de blancs|blanc de noirs|"
          r"spumante|\bpet ?nat|col fondo|lambrusco|frizzant|asti spumante|cartizze|valdobbiadene|conegliano"),
    ("d", r"passito|vin santo|vinsanto|recioto|sauternes|moscato d.asti|brachetto|\btokaj|\bporto\b|marsala|"
          r"vendemmia tardiva|late harvest|picolit|ramandolo|sagrantino passito|aleatico|malvasia delle lipari|"
          r"barsac|beerenauslese|eiswein|icewine|ice wine|madeira|sherry|\bpx\b|pedro ximenez|banyuls|maury"),
    ("p", r"\brosato\b|\brose\b|\brosé\b|cerasuolo d.abruzzo|chiaretto|\brosado|\brosa\b|\bkretikos rose"),
    ("o", r"\borange\b|macerat|ramato"),
    ("r", r"\bbarolo|barbaresco|brunello|rosso di montalcino|nobile di montepulciano|chianti|amarone|valpolicella|"
          r"ripasso|\btaurasi|aglianico|primitivo|negroamaro|nero d.avola|cannonau|sagrantino|montepulciano d.abruzzo|"
          r"\bnebbiolo|barbera|dolcetto|grignolino|freisa|ruche|pelaverga|valtellina|sforzato|sfursat|inferno|grumello|"
          r"sassella|gattinara|ghemme|lessona|bramaterra|\bboca\b|carema|roero(?! arneis)|langhe nebbiolo|teroldego|"
          r"lagrein|schiava|refosco|schioppettino|pignolo|tignanello|sassicaia|ornellaia|bolgheri(?! bianco| vermentino)|"
          r"morellino|carmignano|montecucco|sangiovese|merlot|cabernet|syrah|shiraz|pinot noir|pinot nero|"
          r"\bgamay|beaujolais|bourgogne rouge|pommard|volnay|gevrey|chambolle|vosne|nuits|morey.saint.denis|chambertin|clos de vougeot|"
          r"corton(?!-charlemagne| charlemagne)|bordeaux|pauillac|margaux|saint.julien|saint.estephe|pomerol|"
          r"saint.emilion|haut.medan|cote rotie|hermitage(?! blanc)|cornas|crozes|chateauneuf(?!.*blanc)|gigondas|"
          r"rioja|ribera del duero|priorat|malbec|zinfandel|tempranillo|grenache|garnacha|mencia|etna rosso|"
          r"frappato|cerasuolo di vittoria|\brosso\b|\brouge\b|\btinto\b|\bred\b|lacrima|gaglioppo|ciro rosso|"
          r"susumaniello|bonarda|buttafuoco|sangue di giuda|ruche|tazzelenghe|marzemino|corvina|nerello|perricone|"
          r"\bcesanese|montefalco rosso|torgiano rosso|rosso conero|lacrima di morro|aglianico del vulture"),
    ("w", r"\bbianco\b|\bblanc\b|\bwhite\b|chardonnay|sauvignon|riesling|gewurztraminer|traminer|pinot grigio|"
          r"pinot gris|pinot bianco|pinot blanc|muller|kerner|sylvaner|gruner|vermentino|verdicchio|fiano|greco di tufo|"
          r"falanghina|\bcoda di volpe|\bsoave|lugana|trebbiano|pecorino|passerina|\bgavi\b|cortese|arneis|timorasso|"
          r"erbaluce|favorita|nascetta|friulano|ribolla|malvasia(?! delle lipari)|vitovska|garganega|catarratto|grillo|"
          r"inzolia|insolia|carricante|etna bianco|zibibbo secco|chablis|meursault|puligny|chassagne|montrachet|"
          r"corton.charlemagne|pouilly|sancerre|vouvray|savennieres|muscadet|condrieu|viognier|albarino|godello|"
          r"verdejo|assyrtiko|vernaccia|grechetto|orvieto|frascati|est! ?est|nuragus|vermentino di gallura|"
          r"moscato secco|alvarinho|txakoli|semillon|chenin|marsanne|roussanne|picpoul|aligote|silvaner"),
]
NAME = [(k, re.compile(p)) for k, p in NAME]


def wine_cat(section: str | None, wine: str | None, extra: str | None = "") -> str:
    s = _n(section or "")
    for k, rx in SEC:
        if rx.search(s):
            # «Rossi e rosati», «Bianchi e rosati»: the other colour, unless the wine itself is a rosé
            if k == "p":
                other = next((k2 for k2, rx2 in SEC if k2 in "rw" and rx2.search(s)), "")
                if other:
                    return "p" if name_cat(wine) == "p" else other
            # a red/white section that names sparkling or sweet wines inside the name keeps the name's verdict
            if k in "rw":
                nm = _n(wine or "")
                for k2, rx2 in NAME[:2]:
                    if rx2.search(nm):
                        return k2
            return k
    t = _n(" ".join(x for x in (wine, extra) if x))
    for k, rx in NAME:
        if rx.search(t):
            return k
    return ""


def name_cat(wine: str | None, extra: str | None = "") -> str:
    t = _n(" ".join(x for x in (wine, extra) if x))
    for k, rx in NAME:
        if rx.search(t):
            return k
    return ""


# a section label contradicted by the wine's own name (orange wines are white grapes, so white names fit «orange»)
CONFLICT = {"o": "rs", "w": "r", "r": "w"}     # rosé and sparkling sections hold every grape: not checked


def venue_cats(rows: list[dict]) -> list[tuple[str, bool]]:
    """wine_cat for every row of one list, with a check on the import (Paolo 30/12, Quo Vadis: Barbaresco and Chablis
    under «Orange»): when a quarter of a section's wines (a tenth for «orange») are named as another colour (5 or more), that
    section title was carried over wrongly, and its wines take the category from their names instead."""
    extra = [" ".join(x for x in (r.get("grapes"), r.get("region")) if x) for r in rows]
    cats = [wine_cat(r.get("section"), r["wine"], e) for r, e in zip(rows, extra)]
    names = [name_cat(r["wine"]) for r in rows]   # the name alone: grape lists say «pinot noir» for champagne too
    size, bad = {}, {}
    rose = dict(SEC)["p"]
    for c, nm, r in zip(cats, names, rows):
        if rose.search(_n(r.get("section") or "")):  # «Rosé - Orange», «Bianchi e rosati»: red grapes belong there
            continue
        size[c] = size.get(c, 0) + 1
        if nm and nm in CONFLICT.get(c, ""):
            bad[c] = bad.get(c, 0) + 1
    wrong = {c for c, n in bad.items() if n >= 5 and n >= (0.1 if c == "o" else 0.25) * size[c]}   # orange: never red
    return [(nm or name_cat(r["wine"], e), True) if c in wrong and not rose.search(_n(r.get("section") or "")) else (c, False)
            for c, nm, r, e in zip(cats, names, rows, extra)]
