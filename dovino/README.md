# Dovino

**Ciudades:** Milano (37 locales) y Roma (28 locales). Para añadir otra: censo (`python -m dovino.census`), fuentes en `sources.json` con `city`, y `python -m dovino.pipeline --city <Ciudad>`.

# Prueba técnica (fase 1)

Pipeline mínimo que convierte las cartas de vino publicadas online en un índice
consultable. Corresponde a los pasos 1–5 del documento de Paolo: fuente, control
diario, extracción, matching e índice.

```bash
pip install requests beautifulsoup4 lxml rapidfuzz pytest   # + poppler-utils (pdftotext)
python -m dovino.pipeline            # descarga, importa, diff/guard, índice -> out/
python -m dovino.search "barolo 2019" --max-price 80
python -m pytest -q
```

## Actualización diaria automática

`.github/workflows/dovino-daily.yml` (GitHub Actions) se ejecuta cada día a las 04:17 UTC y también a mano con «Run workflow»:
descarga las cartas, importa los cambios, reconstruye el sitio y lo publica en Netlify. El estado del día anterior
(ETag, últimas filas válidas) se guarda en la caché de Actions, así que los bloqueos por anomalías siguen funcionando.

Configuración en GitHub (Settings → Secrets and variables → Actions):
- Secret `NETLIFY_AUTH_TOKEN`: token personal de Netlify (User settings → Applications → Personal access tokens).
- Variables opcionales: `NETLIFY_SITE_ID`, `DOVINO_BASE_URL` (p. ej. `https://dovino.it`), `DOVINO_INDEX=true` para abrir el sitio a Google.

El resumen de cada ejecución (locales, cambios, bloqueos) aparece en la pestaña Actions.

## Portal web

```bash
python -m dovino.pipeline                       # actualiza out/index.json
python -m dovino.site --base-url https://dovino.it   # genera site/ (estático)
python -m http.server -d site 8000              # verlo en local
```

Sitio estático pensado para el móvil, sin cuentas ni servidor: `site/` se puede subir a cualquier hosting.

- **Búsqueda** (`web/app.js`): productor, etiqueta o denominación, tolerante a erratas; añada pedida primero y las demás en grupo aparte; filtros de añada, precio máximo y distancia; orden por cercanía o precio; posición del móvil o zona de Milán.
- **Mapa** (Leaflet + OpenStreetMap): todos los locales, o solo los que tienen el vino buscado con su precio mínimo.
- **Cartas dentro de Dovino** (`carta/<local>.html`): mismo formato para todos, vino buscado resaltado, fuente y fecha del último control, enlace discreto al original.
- **Resultados por vino** (segunda ronda de Paolo): cada fila es una botella en un local; al tocarla se abre su ficha con «Lo trovi anche in». Nombres de vinos y productores uniformes (`dovino/normalize.py`, conservador; la ficha muestra siempre el texto original).
- **Páginas para Google**: una por carta, más `sitemap.xml` (las páginas por vino «Vini presenti in più locali» se quitaron).
- **Horarios** (`python tools/hours.py`): busca `opening_hours` de cada local en OpenStreetMap (Nominatim con extratags; `--overpass` prueba antes la API Overpass), 1 petición cada 2 s, y los guarda en `hours.json` (no en `sources.json`). `site.py` los incluye en el índice; el icono (i) los muestra como tabla de la semana, siempre con el enlace «Orari su Google Maps» (gratis, sin clave API).
- Pendiente: medir búsquedas y aperturas de carta por local (necesita un pequeño servicio de analítica).

## Qué hace

| Paso | Archivo | Cómo |
|---|---|---|
| 1. Registrar la fuente | `sources.json` | Página que enlaza la carta + URL de la carta. Si el PDF cambia de nombre, se vuelve a encontrar desde la página (`fetch.rediscover_pdf`). |
| 2. Control diario | `dovino/fetch.py` | GET condicional con ETag/Last-Modified (Vinodromo responde 304) y hash SHA-256 como alternativa. Respeta robots.txt, UA propio y una pausa entre sitios. |
| 3. Extracción | `dovino/importers.py` | Un importador por formato, determinista (sin LLM). |
| 3b. Solo cambios relevantes | `dovino/diffguard.py` | El diff se hace sobre las filas extraídas, no sobre los bytes de la página: un cambio en el menú del sitio no cuenta como cambio. |
| 4. Bloqueo de anomalías | `dovino/diffguard.py` | Carta vacía, número de botellas a la mitad, más del 60 % eliminado o la mitad sin precio: se conserva la última versión válida y se marca. |
| 4b. Matching | `dovino/match.py` | Normalización + similitud difusa (rapidfuzz) por productor y luego por vino. La añada es un atributo de la fila, no de la identidad del vino. Los casos dudosos van a `out/review_queue.json`. |
| 5. Índice + búsqueda | `out/index.json`, `dovino/search.py` | Primero la añada pedida y después las demás en un grupo aparte. Coincidencia en el nombre del vino antes que en el productor. Siempre con la fecha del último control. |
| Calidad | `dovino/audit.py` | Grounding: nombre, productor y precio de cada fila deben aparecer en el texto de la fuente. Cobertura: tokens de precio en la fuente frente a filas extraídas. |

## Resultados (ejecución del 15/11/2026)

