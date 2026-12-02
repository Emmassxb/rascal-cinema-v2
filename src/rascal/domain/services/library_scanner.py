"""Escáner de bibliotecas locales: indexa vídeos de carpetas registradas y empareja con el catálogo.

Qué hace:
* Recorre la carpeta de la biblioteca (sin seguir enlaces simbólicos a otras carpetas).
* Indexa vídeos (.mp4, .mkv, .webm, .mov, .avi) como ``library_files``, con título, año, calidad, idioma
  y temporada/episodio parseados del nombre.
* Empareja con ``movies`` por ``search_title``/``search_original`` y año (±1). Sin coincidencia única,
  queda ``unmatched`` y no se inventa una ficha.
* Importa subtítulos vecinos (.srt/.vtt con el mismo nombre base, o en ``Subs/``) como WebVTT de la ficha.

Qué NO hace, a propósito:
* No indexa archivos ``.strm``. Un ``.strm`` es un enlace remoto; indexarlos automáticamente convierte la
  biblioteca en un catálogo de enlaces de terceros sin verificar. Se cuentan para informar.
* No crea fichas nuevas desde TMDB: Rascal no tiene búsqueda por título en TMDB (sólo importación por ID).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from rascal.config import Settings
from rascal.data.enums import MediaType
from rascal.data.models import LibraryFile, MediaLibrary, Movie, utcnow
from rascal.domain.media_parser import SUBTITLE_EXTENSIONS, kind_of, parse_filename, season_from_folder
from rascal.domain.search_text import fold
from rascal.media.library_paths import UnsafePath, resolve_inside, validate_library_root
from rascal.media.subtitles import SubtitleError, decode_text, save_subtitle, to_webvtt

SIDECAR_LABELS = {"es": "Español", "esp": "Español", "spa": "Español", "lat": "Español Latino", "latino": "Español Latino",
                  "en": "Inglés", "eng": "Inglés", "ja": "Japonés", "jpn": "Japonés"}


@dataclass
class ScanSummary:
    scanned_files: int = 0
    videos: int = 0
    indexed: int = 0
    matched: int = 0
    unmatched: int = 0
    subtitles_imported: int = 0
    strm_skipped: int = 0
    errors: list[str] = field(default_factory=list)


def _library_media_type(library: MediaLibrary) -> MediaType | None:
    return {"movie": MediaType.MOVIE, "series": MediaType.SERIES}.get(library.library_type)


def match_movie(session: Session, library: MediaLibrary, title: str, year: int | None) -> Movie | None:
    """Coincidencia única por título normalizado (localizado u original) y año ±1. Ambigua → None."""
    key = fold(title)
    if not key:
        return None
    stmt = select(Movie.id, Movie.popularity).where(
        Movie.is_published.is_(True),
        or_(Movie.search_title == key, Movie.search_original == key),
    )
    media_type = _library_media_type(library)
    if media_type is not None:
        stmt = stmt.where(Movie.media_type == media_type)
    if year:
        stmt = stmt.where(or_(Movie.release_year.is_(None), func.abs(Movie.release_year - year) <= 1))
    rows = session.execute(stmt.order_by(Movie.popularity.desc()).limit(2)).all()
    if not rows:
        return None
    if len(rows) > 1 and year is None:
        return None  # varios títulos con el mismo nombre y sin año que desempate: no se adivina
    return session.get(Movie, rows[0][0])


def _sidecar_label(video_stem: str, sub_stem: str) -> str:
    suffix = sub_stem[len(video_stem):].strip("._- ").lower()
    return SIDECAR_LABELS.get(suffix, suffix.title() if suffix else "Subtítulo")


def import_sidecars(session: Session, root: Path, video: Path, movie_id: int, settings: Settings,
                    summary: ScanSummary) -> int:
    base = settings.data_dir / "subtitles"
    imported = 0
    folders = [video.parent, video.parent / "Subs"]
    for folder in folders:
        if not folder.is_dir():
            continue
        for sub in sorted(folder.iterdir()):
            if not (sub.is_file() and sub.suffix.lower() in SUBTITLE_EXTENSIONS):
                continue
            if not (sub.stem == video.stem or sub.stem.startswith(video.stem + ".")):
                continue
            try:
                real = resolve_inside(root, sub.relative_to(root).as_posix())
                raw = real.read_bytes()
                save_subtitle(base, movie_id, raw, _sidecar_label(video.stem, sub.stem))
                imported += 1
            except (UnsafePath, SubtitleError, OSError, ValueError) as exc:
                summary.errors.append(f"{sub.name}: {exc}")
    return imported


def scan_library(session: Session, library: MediaLibrary, settings: Settings) -> ScanSummary:
    root = validate_library_root(library.folder_path)
    summary = ScanSummary()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for filename in sorted(filenames):
            full = Path(dirpath) / filename
            rel = full.relative_to(root).as_posix()
            kind = kind_of(filename)
            summary.scanned_files += 1
            if kind == "strm":
                summary.strm_skipped += 1
                continue
            if kind != "video":
                continue
            summary.videos += 1
            exists = session.scalar(select(LibraryFile.id).where(
                LibraryFile.library_id == library.id, LibraryFile.relative_path == rel))
            if exists is not None:
                continue  # idempotente: volver a escanear no duplica
            try:
                real = resolve_inside(root, rel)  # un enlace simbólico que sale de la carpeta se rechaza
            except UnsafePath as exc:
                summary.errors.append(f"{rel}: {exc}")
                continue
            parts = rel.split("/")
            folder_season = season_from_folder(parts[-2]) if len(parts) > 1 else None
            parsed = parse_filename(rel, folder_season=folder_season)
            title = parsed.title or (parts[0] if len(parts) > 1 else "")  # en series, el título es la carpeta
            movie = match_movie(session, library, title, parsed.year)
            session.add(LibraryFile(
                library_id=library.id,
                movie_id=movie.id if movie else None,
                relative_path=rel,
                size_bytes=real.stat().st_size,
                quality=parsed.quality,
                audio_language=parsed.audio_language,
                season_number=parsed.season,
                episode_number=parsed.episode,
                match_status="matched" if movie else "unmatched",
                created_at=utcnow(),
            ))
            session.flush()
            summary.indexed += 1
            if movie:
                summary.matched += 1
                summary.subtitles_imported += import_sidecars(session, root, full, movie.id, settings, summary)
            else:
                summary.unmatched += 1
    library.last_scanned_at = utcnow()
    session.flush()
    return summary
