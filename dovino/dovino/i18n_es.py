"""Spanish interface strings and static pages (same keys as the English ones in i18n.py)."""
from __future__ import annotations

T_ES = {
    "html_lang": "es",
    "tagline": "El vino que buscas, cerca de ti",
    "search_label": "Busca un vino por bodega, etiqueta o denominación",
    "try_with": "Prueba con",
    "filters": "Filtros",
    "pos_not_set": "Ubicación no indicada",
    "set": "Indicar",
    "nearby_link": "Ver todos los locales en Dovino",
    "venues_sub": "Los locales con la carta de vinos online, del más cercano al más lejano.",
    "venue_types": "Tipo de local",
    "type_chips": [("ristorante", "Restaurantes"), ("enoteca", "Vinotecas"), ("wine bar", "Bares de vinos")],
    "filters_note": "Siguen activos también en las próximas búsquedas.",
    "map_note": "Posiciones aproximadas.",
    "count_bar": "Ordenar",
    "sort_dist": "Distancia",
    "sort_price": "Precio más bajo",
    "list": "Lista",
    "map": "Mapa",
    "vintage": "Añada",
    "any": "Cualquiera",
    "max_price": "Precio máximo por botella",
    "any_price": "Cualquier precio",
    "any_vintage": "Cualquier añada",
    "done": "Hecho",
    "confirm": "Confirmar",
    "show_venues": "Ver locales",
    "your_position": "Tu ubicación",
    "up_to": "hasta {p} €",
    "distance": "Distancia",
    "within_m": "a menos de {n} m",
    "within_km": "A menos de {n} km",
    "price": "Precio",
    "all_wines": "Todos los vinos",
    "only_priced": "Solo con precio en carta",
    "reset": "Quitar filtros",
    "show_results": "Ver resultados",
    "pos_title": "¿Dónde estás?",
    "pos_note": "Escribe una dirección o usa tu ubicación.",
    "pos_intro": "Dovino te muestra los vinos más cerca de ti. Para empezar, necesitamos tu ubicación.",
    "pos_small": "Tu ubicación solo sirve para ordenar los vinos por distancia.",
    "or": "o",
    "address_label": "Dirección",
    "you": "Tú",
    "hours_maps": "Horario en Google Maps",
    "cookie_link": "Cookies",
    "terms": "Condiciones de uso",
    "use_mine": "Usar mi ubicación",
    "or_address": "o escribe una dirección",
    "address_ph": "Escribe una dirección",
    "address_go": "Buscar",
    "pos_clear": "Quitar ubicación",
    "close": "Cerrar",
    "noscript": "La búsqueda necesita JavaScript. Aun así puedes consultar todas las cartas de vinos.",
    "home_title": "Dovino – El vino que buscas, cerca de ti",
    "home_desc": "Busca una botella y descubre qué locales la tienen en carta, a qué precio y a qué distancia.",
    "venues_h1": "Locales cerca de ti",
    "venues_title": "Locales con la carta de vinos online | Dovino",
    "venues_desc": "Los locales cuya carta de vinos puedes consultar en Dovino, ordenados por distancia.",
    "n_wines": "{n} vinos",
    "no_prices": "sin precios",
    "carta_h1": "Carta de vinos de {name}",
    "carta_title": "Carta de vinos de {name} – {city} | Dovino",
    "carta_desc": "La carta de vinos de {name} en {city}: {n} vinos con bodega, añada y precio. Revisada el {date}.",
    "present_checked": "En la carta de vinos online, revisada el {date}.",
    "original": "Carta original",
    "labels_only_note": "Este local publica sus vinos sin precios.",
    "search_in_carta": "Buscar en esta carta",
    "wines_word": "vinos",
    "glass": "copa",
    "bottle": "botella",
    "by_glass": "por copas",
    "price_nd": "precio no indicado",
    "vintage_nd": "añada no indicada",
    "open_carta": "Abrir la carta de vinos",
    "cartas_h1": "Cartas de vinos",
    "cartas_title": "Cartas de vinos de los locales | Dovino",
    "cartas_desc": "Todas las cartas de vinos de los locales en Dovino.",
    "checked_on": "revisada el {date}",
    "checked_line": "Carta revisada el {date}, {n} vinos",
    "asporto": "para llevar",
    "nv": "s. a.",
    "types": {"enoteca": "Vinoteca", "wine bar": "Bar de vinos", "ristorante": "Restaurante"},
    "call": "Llamar",
    "footer": [("about", "Qué es Dovino"), ("for-venues", "¿Tienes un local?"), ("report", "Avisar de un error"),
               ("privacy", "Privacidad"), ("contact", "Contacto")],
    "footer_small": [("cookies", "Cookies"), ("terms", "Condiciones de uso")],
    "company_data": "Datos de la empresa",
    "vat": "N.º IVA",
    "cf_vat": "Código fiscal y n.º IVA",
    "register": "Registro Mercantil",
    "service_of": "Dovino es un servicio de {name}",
    "office": "Domicilio social",
    "rea": "N.º REA",
    "capital": "Capital social",
    "pec": "PEC",
    "tbd": "en actualización",
    "email_tbd": "la dirección de correo se publicará en breve",
    "lang_label": "Idioma",
    "and": "y",
    "country_label": "País",
    "all_countries": "Todos los países",
    "city_label": "Ciudad",
    "all_cities": "Todas las ciudades",
    "radius": "Distancia máxima",
    "radius_note": "Solo se aplica si has indicado tu ubicación.",
    "all_italy": "Toda Italia",
    "everywhere": "En todas partes",
    "in_sala": "en el local",
    "takeaway_price": "para llevar",
    "hours_label": "Horario",
    "hours_nd": "Horario no disponible: consúltalo con el local",
    "service_line": "Dovino es un servicio de {name}, {place}",
    "tm_line": "Dovino™, marca en trámite de registro",
    "js": {
        "posNotSet": "Ubicación no indicada", "near": "Cerca de {x}", "nearMe": "Cerca de ti", "change": "Cambiar", "set": "Indicar",
        "tryWith": "Prueba con", "cats": {"r": "Tinto", "w": "Blanco", "s": "Espumoso", "p": "Rosado", "d": "Dulce", "o": "Naranja"},
        "understood": "He entendido", "exPhrase": ["“espumoso por menos de 50 €”", "“tinto en Madrid por menos de 30 €”"],
        "results": "{n} {q} en {v} locales", "result1": "{n} {q} en 1 local", "noResults": "Sin resultados",
        "noResultsLong": "Ningún local tiene este vino en su carta online. Prueba con menos palabras, sin añada o quitando un filtro.",
        "needPos": "Indica primero tu ubicación para filtrar por distancia.", "vintage": "Añada", "other": "Otras añadas o añada no indicada",
        "more": "Ver más resultados", "vintageNd": "añada no indicada", "bottle": "botella", "glass": "copa", "byGlass": "por copas",
        "priceNd": "precio no indicado", "checked": "En la carta de vinos online, revisada el {d}", "openCarta": "Abrir la carta de vinos",
        "filters": "Filtros", "filtersN": "Filtros ({n})", "upTo": "hasta {p} €", "withinM": "a menos de {n} m", "withinKm": "a menos de {n} km",
        "onlyPriced": "Solo con precio", "removeFilter": "Quitar filtro", "geoNo": "Tu navegador no puede detectar tu ubicación.",
        "geoFail": "No se ha podido detectar tu ubicación. Prueba a escribir una dirección.", "detecting": "Detectando tu ubicación…",
        "useMine": "Usar mi ubicación", "addrNotFound": "Dirección no encontrada. Prueba a añadir el número o la ciudad.",
        "searching": "Buscando…", "around": "{v} locales y {n} vinos cerca de ti", "around1": "{v} locales y 1 vino cerca de ti",
        "inCity": "{n} locales en {c}", "inAll": "{n} locales", "inAll1": "1 local", "inCity1": "1 local en {c}", "allTypes": "Todos los locales", "you": "Tú", "nWines": "{n} vinos",
        "nResults": "{n} resultados", "from": "desde {p}", "loading": "Cargando los vinos de la zona…", "loadErr": "No se han podido cargar los datos. Inténtalo de nuevo en un momento.",
        "types": {"enoteca": "Vinoteca", "wine bar": "Bar de vinos", "ristorante": "Restaurante"},
        "prodOnly": "Otros vinos de bodegas que coinciden con tu búsqueda", "inSala": "en el local", "takeawayPrice": "para llevar",
        "allCities": "Todas las ciudades", "allItaly": "Toda Italia",
        "aroundAll": "{v} locales y {n} vinos en Dovino", "inCityChip": "{c}",
        "noneInRadius": "Ningún local a menos de {r} tiene este vino en su carta online.",
        "nearestAt": "El más cercano está a {d} ({c}).", "widenTo": "Ampliar a {r}", "noneInCity": "Sin resultados en {c}.",
        "elsewhere": "Hay {n} resultados en otras ciudades.", "allCitiesBtn": "Buscar en todas las ciudades",
        "hoursLabel": "Horario", "hoursNd": "Horario no disponible: consúltalo con el local",
        "days": ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"], "closed": "cerrado", "holidays": "festivos", "always": "Abierto 24 h",
        "everyDay": "Todos los días", "kmShort": "{n} km", "radiusChip": "a menos de {n} km",
        "inCarta": "{n} {q} en la carta", "inCartaFrom": "{n} {q} en la carta, desde {p}", "inCartaAt": "{n} {q} en la carta, {p}",
        "withinFrom": "A menos de {r} de {x}", "fromX": "Distancias desde {x}", "withinMe": "A menos de {r} de tu ubicación",
        "fromMe": "Distancias desde tu ubicación", "widen": "Ampliar", "changeArea": "Cambiar",
        "noPosLine": "Indica tu ubicación para ver los locales más cercanos", "moreVenues": "Ver más locales",
        "yourPos": "tu ubicación", "asporto": "para llevar", "nv": "s. a.", "inCityLine": "En {c}",
        "noVintage": "Ningún vino de {y}: aquí tienes las otras añadas.", "allInCarta": "Ver los {n} vinos de la carta",
        "today": "hoy", "yesterday": "ayer", "checkedLine": "Carta revisada {d}, {n} vinos", "onDate": "el {d}", "closeLbl": "Cerrar",
        "back": "Resultados de «{q}»", "perBottle": "por botella", "priceNdCarta": "Precio no indicado en la carta",
        "printed": "En la carta pone", "wNote": "En la carta de vinos online, revisada el {d}. Pregunta al local antes de ir.",
        "directions": "Cómo llegar", "alsoIn": "También en", "vintageY": "añada {y}", "noOthers": "Ningún otro local cercano tiene este vino en carta.",
        "popAll": "Los {n} {q} de la carta", "moreWines": "Ver más vinos", "typeHint": "Deja activo al menos un tipo de local.",
        "hoursTitle": "Horario", "dayNames": ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"], "closedCap": "Cerrado",
        "posChanged": "Ubicación indicada",
    },
}