| Local | Fuente | Vinos | Con precio | Con añada |
|---|---|---|---|---|
| Rovello 18 | plataforma EnoWeb (encontrado por el censo automático) | 1.623 | sí | 94 % |
| Il Vinodromo | PDF de texto en su web | 710 | sí | 82 % |
| N'Ombra de Vin | PDF en Google Drive (excepción de robots.txt, decisión nuestra) | 597 | sí | 96 % |
| Onest | plataforma EnoWeb | 528 | sí | 89 % |
| Minerale | JSON dentro de su web | 478 | sí | 92 % |
| Enocentrico | plataforma EnoWeb | 352 | sí | 89 % |
| Taverna Guyot | tabla HTML | 285 | sí | 70 % (76 con dos añadas) |
| Cuvée | HTML Squarespace | 210 | sí | 2 % |
| Veritas | HTML a medida | 87 | sí | 0 % |
| Luca & Andrea | HTML WordPress | 50 | sí | 0 % |
| The Odd Wine | plataforma Menumal (navegador automático, `tools/render_menumal.js`) | 92 | sí | 73 % |
| Remedy | plataforma EnoWeb | 6.899 | **no** (solo etiquetas) | 96 % |

- **11.907 entradas de 12 locales; 5.008 con precio en 11 locales.** 7.692 vinos distintos; **823 aparecen en 2 o más locales** y 276 casos dudosos están en la cola de revisión.
- Grounding automático: 100 % en todas las fuentes (99,7 % en Enocentrico). Revisión manual: 45/45 filas y 22/22 coincidencias entre locales correctas.
- Búsqueda con distancia: `python -m dovino.search "barolo 2019" --near 45.4642,9.19 --sort distance`.
- Una ejecución completa tarda ~1 minuto; sin cambios en las fuentes no descarga nada nuevo.

### Fuentes no activas

| Local | Motivo |
|---|---|
| CIZ, Enoteca Vino (TAAC) | El importador está hecho y probado (CIZ: 1.585 etiquetas, con precio para llevar y **unidades en stock**), pero el servidor de datos de TAAC prohíbe el acceso automático (robots.txt `Disallow: /`). Hace falta permiso de TAAC o del local. |
| La Vineria (Leggimenu) | Cloudflare responde 403 a peticiones automáticas; no se intenta esquivar. |
| Deposito Enoteca (Menumal) | Solo 13 vinos por copa. |
| Reverso | Carta en PDF enlazada desde /winelist, pero el servidor corta la conexión. |
| La Cantina di Franco | PDF con ~1.000 vinos, pero de 2019: demasiado antiguo. |
| Bistrot66 | Solo vinos por copa: excluido por la regla de Paolo (`publish: false`). |
| Pane e Vino | Etiquetas sin precios en su web. |

### Censo automático (`dovino/census.py`)

Revisa la web de cada local y decide si publica una carta con precios. El censo prueba además los importadores genéricos (EnoWeb, Squarespace, JSON embebido) y marca como `auto:` las cartas que ya se pueden leer sin trabajo adicional. Sobre los 31 locales de Paolo, 54 de OpenStreetMap y 42 de guías (127 en total): la mayoría no publica carta online; unos 10 no tienen web propia (solo Instagram o Facebook); 5 son tiendas online (Flor, Vinoir, Signorvino, Vino45, Hic), pendientes de decidir si entran.

## Lo que aprendimos (para la respuesta a Paolo)

1. **La lista de fuentes se queda vieja enseguida.** Bistrot66 no publica las botellas y Luca & Andrea cambió de dominio (el antiguo es hoy un casino). El censimento tiene que volver a verificar las fuentes cada vez.
2. **El agente de descubrimiento tiene que reconocer los dominios secuestrados.** Una web de restaurante que hoy aloja un casino respondería "200 OK". La verificación automática (paso 2 del censimento) tiene que comprobar que la página contiene realmente vinos y precios.
3. **La añada falta a menudo.** Veritas no la indica en ningún vino y Cuvée en el 98 %. Buscar "Barolo 2019" en esas cartas nunca da un resultado exacto, así que el grupo "otras añadas / añada no indicada" es el caso normal, no la excepción.
4. **Para formatos estructurados no hace falta un LLM.** Los parsers deterministas dan el 100 % de grounding a coste cero y son reproducibles. El LLM conviene reservarlo para PDF libres y desordenados, o como respaldo cuando falla un importador. Así el coste de extracción queda casi en cero.
5. **Las plataformas valen el doble, y los CMS también.** El importador de Squarespace ya es reutilizable. Hay que mapear qué CMS usan los locales (Squarespace, Wix, WordPress + plugins de menú), no solo las plataformas de menú.
6. **El matching entre locales crece con la densidad.** Con 4 locales había cero solapamientos; con 10 hay 284 vinos en 2+ locales. La búsqueda por denominación ("barolo") funciona aunque no haya matching.
8. **Las plataformas dan los mejores datos, pero ponen condiciones.** EnoWeb es abierta y muy estructurada (un importador sirve para todos sus locales). TAAC incluso da stock real, pero prohíbe el acceso automático: conviene pedir permiso o un acuerdo.
7. **Casos difíciles para la búsqueda:** "Barolo Chinato" no es un Barolo, y "Marchesi di Barolo" es un productor y no una denominación. Ya están parcialmente resueltos con la relevancia por campo. Para el resto hace falta un diccionario de denominaciones.

## Siguientes pasos

- Web pública: búsqueda, mapa y páginas por carta y por vino (para Google).
- Pedir permiso a TAAC (o a CIZ y Enoteca Vino) y un enlace directo a N'Ombra de Vin.
- Decidir si entran las tiendas online y Remedy (sin precios).
- Diccionario de denominaciones (DOC/DOCG/AOC) para separar denominación, etiqueta y productor.
- Ejecución diaria programada y alertas cuando se bloquea una actualización.

Los datos descargados (`data/`) y los resultados (`out/`) no se versionan: son de los locales.
