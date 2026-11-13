# Dovino: prueba técnica (fase 1)

Pipeline mínimo que convierte las cartas de vino publicadas online en un índice
consultable. Corresponde a los pasos 1–5 del documento de Paolo: fuente, control
diario, extracción, matching e índice.

```bash
pip install requests beautifulsoup4 lxml rapidfuzz pytest   # + poppler-utils (pdftotext)
python -m dovino.pipeline            # descarga, importa, diff/guard, índice -> out/
python -m dovino.search "barolo 2019" --max-price 80
python -m pytest -q
```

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

## Resultados (ejecución del 13/11/2026)

| Local | Formato real | Filas | Grounding | Con añada | Notas |
|---|---|---|---|---|---|
| Cuvée | HTML Squarespace (bloque Menu) | 210 | 100 % | 2 % | El importador es **genérico para Squarespace**: sirve para cualquier local con ese CMS. |
| Veritas | HTML a medida (Next.js) | 87 | 100 % | **0 %** | La carta no indica la añada en ningún vino. Mescita excluida, como en el brief. |
| Il Vinodromo | PDF de texto, 20 páginas (exportado de Excel) | 710 / 710 líneas con € | 100 % | 82 % | 10 filas con añadas múltiples ("21/22") o edad ("12yo"), marcadas. La denominación suele estar en la columna de la uva. |
| Bistrot66 | HTML, solo copas | 6 | 100 % | 0 % | **No hay carta de botellas online**. El PDF de 2 páginas es el menú de comida y es **solo imagen** (necesitaría OCR). |
| Luca & Andrea | — | 0 | — | — | **Fuente no encontrada.** `lucaeandreanavigli.it` hoy es un sitio de casino (dominio caducado y reutilizado). |

- Revisión manual de 45 filas aleatorias (15 por Cuvée, Veritas y Vinodromo): 45/45 con vino, productor, añada, formato y precio correctos.
- Una ejecución completa tarda ~20 s con las pausas de cortesía. Una ejecución sin cambios no descarga nada nuevo.
- Catálogo: 1.013 entradas → 944 vinos canónicos. **Ningún vino coincide con certeza entre dos locales.** Cinco productores aparecen en 2+ locales, pero con vinos distintos. El único caso dudoso (Monzio Compagnoni, "Franciacorta brut Rosè" de Veritas frente a "Rosé alla Moda" o "Brut alla Moda" de Cuvée) termina correctamente en la cola de revisión.

## Lo que aprendimos (para la respuesta a Paolo)

1. **Hay 3 fuentes listas, no 5.** Bistrot66 no publica las botellas y la web de Luca & Andrea ya no existe. La lista de fuentes se queda vieja enseguida: el censimento tiene que volver a verificar las fuentes cada vez.
2. **El agente de descubrimiento tiene que reconocer los dominios secuestrados.** Una web de restaurante que hoy aloja un casino respondería "200 OK". La verificación automática (paso 2 del censimento) tiene que comprobar que la página contiene realmente vinos y precios.
3. **La añada falta a menudo.** Veritas no la indica en ningún vino y Cuvée en el 98 %. Buscar "Barolo 2019" en esas cartas nunca da un resultado exacto, así que el grupo "otras añadas / añada no indicada" es el caso normal, no la excepción.
4. **Para formatos estructurados no hace falta un LLM.** Los parsers deterministas dan el 100 % de grounding a coste cero y son reproducibles. El LLM conviene reservarlo para PDF libres y desordenados, o como respaldo cuando falla un importador. Así el coste de extracción queda casi en cero.
5. **Las plataformas valen el doble, y los CMS también.** El importador de Squarespace ya es reutilizable. Hay que mapear qué CMS usan los locales (Squarespace, Wix, WordPress + plugins de menú), no solo las plataformas de menú.
6. **Con poca densidad, el matching entre locales es raro.** Con 4 locales de estilos distintos (natural, clásico) hay cero solapamientos. El valor de Dovino depende de la densidad de locales por zona, y la búsqueda por denominación ("barolo") funciona aunque no haya matching.
7. **Casos difíciles para la búsqueda:** "Barolo Chinato" no es un Barolo, y "Marchesi di Barolo" es un productor y no una denominación. Ya están parcialmente resueltos con la relevancia por campo. Para el resto hace falta un diccionario de denominaciones.

## Siguientes pasos

- Coordenadas de los locales (geocoding) y orden por distancia.
- Encontrar la URL correcta de Luca & Andrea y sustituir Bistrot66 por otro local.
- Ampliar a 20–30 cartas: Leggimenu y EnoWeb y, si hacen falta, LLM de respaldo para los PDF libres.
- Diccionario de denominaciones (DOC/DOCG/AOC) para separar la denominación de la etiqueta y del productor.
- Ejecución diaria programada (cron) y alertas cuando se bloquea una actualización.

Los datos descargados (`data/`) y los resultados (`out/`) no se versionan: son de los locales.
