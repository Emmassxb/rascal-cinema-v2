"""Subtítulos: conversión a WebVTT, guardado seguro y listado por película.

Los archivos viven en ``<data_dir>/subtitles/<movie_id>/<Etiqueta>.vtt`` (películas) y en
``<data_dir>/subtitles/episodes/<episode_id>/`` (capítulos). El navegador los consume a través
de ``/subtitles/<movie_id>/<archivo>`` y ``/subtitles/episode/<episode_id>/<archivo>``, así que el nombre se sanea aquí
para que nunca contenga separadores de ruta ni caracteres raros.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote

MAX_SUBTITLE_BYTES = 2 * 1024 * 1024
# Marca de tiempo SRT/VTT tolerante: horas de 1-2 dígitos u omitidas, coma o punto, 1-3 decimales.
_TIMESTAMP_RE = re.compile(r"(?<![\d:])(?:(\d{1,2}):)?(\d{1,2}):(\d{2})[,.](\d{1,3})(?![\d])")
# Etiquetas de estilo ASS que algunos .srt arrastran ({\an8}, {\i1}…): el navegador las mostraría como texto.
_ASS_TAG_RE = re.compile(r"\{\\[^}]*\}")
# \w es Unicode: conserva "ñ" y acentos. Lo que no sea letra/dígito/_/- (separadores, comillas,
# dos puntos...) se sustituye, así que nunca aparecen rutas en el nombre.
_LABEL_SAFE_RE = re.compile(r"[^\w-]+")

# Idioma BCP-47 aproximado a partir de la etiqueta libre (sólo para el atributo ``srclang``).
_LANG_HINTS: tuple[tuple[str, str], ...] = (
    ("latino", "es"), ("español", "es"), ("espanol", "es"), ("spanish", "es"), ("castellano", "es"),
    ("inglés", "en"), ("ingles", "en"), ("english", "en"),
    ("japonés", "ja"), ("japones", "ja"), ("japanese", "ja"),
    ("coreano", "ko"), ("korean", "ko"),
    ("francés", "fr"), ("frances", "fr"), ("french", "fr"),
    ("portugués", "pt"), ("portugues", "pt"), ("portuguese", "pt"),
)


class SubtitleError(ValueError):
    """Archivo de subtítulos no aceptable (vacío, demasiado grande, sin marcas de tiempo)."""


def decode_text(raw: bytes) -> str:
    """UTF-8 (con o sin BOM); si falla, Windows-1252, que es lo habitual en subtítulos en español."""
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _fix_timestamp(match: re.Match[str]) -> str:
    hours, minutes, seconds, millis = match.groups()
    return f"{int(hours or 0):02d}:{int(minutes):02d}:{seconds}.{millis.ljust(3, '0')}"


def to_webvtt(text: str) -> str:
    """Convierte SRT o VTT a WebVTT válido en UTF-8: sin BOM, cabecera ``WEBVTT`` y punto decimal."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = text.lstrip("\ufeff \t\n").replace("\ufeff", "")
    if "-->" not in text:
        raise SubtitleError("El archivo no contiene marcas de tiempo (-->): ¿es un .srt o .vtt válido?")
    lines = []
    for line in text.split("\n"):
        if "-->" in line:
            line = _TIMESTAMP_RE.sub(_fix_timestamp, line)
        else:
            line = _ASS_TAG_RE.sub("", line)
        lines.append(line.rstrip())
    body = "\n".join(lines).strip()
    if body.startswith("WEBVTT"):
        return body + "\n"
    return "WEBVTT\n\n" + body + "\n"


def webvtt_bytes(raw: bytes) -> bytes:
    """Bytes listos para servir como ``text/vtt; charset=utf-8``: siempre UTF-8 sin BOM.

    Normaliza también archivos guardados antes de esta versión. Si el contenido no tiene marcas
    de tiempo se devuelve tal cual (sin BOM): el navegador lo ignorará igual que antes.
    """
    try:
        return to_webvtt(decode_text(raw)).encode("utf-8")
    except SubtitleError:
        return raw[3:] if raw.startswith(b"\xef\xbb\xbf") else raw


def safe_label(label: str | None, fallback: str = "subtitulo") -> str:
    """Etiqueta apta para nombre de archivo: letras (también acentuadas), dígitos, ``_`` y ``-``."""
    cleaned = _LABEL_SAFE_RE.sub("_", (label or "").strip()).strip("_")
    return cleaned[:60] or fallback


def srclang_for(label: str) -> str:
    lowered = label.lower().replace("_", " ")
    for hint, code in _LANG_HINTS:
        if hint in lowered:
            return code
    return "und"


def episode_folder(base_dir: Path, episode_id: int) -> Path:
    """Carpeta de los subtítulos de un capítulo: ``<base>/episodes/<episode_id>/``."""
    return Path(base_dir) / "episodes" / str(int(episode_id))


def save_subtitle_in(folder: Path, raw: bytes, label: str) -> str:
    """Valida, convierte a WebVTT y guarda en ``folder``. Devuelve el nombre de archivo."""
    if not raw:
        raise SubtitleError("El archivo de subtítulos está vacío.")
    if len(raw) > MAX_SUBTITLE_BYTES:
        raise SubtitleError("El subtítulo supera el máximo de 2 MB.")
    vtt = to_webvtt(decode_text(raw))
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{safe_label(label)}.vtt"
    (folder / name).write_text(vtt, encoding="utf-8", newline="\n")
    return name


def list_subtitles_in(folder: Path, url_base: str) -> list[dict[str, object]]:
    """Pistas de ``folder`` en orden alfabético estable; ``url_base`` sin barra final."""
    if not folder.is_dir():
        return []
    tracks: list[dict[str, object]] = []
    for index, path in enumerate(sorted(folder.glob("*.vtt"))):
        label = path.stem.replace("_", " ")
        tracks.append(
            {
                "filename": path.name,
                "label": label,
                "srclang": srclang_for(label),
                "url": f"{url_base}/{quote(path.name)}",
                "default": index == 0,
            }
        )
    return tracks


def save_subtitle(base_dir: Path, movie_id: int, raw: bytes, label: str) -> str:
    """Guarda el subtítulo de una película y devuelve el nombre de archivo resultante."""
    return save_subtitle_in(Path(base_dir) / str(int(movie_id)), raw, label)


def list_subtitles(base_dir: Path, movie_id: int, url_prefix: str = "/subtitles") -> list[dict[str, object]]:
    """Pistas disponibles para una película, en orden alfabético estable."""
    return list_subtitles_in(Path(base_dir) / str(int(movie_id)), f"{url_prefix}/{int(movie_id)}")
