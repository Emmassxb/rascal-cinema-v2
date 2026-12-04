# Rascal Cinema (v2.5)

Plataforma web local en Python para gestion de peliculas y series, perfiles, reproduccion multimedia con soporte para enlaces directos/HLS y torrents, sincronizacion de addons y descargas locales administradas.

## Novedades de la v2.5

- **Compatibilidad de codecs y flujos HLS/directos:** Soporte en `FFmpeg` para enlaces externos/HLS (incluyendo segmentos sin extension `.ts` con `-extension_picky 0`, cabeceras HTTP y `-bsf:a aac_adtstoasc`), modo `transcode` (`H.264` + `AAC`) para codecs no nativos (`HEVC`/`x265`, `10-bit`, `Xvid`) y selector de compatibilidad en el reproductor.
- **Actualizacion y sincronizacion de addons:** Consulta de fuentes sin quedar bloqueado en resultados previos, refresco manual desde la ficha (`/movie/<slug>?refresh=1`) y sincronizacion automatica o manual de catalogos (`/partner/addons/sync-catalogs`).
- **Descargas locales y desecho de archivos:** Descarga en segundo plano desde cualquier fuente (`Guardar local`) hacia tu carpeta local (`library_roots` o `var/downloads`), registro automatico como archivo local para reproduccion posterior y boton **Desechar** para borrar el archivo del disco y liberar espacio.

## Requisitos previos

- **Python 3.11+** (gestionado de preferencia con Conda).
- **FFmpeg** instalado y disponible en el entorno/PATH.
- **Git** para clonar y cambiar de rama.

## Instalacion y arranque desde cero

### 1. Clonar el repositorio y cambiar a la rama `feat/v2.5`

```cmd
git clone <URL_DEL_REPOSITORIO> rascal-cinema
cd rascal-cinema
git checkout feat/v2.5
```

### 2. Crear y activar el entorno Conda

```cmd
conda create -n rascal_cinema python=3.11 -y
conda activate rascal_cinema
```

### 3. Instalar dependencias y `FFmpeg`

```cmd
pip install --upgrade pip
pip install -e .
conda install -c conda-forge ffmpeg -y
ffmpeg -version
```

### 4. Configurar variables de entorno

Si el repositorio incluye `.env.example`, copialo a `.env` antes de iniciar:

```cmd
if exist .env.example copy .env.example .env
```

### 5. Ejecutar pruebas y levantar el servidor

```cmd
pytest tests\test_v25_subtitulos.py
python launcher.py
```

Abre la direccion local del servicio (por defecto `http://127.0.0.1:8001` o la configurada en tu entorno) en el navegador, inicia sesion o crea tu usuario inicial y configura tus addons en `/partner`.