DRAFT_ES = "Texto provisional, pendiente de revisión por un asesor legal antes del lanzamiento."

PAGES_ES = {
    "about": ("Qué es Dovino", """
<p>Dovino es un buscador para quien busca una botella concreta. Escribe el vino y te decimos qué locales cerca de ti lo tienen en carta, a qué precio y a qué distancia.</p>
<h2>De dónde salen los datos</h2>
<p>Dovino lee las cartas de vinos que los locales ya publican online, en su propia web o en plataformas de menús digitales, las vuelve a revisar a menudo y las muestra todas con el mismo formato.</p>
<h2>Lo que no sabemos</h2>
<p>Una botella de la carta online puede haberse agotado. Antes de ir, confírmalo con el local.</p>
<h2>Cuánto cuesta</h2>
<p>Dovino es gratis para quien busca y para los locales.</p>"""),
    "for-venues": ("¿Tienes un local?", """
<p>Si tu local (vinoteca, bar de vinos o restaurante) publica su carta de vinos online, puede que ya esté en Dovino: aparecer es gratis y no hace falta registrarse.</p>
<h2>¿Quieres aparecer, corregir algo o que te retiremos?</h2>
<ul><li><b>Aparecer:</b> envíanos el enlace a tu carta de vinos (página web o PDF).</li>
<li><b>Corregir:</b> si un vino, un precio o una dirección no son correctos, avísanos y lo arreglamos.</li>
<li><b>Ser retirado:</b> basta con pedirlo y quitamos tu carta enseguida.</li></ul>
<p>Escríbenos a {email}.</p>"""),
    "report": ("Avisar de un error", """
<p>¿Has encontrado un vino que ya no está, un precio equivocado o una dirección incorrecta? Escríbenos a {email} indicando el local, el vino y qué hay que corregir.</p>
<p>Dovino muestra la carta que el local publica online: si la carta original no está actualizada, puede no coincidir con lo que encuentres allí.</p>"""),
    "privacy": ("Privacidad", """
<p class="note">{draft}</p>
<p><b>Responsable del tratamiento:</b> {company}.</p>
<h2>Qué datos tratamos</h2>
<ul><li><b>Ubicación:</b> si usas «Usar mi ubicación», las coordenadas GPS se quedan en tu navegador y solo sirven para calcular distancias; no se nos envían ni se guardan en ningún servidor.</li>
<li><b>Dirección escrita:</b> para convertirla en coordenadas se envía a servicios de geocodificación basados en OpenStreetMap (Photon de Komoot y Nominatim), también mientras escribes, para mostrar sugerencias. No la guardamos.</li>
<li><b>Mapa:</b> las imágenes del mapa se cargan desde los servidores de OpenStreetMap, que reciben tu dirección IP como en cualquier web.</li>
<li><b>Datos técnicos:</b> nuestro proveedor de alojamiento (Netlify) registra datos técnicos de las peticiones (p. ej., la dirección IP) por seguridad y funcionamiento.</li></ul>
<p>No usamos herramientas de perfilado ni publicidad. No vendemos datos personales.</p>
<h2>Tus derechos</h2>
<p>Puedes pedir el acceso, la rectificación o la supresión de tus datos y presentar una reclamación ante la autoridad italiana de protección de datos (Garante). Escríbenos a {email}.</p>"""),
    "cookies": ("Cookies", """
<p class="note">{draft}</p>
<p>Dovino usa una sola cookie técnica, que recuerda el idioma elegido durante un año. No usamos cookies de perfilado ni de terceros, así que no hace falta consentimiento.</p>
<p>La ubicación que indiques se guarda solo en tu navegador (almacenamiento local), para no pedírtela en cada visita, hasta que la cambies o borres los datos del sitio. No se nos envía.</p>"""),
    "terms": ("Condiciones de uso", """
<p class="note">{draft}</p>
<ul><li>Dovino es un servicio informativo gratuito que muestra las cartas de vinos que los locales publican online.</li>
<li>Los datos se ofrecen tal como los publican los locales y pueden no estar actualizados: confirma siempre precios, añadas y disponibilidad con el local.</li>
<li>Dovino no vende vino y no es responsable de compras o consumiciones en los locales.</li>
<li>Los nombres, marcas y logotipos de locales y bodegas pertenecen a sus titulares.</li>
<li>Si el titular lo pide, retiramos su carta enseguida.</li></ul>"""),
    "contact": ("Contacto", """
<p>Para preguntas, avisos de errores o peticiones de los locales, escríbenos a {email}.</p>"""),
}
