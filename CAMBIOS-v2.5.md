# Rascal Cinema v2.5 — cambios

Base: la copia local `rascal-cinema-v2-feat-tmdb-player-profiles` (v2.4 con modificaciones propias del 1–3 dic 2026).
No hay migraciones nuevas: `alembic upgrade head` sigue en `0006`.

Entregables:
- `rascal-cinema-v2.5.patch`: diferencias contra esa copia (4 archivos). Se aplica con `patch -p1` desde la raíz.
  Los archivos ya están escritos en la carpeta del proyecto; el parche sirve como registro y para aplicarlo en otra copia.
- Este documento.

## Qué se implementa

### Subtítulos automáticos en pantalla (Video.js) — hecho

**Conversión a WebVTT (`src/rascal/media/subtitles.py`)**
- `to_webvtt` elimina cualquier BOM (`\ufeff`), también si quedó duplicado tras decodificar, y los caracteres nulos.
- Las marcas de tiempo se aceptan con hora de 1–2 dígitos u omitida (`0:01:02,5`, `01:04,250`), con coma o punto
  y con 1–3 decimales. Siempre salen como `HH:MM:SS.mmm`. Sólo se tocan las líneas con `-->`, así que un texto
  como «12:30,500» dentro del diálogo no se modifica.
- Se eliminan las etiquetas de estilo ASS (`{\an8}`, `{\i1}`…) que algunos `.srt` arrastran y el navegador mostraría como texto.
- Los `.vtt` que ya traen cabecera `WEBVTT` también se normalizan (CRLF, comas decimales).
- Función nueva `webvtt_bytes(raw)`: devuelve UTF-8 sin BOM listo para servir. Si el contenido no tiene marcas
  de tiempo, lo devuelve tal cual (sin BOM).

**Rutas (`src/rascal/web.py`, sólo 3 puntos)**
- `/subtitles/{movie_id}/{archivo}` y `/subtitles/episode/{episode_id}/{archivo}` sirven a través de `webvtt_bytes`:
  los subtítulos guardados antes de esta versión también salen limpios, sin volver a subirlos.
- `/api/subtitles/proxy` convierte siempre con `to_webvtt`, también cuando la respuesta ya dice ser WebVTT.

**Reproductor (`src/rascal/streaming/templates/player.html`)**
- Selección automática de la pista en español sin pulsar CC. Prioridad: Latino (`latino`, `latam`, `es-419`, `es-mx`)
  y después `es`, `es-*`, `spa`, `esp`, «Español», «Castellano» o «Spanish». Sólo se activa si no hay otra pista visible.
  Se evalúa en `ready`, en `loadedmetadata` y al añadirse cada pista, así que funciona con los subtítulos de add-ons
  que llegan después.
- Si el usuario elige otra pista o los desactiva (con el menú CC o con el selector de arriba), no se vuelve a tocar su elección.
- Si sólo hay pistas en otro idioma, no se activa ninguna.

### Corrección: subtítulos en modo remux — hecho
Este fallo ya existía antes de esta versión.
- **Antes:** las pistas se añadían con `manualCleanup=false`. En los modos `remux`/`remux_audio`/`transcode`, «Ir a»
  cambia la fuente, y Video.js borraba todas las pistas. Además, el vídeo remuxado empieza en 0 aunque corresponda
  al segundo `offset`, así que los tiempos quedaban desfasados.
- **Ahora:** las pistas se añaden con `manualCleanup=true` y sus tiempos se desplazan según `offset`, al cargar la
  pista y en cada cambio de fuente. También al reanudar desde `startAt`.

## Fuera de alcance, a propósito

- **Puntos 1, 3 y 4 de la petición:** reproducir las fuentes que `addon_streams.py` obtiene de recursos `stream`
  (Torrentio, Comet, MediaFusion), extender esa búsqueda automática a capítulos de series y cambiar esas fuentes de
  `pending` a `ready`. Se declina por la misma razón que en v2.3–v2.4: esos add-ons agregan contenido sin licencia.
  Tampoco se hizo la migración sobre `var\rascal.db`.
