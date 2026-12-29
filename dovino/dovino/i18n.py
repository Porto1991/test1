"""Interface strings and static pages, Italian and English."""
from __future__ import annotations

LANGS = ("it", "en")

T = {
    "it": {
        "html_lang": "it",
        "tagline": "Il vino che cerchi, intorno a te",
        "search_label": "Cerca un vino per produttore, etichetta o denominazione",
        "try_with": "Prova con",
        "filters": "Filtri",
        "pos_not_set": "Posizione non impostata",
        "set": "Imposta",
        "nearby_link": "Guarda tutti i locali su Dovino",
        "venues_sub": "I locali con la carta dei vini online, dal più vicino.",
        "venue_types": "Tipo di locale",
        "type_chips": [("ristorante", "Ristoranti"), ("enoteca", "Enoteche"), ("wine bar", "Wine bar")],
        "filters_note": "Restano attivi anche per le ricerche successive.",
        "map_note": "Posizioni indicative.",
        "count_bar": "Ordina",
        "sort_dist": "Distanza",
        "sort_price": "Prezzo più basso",
        "list": "Elenco",
        "map": "Mappa",
        "vintage": "Annata",
        "any": "Qualsiasi",
        "max_price": "Prezzo massimo a bottiglia",
        "any_price": "Qualsiasi prezzo",
        "any_vintage": "Qualsiasi annata",
        "done": "Fatto",
        "confirm": "Conferma",
        "show_venues": "Mostra i locali",
        "your_position": "La tua posizione",
        "up_to": "fino a {p} €",
        "distance": "Distanza",
        "within_m": "entro {n} m",
        "within_km": "Entro {n} km",
        "price": "Prezzo",
        "all_wines": "Tutti i vini",
        "only_priced": "Solo con prezzo indicato",
        "reset": "Azzera filtri",
        "show_results": "Mostra risultati",
        "pos_title": "Dove sei?",
        "pos_note": "Scrivi un indirizzo o usa la tua posizione.",
        "pos_intro": "Dovino ti mostra i vini più vicini a te. Per iniziare ci serve la tua posizione.",
        "pos_small": "La posizione serve solo a ordinare i vini per distanza.",
        "or": "oppure",
        "address_label": "Indirizzo",
        "you": "Tu",
        "hours_maps": "Orari su Google Maps",
        "cookie_link": "Cookie",
        "terms": "Termini d'uso",
        "use_mine": "Usa la mia posizione",
        "or_address": "oppure scrivi un indirizzo",
        "address_ph": "Scrivi un indirizzo",
        "address_go": "Cerca",
        "pos_clear": "Rimuovi posizione",
        "close": "Chiudi",
        "noscript": "Per cercare serve JavaScript. Puoi comunque consultare tutte le carte.",
        "home_title": "Dovino – Il vino che cerchi, intorno a te",
        "home_desc": "Cerca una bottiglia e scopri quali locali ce l'hanno in carta, a che prezzo e a che distanza.",
        "venues_h1": "Locali vicino a te",
        "venues_title": "Locali con la carta dei vini online | Dovino",
        "venues_desc": "I locali con la carta dei vini consultabile su Dovino, ordinati per distanza.",
        "n_wines": "{n} vini",
        "no_prices": "senza prezzi",
        "carta_h1": "Carta dei vini {name}",
        "carta_title": "Carta dei vini {name} – {city} | Dovino",
        "carta_desc": "La carta dei vini di {name} a {city}: {n} etichette con produttore, annata e prezzo. Aggiornata il {date}.",
        "present_checked": "Presente nella carta online, controllata il {date}.",
        "original": "Carta originale",
        "labels_only_note": "Questo locale pubblica le etichette senza prezzi.",
        "search_in_carta": "Cerca in questa carta",
        "wines_word": "vini",
        "glass": "calice",
        "bottle": "bottiglia",
        "by_glass": "al calice",
        "price_nd": "prezzo non indicato",
        "vintage_nd": "annata non indicata",
        "open_carta": "Apri la carta",
        "cartas_h1": "Le carte dei vini",
        "cartas_title": "Le carte dei vini dei locali | Dovino",
        "cartas_desc": "Tutte le carte dei vini dei locali su Dovino.",
        "checked_on": "controllata il {date}",
        "checked_line": "Carta controllata il {date}, {n} vini",
        "asporto": "asporto",
        "nv": "NV",
        "types": {"enoteca": "Enoteca", "wine bar": "Wine bar", "ristorante": "Ristorante"},
        "call": "Chiama",
        "footer": [("about", "Cos'è Dovino"), ("for-venues", "Hai un locale?"), ("report", "Segnala un errore"),
                   ("privacy", "Privacy"), ("contact", "Contatti")],
        "footer_small": [("cookies", "Cookie"), ("terms", "Termini d'uso")],
        "company_data": "Dati societari",
        "vat": "P.IVA",
        "cf_vat": "C.F. e P.IVA",
        "register": "Registro Imprese",
        "service_of": "Dovino è un servizio di {name}",
        "office": "Sede legale",
        "rea": "REA",
        "capital": "Capitale sociale",
        "pec": "PEC",
        "tbd": "in aggiornamento",
        "email_tbd": "l'indirizzo email sarà pubblicato a breve",
        "lang_label": "Lingua",
        "and": "e",
        "country_label": "Stato",
        "all_countries": "Tutti gli stati",
        "city_label": "Città",
        "all_cities": "Tutte le città",
        "radius": "Distanza massima",
        "radius_note": "Vale solo con la posizione impostata.",
        "all_italy": "Tutta Italia",
        "everywhere": "Ovunque",
        "in_sala": "in sala",
        "takeaway_price": "da asporto",
        "hours_label": "Orari di apertura",
        "hours_nd": "Orari non disponibili – verifica con il locale",
        "service_line": "Dovino è un servizio di {name}, {place}",
        "tm_line": "Dovino™, marchio depositato",
        "js": {
            "posNotSet": "Posizione non impostata", "near": "Vicino a {x}", "nearMe": "Vicino a te", "change": "Cambia", "set": "Imposta",
            "tryWith": "Prova con", "cats": {"r": "Rossi", "w": "Bianchi", "s": "Bollicine", "p": "Rosati", "d": "Dolci", "o": "Orange"}, "understood": "Ho capito", "exPhrase": ["“bollicine sotto 50 €”", "“rosso a Roma sotto 40 €”"], "results": "{n} {q} in {v} locali", "result1": "{n} {q} in 1 locale", "noResults": "Nessun risultato",
            "noResultsLong": "Nessun locale ha questo vino nella carta online. Prova con meno parole, senza annata o togliendo un filtro.",
            "needPos": "Per filtrare per distanza imposta prima la posizione.", "vintage": "Annata", "other": "Altre annate o annata non indicata",
            "more": "Mostra altri risultati", "vintageNd": "annata non indicata", "bottle": "bottiglia", "glass": "calice", "byGlass": "al calice",
            "priceNd": "prezzo non indicato", "checked": "Presente nella carta online, controllata il {d}", "openCarta": "Apri la carta",
            "filters": "Filtri", "filtersN": "Filtri ({n})", "upTo": "fino a {p} €", "withinM": "entro {n} m", "withinKm": "entro {n} km",
            "onlyPriced": "Solo con prezzo", "removeFilter": "Togli filtro", "geoNo": "Il tuo browser non permette di rilevare la posizione.",
            "geoFail": "Non è stato possibile rilevare la posizione. Prova a scrivere un indirizzo.", "detecting": "Rilevo la posizione…",
            "useMine": "Usa la mia posizione", "addrNotFound": "Indirizzo non trovato. Prova ad aggiungere il numero civico o la città.",
            "searching": "Cerco…", "around": "{v} locali e {n} vini intorno a te", "around1": "{v} locali e 1 vino intorno a te",
            "inCity": "{n} locali a {c}", "inAll": "{n} locali", "inAll1": "1 locale", "inCity1": "1 locale a {c}", "allTypes": "Tutti i locali", "you": "Tu", "nWines": "{n} vini",
            "nResults": "{n} risultati", "from": "da {p}", "loading": "Carico i vini della zona…", "loadErr": "Non riesco a caricare i dati. Riprova tra poco.",
            "types": {"enoteca": "Enoteca", "wine bar": "Wine bar", "ristorante": "Ristorante"},
            "prodOnly": "Altri vini di produttori che corrispondono alla ricerca", "inSala": "in sala", "takeawayPrice": "da asporto", "allCities": "Tutte le città", "allItaly": "Tutta Italia",
            "aroundAll": "{v} locali e {n} vini su Dovino", "inCityChip": "{c}",
            "noneInRadius": "Nessun locale entro {r} ha questo vino nella carta online.",
            "nearestAt": "Il più vicino è a {d} ({c}).", "widenTo": "Allarga a {r}", "noneInCity": "Nessun risultato a {c}.",
            "elsewhere": "Ci sono {n} risultati in altre città.", "allCitiesBtn": "Cerca in tutte le città",
            "hoursLabel": "Orari di apertura", "hoursNd": "Orari non disponibili – verifica con il locale",
            "days": ["lun", "mar", "mer", "gio", "ven", "sab", "dom"], "closed": "chiuso", "holidays": "festivi", "always": "Sempre aperto",
            "everyDay": "Tutti i giorni", "kmShort": "{n} km", "radiusChip": "entro {n} km",
            "inCarta": "{n} {q} in carta", "inCartaFrom": "{n} {q} in carta, da {p}", "inCartaAt": "{n} {q} in carta, {p}",
            "withinFrom": "Entro {r} da {x}", "fromX": "Distanze da {x}", "withinMe": "Entro {r} dalla tua posizione", "fromMe": "Distanze dalla tua posizione", "widen": "Allarga", "changeArea": "Cambia",
            "noPosLine": "Imposta la posizione per vedere i locali più vicini", "moreVenues": "Mostra altri locali",
            "yourPos": "la tua posizione", "asporto": "asporto", "nv": "NV", "inCityLine": "A {c}",
            "noVintage": "Nessun vino dell'annata {y}: ecco le altre annate.", "allInCarta": "Vedi tutti i {n} vini nella carta",
            "today": "oggi", "yesterday": "ieri", "checkedLine": "Carta controllata {d}, {n} vini", "onDate": "il {d}", "closeLbl": "Chiudi",
            "back": "Risultati per «{q}»", "perBottle": "a bottiglia", "priceNdCarta": "Prezzo non indicato nella carta",
            "printed": "Nella carta è scritto", "wNote": "Presente nella carta online, controllata {d}. Prima di andare chiedi conferma al locale.",
            "directions": "Indicazioni", "alsoIn": "Lo trovi anche in", "vintageY": "annata {y}", "noOthers": "Nessun altro locale vicino ha questo vino in carta.",
            "popAll": "Tutti i {n} {q} nella carta", "moreWines": "Mostra altri vini", "typeHint": "Lascia attivo almeno un tipo di locale.",
            "hoursTitle": "Orari", "dayNames": ["Lunedì", "Martedì", "Mercoledì", "Giovedì", "Venerdì", "Sabato", "Domenica"], "closedCap": "Chiuso",
            "posChanged": "Posizione impostata",
        },
    },
    "en": {
        "html_lang": "en",
        "tagline": "The wine you're looking for, near you",
        "search_label": "Search a wine by producer, label or appellation",
        "try_with": "Try",
        "filters": "Filters",
        "pos_not_set": "Location not set",
        "set": "Set",
        "nearby_link": "See all venues on Dovino",
        "venues_sub": "Venues with their wine list online, nearest first.",
        "venue_types": "Type of venue",
        "type_chips": [("ristorante", "Restaurants"), ("enoteca", "Wine shops"), ("wine bar", "Wine bars")],
        "filters_note": "They stay on for your next searches too.",
        "map_note": "Approximate positions.",
        "count_bar": "Sort",
        "sort_dist": "Distance",
        "sort_price": "Lowest price",
        "list": "List",
        "map": "Map",
        "vintage": "Vintage",
        "any": "Any",
        "max_price": "Maximum price per bottle",
        "any_price": "Any price",
        "any_vintage": "Any vintage",
        "done": "Done",
        "confirm": "Confirm",
        "show_venues": "Show venues",
        "your_position": "Your location",
        "up_to": "up to €{p}",
        "distance": "Distance",
        "within_m": "within {n} m",
        "within_km": "Within {n} km",
        "price": "Price",
        "all_wines": "All wines",
        "only_priced": "Only with a listed price",
        "reset": "Clear filters",
        "show_results": "Show results",
        "pos_title": "Where are you?",
        "pos_note": "Type an address or use your location.",
        "pos_intro": "Dovino shows you the wines nearest to you. To start, we need your location.",
        "pos_small": "Your location is only used to sort the wines by distance.",
        "or": "or",
        "address_label": "Address",
        "you": "You",
        "hours_maps": "Hours on Google Maps",
        "cookie_link": "Cookies",
        "terms": "Terms of use",
        "use_mine": "Use my location",
        "or_address": "or type an address",
        "address_ph": "Type an address",
        "address_go": "Search",
        "pos_clear": "Remove location",
        "close": "Close",
        "noscript": "Search needs JavaScript. You can still browse all the wine lists.",
        "home_title": "Dovino – The wine you're looking for, near you",
        "home_desc": "Search for a bottle and find which venues have it on their list, at what price and how far away.",
        "venues_h1": "Venues near you",
        "venues_title": "Venues with their wine list online | Dovino",
        "venues_desc": "The venues whose wine list you can browse on Dovino, sorted by distance.",
        "n_wines": "{n} wines",
        "no_prices": "no prices",
        "carta_h1": "{name} wine list",
        "carta_title": "{name} wine list – {city} | Dovino",
        "carta_desc": "The wine list of {name} in {city}: {n} wines with producer, vintage and price. Checked on {date}.",
        "present_checked": "On the online wine list, checked on {date}.",
        "original": "Original list",
        "labels_only_note": "This venue publishes its wines without prices.",
        "search_in_carta": "Search this list",
        "wines_word": "wines",
        "glass": "glass",
        "bottle": "bottle",
        "by_glass": "by the glass",
        "price_nd": "price not listed",
        "vintage_nd": "vintage not listed",
        "open_carta": "Open the wine list",
        "cartas_h1": "Wine lists",
        "cartas_title": "Venue wine lists | Dovino",
        "cartas_desc": "All the venue wine lists on Dovino.",
        "checked_on": "checked on {date}",
        "checked_line": "List checked on {date}, {n} wines",
        "asporto": "takeaway",
        "nv": "NV",
        "types": {"enoteca": "Wine shop", "wine bar": "Wine bar", "ristorante": "Restaurant"},
        "call": "Call",
        "footer": [("about", "What is Dovino"), ("for-venues", "Own a venue?"), ("report", "Report an error"),
                   ("privacy", "Privacy"), ("contact", "Contact")],
        "footer_small": [("cookies", "Cookies"), ("terms", "Terms of use")],
        "company_data": "Company details",
        "vat": "VAT no.",
        "cf_vat": "Tax code and VAT no.",
        "register": "Companies Register",
        "service_of": "Dovino is a service of {name}",
        "office": "Registered office",
        "rea": "REA no.",
        "capital": "Share capital",
        "pec": "PEC",
        "tbd": "being updated",
        "email_tbd": "the email address will be published shortly",
        "lang_label": "Language",
        "and": "and",
        "country_label": "Country",
        "all_countries": "All countries",
        "city_label": "City",
        "all_cities": "All cities",
        "radius": "Maximum distance",
        "radius_note": "Applies only when your location is set.",
        "all_italy": "All of Italy",
        "everywhere": "Everywhere",
        "in_sala": "on site",
        "takeaway_price": "takeaway",
        "hours_label": "Opening hours",
        "hours_nd": "Hours not available – check with the venue",
        "service_line": "Dovino is a service of {name}, {place}",
        "tm_line": "Dovino™, trademark application pending",
        "js": {
            "posNotSet": "Location not set", "near": "Near {x}", "nearMe": "Near you", "change": "Change", "set": "Set",
            "tryWith": "Try", "cats": {"r": "Red", "w": "White", "s": "Sparkling", "p": "Rosé", "d": "Sweet", "o": "Orange"}, "understood": "Understood", "exPhrase": ["“sparkling under €50”", "“red in Rome under €40”"], "results": "{n} {q} in {v} venues", "result1": "{n} {q} in 1 venue", "noResults": "No results",
            "noResultsLong": "No venue has this wine on its online list. Try fewer words, no vintage, or remove a filter.",
            "needPos": "Set your location first to filter by distance.", "vintage": "Vintage", "other": "Other vintages or vintage not listed",
            "more": "Show more results", "vintageNd": "vintage not listed", "bottle": "bottle", "glass": "glass", "byGlass": "by the glass",
            "priceNd": "price not listed", "checked": "On the online wine list, checked on {d}", "openCarta": "Open the wine list",
            "filters": "Filters", "filtersN": "Filters ({n})", "upTo": "up to €{p}", "withinM": "within {n} m", "withinKm": "within {n} km",
            "onlyPriced": "Only with price", "removeFilter": "Remove filter", "geoNo": "Your browser cannot detect your location.",
            "geoFail": "Your location could not be detected. Try typing an address.", "detecting": "Detecting your location…",
            "useMine": "Use my location", "addrNotFound": "Address not found. Try adding the street number or the city.",
            "searching": "Searching…", "around": "{v} venues and {n} wines near you", "around1": "{v} venues and 1 wine near you",
            "inCity": "{n} venues in {c}", "inAll": "{n} venues", "inAll1": "1 venue", "inCity1": "1 venue in {c}", "allTypes": "All venues", "you": "You", "nWines": "{n} wines",
            "nResults": "{n} results", "from": "from {p}", "loading": "Loading the wines of the area…", "loadErr": "The data could not be loaded. Please try again shortly.",
            "types": {"enoteca": "Wine shop", "wine bar": "Wine bar", "ristorante": "Restaurant"},
            "prodOnly": "Other wines from producers matching your search", "inSala": "on site", "takeawayPrice": "takeaway", "allCities": "All cities", "allItaly": "All of Italy",
            "aroundAll": "{v} venues and {n} wines on Dovino", "inCityChip": "{c}",
            "noneInRadius": "No venue within {r} has this wine on its online list.",
            "nearestAt": "The nearest is {d} away ({c}).", "widenTo": "Widen to {r}", "noneInCity": "No results in {c}.",
            "elsewhere": "There are {n} results in other cities.", "allCitiesBtn": "Search all cities",
            "hoursLabel": "Opening hours", "hoursNd": "Hours not available – check with the venue",
            "days": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], "closed": "closed", "holidays": "public holidays", "always": "Open 24/7",
            "everyDay": "Every day", "kmShort": "{n} km", "radiusChip": "within {n} km",
            "inCarta": "{n} {q} on the list", "inCartaFrom": "{n} {q} on the list, from {p}", "inCartaAt": "{n} {q} on the list, {p}",
            "withinFrom": "Within {r} of {x}", "fromX": "Distances from {x}", "withinMe": "Within {r} of your location", "fromMe": "Distances from your location", "widen": "Widen", "changeArea": "Change",
            "noPosLine": "Set your location to see the nearest venues", "moreVenues": "Show more venues",
            "yourPos": "your location", "asporto": "takeaway", "nv": "NV", "inCityLine": "In {c}",
            "noVintage": "No wine from {y}: here are the other vintages.", "allInCarta": "See all {n} wines on the list",
            "today": "today", "yesterday": "yesterday", "checkedLine": "List checked {d}, {n} wines", "onDate": "on {d}", "closeLbl": "Close",
            "back": "Results for “{q}”", "perBottle": "per bottle", "priceNdCarta": "Price not listed on the wine list",
            "printed": "The wine list says", "wNote": "On the online wine list, checked {d}. Ask the venue before you go.",
            "directions": "Directions", "alsoIn": "Also found at", "vintageY": "vintage {y}", "noOthers": "No other venue nearby has this wine on its list.",
            "popAll": "All {n} {q} on the list", "moreWines": "Show more wines", "typeHint": "Keep at least one type of venue on.",
            "hoursTitle": "Hours", "dayNames": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"], "closedCap": "Closed",
            "posChanged": "Location set",
        },
    },
}

