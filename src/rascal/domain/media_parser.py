"""Parser de nombres de archivo estilo Jellyfin/Kodi (sin dependencias: se prueba en cualquier entorno).

Ejemplos:
    "El viaje de Chihiro (2001) 1080p Latino.mkv"      → título, año 2001, 1080p, "Español Latino"
    "Serie.S01E02.720p.Castellano.mp4"                 → temporada 1, episodio 2, 720p, "Castellano"
    "Temporada 02/Episodio 05.mkv" (carpeta)           → temporada 2 por la carpeta
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

VIDEO_EXTENSIONS = frozenset({".mp4", ".mkv", ".webm", ".mov", ".avi"})
SUBTITLE_EXTENSIONS = frozenset({".srt", ".vtt"})
STRM_EXTENSION = ".strm"  # reconocido sólo para contarlo: no se indexa (ver library_scanner)

_MARKER = re.compile(
    r"[\s._\-\(\[]*(?:"
    r"(?:19|20)\d{2}"
    r"|S\d{1,2}E\d{1,3}"
    r"|\d{1,2}x\d{1,3}"
    r"|2160p|1080p|720p|480p|4k|uhd"
    r"|latino|castellano|ingles|english|japones|japanese|dual|multi"
    r"|bluray|blu-ray|web[- .]?dl|webrip|hdtv|x26[45]|hevc"
    r")(?![a-z0-9])",
    re.IGNORECASE,
)
_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_SXXEXX = re.compile(r"(?<![a-z0-9])S(\d{1,2})E(\d{1,3})(?![a-z0-9])", re.IGNORECASE)
_NXNN = re.compile(r"(?<!\d)(\d{1,2})x(\d{1,3})(?!\d)", re.IGNORECASE)
_EPISODE_WORD = re.compile(r"(?<![a-z])(?:episodio|episode|capitulo|cap|ep)[ ._\-]*(\d{1,3})(?![a-z0-9])", re.IGNORECASE)
_FOLDER_SEASON = re.compile(r"(?:season|temporada|s)[ ._\-]*0*(\d{1,2})(?![a-z0-9])", re.IGNORECASE)
_QUALITY = (
    ("4K", re.compile(r"(?<![a-z0-9])(?:2160p|4k|uhd)(?![a-z0-9])", re.IGNORECASE)),
    ("1080p", re.compile(r"(?<![a-z0-9])1080p(?![a-z0-9])", re.IGNORECASE)),
    ("720p", re.compile(r"(?<![a-z0-9])720p(?![a-z0-9])", re.IGNORECASE)),
    ("480p", re.compile(r"(?<![a-z0-9])480p(?![a-z0-9])", re.IGNORECASE)),
)
_AUDIO = (
    ("Dual", re.compile(r"(?<![a-z])dual(?![a-z])", re.IGNORECASE)),
    ("Español Latino", re.compile(r"(?<![a-z])latino(?![a-z])", re.IGNORECASE)),
    ("Castellano", re.compile(r"(?<![a-z])castellano(?![a-z])", re.IGNORECASE)),
    ("Inglés", re.compile(r"(?<![a-z])(?:ingles|english)(?![a-z])", re.IGNORECASE)),
    ("Japonés", re.compile(r"(?<![a-z])(?:japones|japanese)(?![a-z])", re.IGNORECASE)),
)


@dataclass(frozen=True)
class ParsedFile:
    title: str
    year: int | None
    quality: str | None
    audio_language: str | None
    season: int | None
    episode: int | None

    @property
    def is_series(self) -> bool:
        return self.season is not None and self.episode is not None


def kind_of(filename: str) -> str:
    """'video' | 'subtitle' | 'strm' | 'other'. Los .strm se detectan para informar, no para indexar."""
    suffix = PurePosixPath(filename).suffix.lower()
    if suffix in VIDEO_EXTENSIONS:
        return "video"
    if suffix in SUBTITLE_EXTENSIONS:
        return "subtitle"
    if suffix == STRM_EXTENSION:
        return "strm"
    return "other"


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[._]+", " ", text)).strip(" -")


def parse_filename(relative_path: str, *, folder_season: int | None = None) -> ParsedFile:
    """Extrae título, año, calidad, idioma y temporada/episodio de la ruta relativa de un archivo."""
    name = PurePosixPath(relative_path).stem
    # Sólo cuenta un marcador que aparezca DESPUÉS del inicio: "1917 (2019)" tiene título "1917".
    marker = next((m for m in _MARKER.finditer(name) if m.start() > 0), None)
    raw_title = name[: marker.start()] if marker else name
    title = _clean(raw_title) or _clean(name)

    year_match = _YEAR.search(name[len(raw_title):]) or _YEAR.search(raw_title)
    year = int(year_match.group(1)) if year_match else None

    quality = next((label for label, pattern in _QUALITY if pattern.search(name)), None)
    audio = next((label for label, pattern in _AUDIO if pattern.search(name)), None)

    season = episode = None
    sxxexx = _SXXEXX.search(name)
    nxnn = _NXNN.search(name)
    episode_word = _EPISODE_WORD.search(name)
    if sxxexx:
        season, episode = int(sxxexx.group(1)), int(sxxexx.group(2))
    elif nxnn:
        season, episode = int(nxnn.group(1)), int(nxnn.group(2))
    elif episode_word and folder_season is not None:
        # "Temporada 02/Episodio 05.mkv": la temporada viene de la carpeta, el episodio de la palabra.
        season, episode = folder_season, int(episode_word.group(1))
        title = ""  # el título lo pone la carpeta de la serie, no el nombre del episodio

    return ParsedFile(title=title, year=year, quality=quality, audio_language=audio, season=season, episode=episode)


def season_from_folder(folder_name: str) -> int | None:
    """'Season 01', 'Temporada 2', 'S03' → número de temporada."""
    match = _FOLDER_SEASON.search(folder_name)
    if not match:
        return None
    number = int(match.group(1))
    return number if 0 < number <= 99 else None