- **Extracción de subtítulos de torrents:** no existe ese código y no se añadió. Todo `.srt` que entra por subida,
  biblioteca local o proxy ya pasa por el conversor.
- **Sin tocar:** el enganche de `addon_streams` en `/movie/{slug}`, el atajo que salta el 2FA en `/login` y los
  cambios en `stremio_addon.py`. Siguen como estaban en tu copia.

## Verificación

**Ejecutado aquí:**
- `tests/test_v25_subtitulos.py`: 8 pruebas puras en verde (BOM simple y doble, CRLF, marcas de tiempo tolerantes,
  texto con horas que no se toca, etiquetas ASS, Windows-1252, `.vtt` con comas, contenido no válido).
- Batería completa sobre v2.4 con el conversor nuevo: 286 pruebas en verde. Los únicos fallos son los mismos 3 que
  ya había, todos ajenos a subtítulos:
  - `test_private_destination_is_blocked_before_any_request`: hueco real, de impacto bajo. Con `resolve=False`,
    `assert_public_host` no revisa las IPs privadas escritas directamente en la URL. Sigue pendiente.
  - `test_browse_decade_genre_exclusion_and_availability`: error de la prueba (objeto recogido como basura).
  - `test_local_stream_answers_206_with_range`: bloqueo de SQLite. Tu copia ya trae la corrección de la prueba.
- Navegador Chromium real con la plantilla `player.html`, Video.js 8.10.0 y vídeo VP9 de prueba. 6 escenarios en
  verde y sin errores de JavaScript:
  1. pistas en inglés, Latino y de add-on: se muestra Latino, y sólo esa;
  2. sólo la pista del add-on (`spa`), que llega después: se activa y sus tiempos son correctos;
  3. sólo inglés: no se activa nada;
  4. el usuario elige «Desactivados» y después llega otra pista en español: sigue desactivado;
  5. remux con «Ir a 0:30»: la pista sigue y el texto del segundo 30 aparece al inicio del corte;
  6. remux que arranca en el segundo 30: igual que el anterior, sin pulsar nada.
- Control con el `player.html` anterior: en el escenario 1 no se activa ninguna pista, y en remux, tras «Ir a», el
  reproductor se queda sin pistas.
- `ast.parse` de los `.py` tocados. El reproductor conserva el mismo número de `$`, así que `string.Template`
  (`safe_substitute`) no se ve afectado.
- El parche aplica limpio sobre los originales y reproduce los archivos byte a byte.

**No ejecutado aquí:**
- La aplicación en tu Windows (Conda `rascal_cinema`, Python 3.11).
- Remux real con `ffmpeg.exe` y una fuente de catálogo: la sincronía se probó sirviendo cortes del vídeo de prueba.
- Safari: allí Video.js usa pistas nativas. La lógica es la misma, pero no se probó.

Para verificar en tu máquina:

```bat
conda activate rascal_cinema
cd C:\Users\emman\Downloads\rascal-cinema-v2-feat-tmdb-player-profiles
pytest tests\test_v25_subtitulos.py -q
pytest -q
```

## Pendientes, por orden de importancia

1. Mostrar los archivos de biblioteca en la ficha (hoy sólo se alcanzan por `/stream/local/{file_id}`).
2. Remux para MKV y AVI en bibliotecas locales.
3. Revisar las IPs privadas escritas directamente en `assert_public_host`, aunque `resolve=False`, y corregir las dos pruebas defectuosas.
4. Subtítulos de add-ons para capítulos (temporada y episodio en la consulta).
5. Sustituir el atajo del 2FA por un ajuste explícito en `.env`, o arreglar el envío de correo.
6. Estado del enriquecimiento compartido entre workers; proxy de subtítulos con caché.