DRAFT = {"it": "Testo in bozza, da verificare con un consulente prima del lancio.",
         "en": "Draft text, to be reviewed by a legal adviser before launch."}

# Static pages: (title, html body). {email} and {company} are filled in at build time.
PAGES = {
    "it": {
        "about": ("Cos'è Dovino", """
<p>Dovino è un motore di ricerca per chi cerca una bottiglia precisa. Scrivi il vino e ti diciamo quali locali intorno a te ce l'hanno in carta, a che prezzo e a che distanza.</p>
<h2>Da dove vengono i dati</h2>
<p>Dovino legge le carte dei vini che i locali pubblicano già online, sul proprio sito o su piattaforme di menu digitali, le ricontrolla ogni giorno e le mostra tutte nello stesso formato.</p>
<h2>Cosa non sappiamo</h2>
<p>Una bottiglia presente nella carta online può essere terminata. Prima di andare, chiedi conferma al locale.</p>
<h2>Quanto costa</h2>
<p>Dovino è gratuito per chi cerca e per i locali.</p>"""),
        "for-venues": ("Hai un locale?", """
<p>Se il tuo locale (enoteca, wine bar o ristorante) pubblica la carta dei vini online, potrebbe essere già su Dovino: la presenza è gratuita e non richiede alcuna iscrizione.</p>
<h2>Vuoi comparire, correggere o essere rimosso?</h2>
<ul><li><b>Comparire:</b> mandaci il link alla tua carta dei vini (pagina web o PDF).</li>
<li><b>Correggere:</b> se un vino, un prezzo o un indirizzo non sono corretti, segnalacelo e lo sistemiamo.</li>
<li><b>Essere rimosso:</b> basta una richiesta, togliamo la tua carta rapidamente.</li></ul>
<p>Scrivici a {email}.</p>"""),
        "report": ("Segnala un errore", """
<p>Hai trovato un vino che non c'è più, un prezzo sbagliato o un indirizzo non corretto? Scrivici a {email} indicando il locale, il vino e cosa va corretto.</p>
<p>Ricorda che Dovino riporta la carta pubblicata online dal locale: se la carta originale non è aggiornata, il dato potrebbe non coincidere con quanto trovi sul posto.</p>"""),
        "privacy": ("Privacy", """
<p class="note">{draft}</p>
<p><b>Titolare del trattamento:</b> {company}.</p>
<h2>Quali dati trattiamo</h2>
<ul><li><b>Posizione:</b> se usi «Usa la mia posizione», le coordinate GPS restano nel tuo browser e servono solo a calcolare le distanze; non vengono inviate a noi né salvate su server.</li>
<li><b>Indirizzo scritto a mano:</b> per trasformarlo in coordinate viene inviato ai servizi di geocodifica basati su OpenStreetMap (Photon di Komoot e Nominatim), anche mentre lo scrivi per mostrare i suggerimenti. Non lo conserviamo.</li>
<li><b>Mappa:</b> le immagini della mappa sono caricate dai server di OpenStreetMap, che ricevono il tuo indirizzo IP come per qualsiasi sito.</li>
<li><b>Dati tecnici:</b> il fornitore di hosting (Netlify) registra nei log i dati tecnici delle richieste (es. indirizzo IP) per sicurezza e funzionamento del servizio.</li></ul>
<p>Non usiamo strumenti di profilazione né pubblicità. Non vendiamo dati personali.</p>
<h2>I tuoi diritti</h2>
<p>Puoi chiedere accesso, rettifica o cancellazione dei tuoi dati e proporre reclamo al Garante per la protezione dei dati personali. Scrivici a {email}.</p>"""),
        "cookies": ("Cookie", """
<p class="note">{draft}</p>
<p>Dovino usa un solo cookie tecnico, che ricorda la lingua scelta (italiano o inglese) per un anno. Non usiamo cookie di profilazione né di terze parti, quindi non è richiesto il consenso.</p>
<p>La posizione eventualmente impostata è conservata solo nel tuo browser (memoria locale), così non te la chiediamo a ogni visita, finché non la cambi o cancelli i dati del sito. Non viene inviata a noi.</p>"""),
        "terms": ("Termini d'uso", """
<p class="note">{draft}</p>
<ul><li>Dovino è un servizio informativo gratuito che riporta le carte dei vini pubblicate online dai locali.</li>
<li>I dati sono forniti così come pubblicati dai locali e possono non essere aggiornati: prezzi, annate e disponibilità vanno sempre confermati con il locale.</li>
<li>Dovino non vende vino e non è responsabile di acquisti o consumazioni presso i locali.</li>
<li>Nomi, marchi e loghi di locali e produttori appartengono ai rispettivi titolari.</li>
<li>Su richiesta del titolare, una carta viene rimossa rapidamente.</li></ul>"""),
        "contact": ("Contatti", """
<p>Per domande, segnalazioni o richieste dei locali scrivici a {email}.</p>"""),
    },
    "en": {
        "about": ("What is Dovino", """
<p>Dovino is a search engine for people looking for a specific bottle. Type the wine and we tell you which venues near you have it on their list, at what price and how far away.</p>
<h2>Where the data comes from</h2>
<p>Dovino reads the wine lists that venues already publish online, on their own website or on digital menu platforms, checks them again every day and shows them all in the same format.</p>
<h2>What we don't know</h2>
<p>A bottle on the online wine list may have sold out. Ask the venue before you go.</p>
<h2>What it costs</h2>
<p>Dovino is free for people searching and for venues.</p>"""),
        "for-venues": ("Own a venue?", """
<p>If your venue (wine shop, wine bar or restaurant) publishes its wine list online, it may already be on Dovino: being listed is free and needs no sign-up.</p>
<h2>Want to be listed, corrected or removed?</h2>
<ul><li><b>Be listed:</b> send us the link to your wine list (web page or PDF).</li>
<li><b>Correct:</b> if a wine, price or address is wrong, tell us and we'll fix it.</li>
<li><b>Be removed:</b> just ask and we'll take your list down quickly.</li></ul>
<p>Write to us at {email}.</p>"""),
        "report": ("Report an error", """
<p>Found a wine that's gone, a wrong price or a wrong address? Write to us at {email} with the venue, the wine and what needs fixing.</p>
<p>Dovino shows the list the venue publishes online: if the original list is out of date, it may not match what you find there.</p>"""),
        "privacy": ("Privacy", """
<p class="note">{draft}</p>
<p><b>Data controller:</b> {company}.</p>
<h2>What data we process</h2>
<ul><li><b>Location:</b> if you use "Use my location", the GPS coordinates stay in your browser and are only used to work out distances; they are not sent to us or stored on any server.</li>
<li><b>Typed address:</b> to turn it into coordinates it is sent to geocoding services based on OpenStreetMap (Komoot's Photon and Nominatim), also while you type, to show suggestions. We do not keep it.</li>
<li><b>Map:</b> map images are loaded from OpenStreetMap servers, which receive your IP address as with any website.</li>
<li><b>Technical data:</b> our hosting provider (Netlify) logs technical request data (e.g. IP address) for security and operation.</li></ul>
<p>We use no profiling or advertising tools. We do not sell personal data.</p>
<h2>Your rights</h2>
<p>You can ask to access, correct or delete your data and lodge a complaint with the Italian Data Protection Authority (Garante). Write to us at {email}.</p>"""),
        "cookies": ("Cookies", """
<p class="note">{draft}</p>
<p>Dovino uses a single technical cookie that remembers your chosen language (Italian or English) for one year. We use no profiling or third-party cookies, so no consent is required.</p>
<p>Any location you set is kept only in your browser (local storage), so we don't ask for it on every visit, until you change it or clear the site's data. It is not sent to us.</p>"""),
        "terms": ("Terms of use", """
<p class="note">{draft}</p>
<ul><li>Dovino is a free information service showing the wine lists that venues publish online.</li>
<li>Data is provided as published by the venues and may be out of date: always confirm prices, vintages and availability with the venue.</li>
<li>Dovino does not sell wine and is not responsible for purchases or consumption at the venues.</li>
<li>Names, trademarks and logos of venues and producers belong to their owners.</li>
<li>At the owner's request, a wine list is removed quickly.</li></ul>"""),
        "contact": ("Contact", """
<p>For questions, error reports or requests from venues, write to us at {email}.</p>"""),
    },
}


# Typographic apostrophe in the Italian interface (Paolo, second round, 8): "Cos'è" -> "Cos’è".
def _typo(x):
    from .normalize import apostrophes
    if isinstance(x, str):
        return apostrophes(x)
    if isinstance(x, list):
        return [_typo(y) for y in x]
    if isinstance(x, tuple):
        return tuple(_typo(y) for y in x)
    if isinstance(x, dict):
        return {k: _typo(v) for k, v in x.items()}
    return x


T["it"] = _typo(T["it"])
PAGES["it"] = _typo(PAGES["it"])
DRAFT["it"] = _typo(DRAFT["it"])

# Spanish (Madrid, Barcelona): strings in i18n_es.py
from .i18n_es import DRAFT_ES, PAGES_ES, T_ES  # noqa: E402

LANGS = ("it", "en", "es")
T["es"] = T_ES
PAGES["es"] = PAGES_ES
DRAFT["es"] = DRAFT_ES
