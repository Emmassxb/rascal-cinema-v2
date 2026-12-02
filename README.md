# Rascal Does Not Dream of Cinema · v2

Plataforma de reseñas y analítica de cine estilo Letterboxd con streaming P2P secuencial.
Arquitectura por capas (datos → negocio → servicios), RBAC (Admin / Partner / User) y un
microservicio de streaming independiente basado en libtorrent + FastAPI.

**Documentación:** [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) (arquitectura, proveedores, streaming, RBAC) ·
[`docs/BASE_DE_DATOS.md`](docs/BASE_DE_DATOS.md) (ubicación, respaldos, índices, benchmark 86 000 títulos) ·
[`docs/DEPLOY_LINUX.md`](docs/DEPLOY_LINUX.md) (systemd, Nginx + HTTPS, UFW, privacidad) ·
DDL PostgreSQL: [`docs/schema.sql`](docs/schema.sql).

## Arranque rápido

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt                         # + ffmpeg/ffprobe en el PATH
cp .env.example .env                                    # edita RASCAL_SECRET_KEY y RASCAL_SERVICE_KEY
alembic upgrade head
python scripts/seed_demo.py --password "elige-una-clave-1"   # o scripts/create_user.py / migrate_from_mongo.py
python launcher.py                                      # o: python scripts/serve.py (RASCAL_HOST/RASCAL_PORT)
```

Pruebas: `pip install -r requirements-dev.txt && pytest` (218 pruebas, incluida una descarga
BitTorrent real en loopback con streaming por Range, probe y remux). Prueba del reproductor en un
navegador real (opcional): `tests/e2e/player_e2e.py`.

## Estado

| Capa | Estado |
|---|---|
| Datos (ORM normalizado, repositorios, Alembic, migración Mongo) | ✅ |
| Negocio (métricas, analítica, estrellas, formularios Pydantic, servicios RBAC) | ✅ |
| Ingesta P2P (.torrent v1/v2/híbrido, magnet) | ✅ |
| Microservicio de streaming (libtorrent, Range/206, probe, remux, Video.js) | ✅ |
| UI web FastAPI + Jinja2 (`rascal/web.py`, `rascal/webui/`) | ✅ |
| Proveedores estilo Stremio, series, "Dónde ver", fuentes directas/HLS | ✅ v2.2 |

> Seguridad: el código anterior contenía credenciales en claro (Gmail, MongoDB Atlas, TMDB).
> Rótalas aunque migres a esta versión.

## Novedades v2.4

- **Subtítulos de add-ons en el reproductor.** Se cargan como pistas nativas de Video.js (botón CC) a través de `GET /api/subtitles/proxy`. Sólo acepta URLs cuyo origen coincida exactamente con un add-on registrado y activo, y convierte `.srt` a WebVTT al vuelo.
- **Bibliotecas locales.** Registra carpetas (sólo administrador) y escanéalas desde el panel o con `python scripts/scan_libraries.py`. Se indexan vídeos y se emparejan con el catálogo por título y año. Se importan los subtítulos vecinos (`.srt`/`.vtt`). Los archivos se sirven con `GET /stream/local/{file_id}` y soporte de `206 Partial Content`.
- **Enriquecimiento TMDB en segundo plano** desde el panel, con barra de progreso, registro en vivo y parada limpia. Sigue usando la pausa de 1,5–2,5 s por título, y no permite dos ejecuciones a la vez.

```bash
alembic upgrade head   # 0006: media_libraries, library_files; retira media_sources.file_idx (duplicaba file_index)
```

### Fuera de alcance

No se consultan ni reproducen recursos `stream` de add-ons, ni indexadores tipo Torznab, ni enlaces de torrent. El escáner **no indexa archivos `.strm`**: son enlaces remotos sin verificar. Tampoco crea fichas nuevas desde TMDB, porque Rascal todavía no tiene búsqueda por título en TMDB.

## Novedades v2.3.2

- **Add-ons con el protocolo de Stremio (sólo subtítulos).** Registra un add-on por la URL de su `manifest.json` desde el Panel. Rascal valida el manifiesto, bloquea destinos privados (anti-SSRF), limita tiempo y tamaño, cachea 20 minutos y consulta **subtítulos** bajo demanda desde la ficha. **No** consulta recursos `stream` ni reproduce enlaces de terceros (ver «Fuera de alcance»).
- **Borrado seguro de películas y series** (`POST /partner/movie/{id}/delete`, con confirmación). Primero libera el disco (fuentes torrent y subtítulos), después borra la base de datos. Si el disco no se puede liberar, no se toca la base de datos.
- **Diagnóstico de conflictos de IMDb y TMDB**: el error indica el título, el año, el ID y la ficha que ya usa el identificador, con un enlace «Ver ficha en conflicto».

```bash
alembic upgrade head   # 0005: tabla stremio_addons y media_sources.file_idx (ADD directo, sin reconstruir tablas)
```

### Fuera de alcance

Rascal no consulta ni reproduce el recurso `stream` de ningún add-on. Ese recurso devuelve enlaces de torrent (`infoHash`) o de
reproducción de origen no verificado, y los add-ons que los sirven son, en la práctica, buscadores de contenido sin licencia.
El código lo bloquea en un único punto (`guard_resource`), aunque el manifiesto lo declare.

## Novedades v2.3

- **Búsqueda sin acentos y bilingüe**: `elie` encuentra *Amélie* y `poulain` encuentra la misma ficha por su título original.
  Resultados ordenados por relevancia: coincidencia exacta, luego título que empieza por la búsqueda, luego título original, luego contiene.
- **Autocompletado** en la barra superior (`GET /api/search/suggest?q=...`): hasta 8 títulos con id, slug, título original, año, tipo y póster.
- **«¿Quisiste decir…?»** cuando una búsqueda no encuentra nada (`Incepcion` → *Inception*). Sólo compara títulos con el mismo prefijo y longitud aproximada.
- **Catálogo con filtros combinables**: década (`2020s` … `Clásicos`), excluir género, idioma original, país, disponibilidad
  (*reproducible aquí* o *en plataformas oficiales*) y ordenamientos nuevos (A → Z, Z → A, más recientes por estreno).
- **Enriquecimiento desde TMDB** por lotes: rellena sólo campos vacíos (sinopsis, pósters, duración, IMDb) y añade enlaces de «Dónde ver» para la región.
  Pausa de 1,5 a 2,5 s entre títulos, reanudable y con modo simulación.

```bash
python scripts/enrich_catalog.py --dry-run --limit 20    # simula sin escribir
python scripts/enrich_catalog.py --limit 500             # aplica a 500 títulos
```

### Migrar a v2.3

```bash
sqlite3 var/rascal.db ".backup 'var/rascal-antes-0004.db'"   # respaldo (PostgreSQL: pg_dump -Fc)
alembic upgrade head        # 0004: claves de búsqueda normalizadas + índices (rellena los títulos existentes por lotes)
```

La migración sólo añade columnas e índices: no recrea la tabla `movies`, así que reseñas, watchlist y fuentes no se tocan.

### Fuera de alcance

No hay integración con add-ons de torrents tipo Torrentio/Stremio, ni búsqueda o guardado automático de torrents o enlaces
de reproducción para el catálogo. Las fuentes de vídeo sólo las registra un partner con derechos sobre ellas (`rights_statement`).

## Novedades v2.2

- **Proveedores internos estilo Stremio** (`src/rascal/providers/`): metadatos (TMDB/manual), "Dónde ver",
  fuentes (P2P, URL directa, HLS) y subtítulos detrás de contratos comunes.
- **Series**: temporadas y capítulos con pestañas y tarjetas en la ficha; importación desde
  `themoviedb.org/tv/{id}` (es-MX, respaldo en-US) que nunca pisa lo editado; fuentes y subtítulos por capítulo.
- **"Dónde ver"**: plataformas oficiales con enlace directo, modalidad y región; sugerencias de TMDB para MX.
- **Enlaces directos y HLS**: MP4/WebM/MKV por HTTPS (también Debrid) y `.m3u8`, reproducidos sin libtorrent
  y sólo al pulsar «Reproducir».
- **Reproductor**: idioma de audio y calidad arriba y en la barra de Video.js, pistas de audio internas
  (`audioTracks()`), subtítulos sincronizados con CC, cambio de versión conservando la posición y aviso de
  privacidad P2P.
- **Biografías**: `/person/{slug}` con foto, datos y biografía completa; edición en `/partner/person/{id}` con
  importación de TMDB. Botón «Editar bio» junto a cada integrante.
- **Rendimiento**: agregados desnormalizados, índices compuestos, paginación en todos los listados.
- **Seguridad**: anti-SSRF en URLs, CSRF por Origin/Referer, rate limiting, CSP con nonce, cookies `Secure`,
  HSTS; **corregido un bypass del 2FA** en `/login`. Configuración `RASCAL_HOST`, `RASCAL_PORT`,
  `RASCAL_SECURE_COOKIES`. Despliegue en `deploy/linux/`.

### Migrar a v2.2

```bash
sqlite3 var/rascal.db ".backup 'var/rascal-antes-0003.db'"   # respaldo (PostgreSQL: pg_dump -Fc)
alembic upgrade head        # 0003: series, watch_links, fuentes directas, índices y agregados
```

Si la base tiene usuarios que sólo difieren en mayúsculas (`Ana`/`ana`), la 0003 se detiene y los lista:
la unicidad sin distinguir mayúsculas estaba declarada pero nunca se había aplicado.

## Novedades v2.1

- **Ficha de película con orden fijo:** información → tráiler (desplegable) → reproductor P2P y descargas → calificaciones y reseñas.
- **Inicio manual:** abrir la ficha nunca descarga nada. Pulsa *Iniciar descarga y reproducir* en la versión que quieras.
- **Idioma y calidad** por fuente (`audio_language`, `quality`), visibles y editables desde el panel Partner.
- **Subtítulos** como pistas nativas del reproductor (botón CC). Se convierten de `.srt` a WebVTT automáticamente.
- **Selector de versión** dentro del reproductor para cambiar de calidad o idioma sin salir de la ficha.
- **Eliminar descarga del dispositivo:** para la sesión y borra los archivos de la descarga; el `.torrent` o magnet se conserva.
- **Importación desde TMDB** en el panel Partner (requiere `RASCAL_TMDB_API_KEY`). Todo queda editable.
- **Perfil estilo Letterboxd:** pestañas Perfil, Diario, Watchlist, Favoritas, Seguidores y Seguidos; foto de perfil propia.
- **Ajustes (`/settings`):** perfil, foto, favoritas, contraseña y solicitud para ser Partner.
- **Solicitudes Partner:** los administradores aprueban o rechazan desde el panel.

### Migrar una instalación existente

```bash
alembic upgrade head        # aplica 0002: columnas de fuentes y tabla partner_requests
```

### Ejecutable de Windows

```bash
pip install -r requirements-build.txt
python scripts/build_exe.py          # genera dist/RascalCinema.exe
```

El ejecutable crea `var/` junto a él (base de datos, descargas, subtítulos, fotos) y abre el navegador en `http://localhost:8001/`.
Para desarrollo: `python launcher.py` (con `--install-deps` instala `requirements.txt` si falta algo).
