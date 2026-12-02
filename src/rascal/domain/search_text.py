"""Normalización, ranking y similitud para la búsqueda de títulos (sin dependencias externas).

* ``fold``: minúsculas, sin acentos ni puntuación. ``"Amélie"`` → ``"amelie"``,
  ``"Spider-Man: Un nuevo universo"`` → ``"spider man un nuevo universo"``.
* ``search_keys``: las dos claves que se guardan en ``movies.search_title`` y ``search_original``.
* ``candidate_bounds``: el filtro previo que se ejecuta en SQL antes de comparar similitud. Así nunca
  se cargan todos los títulos en memoria, sólo los que comparten prefijo y longitud aproximada.
* ``best_matches``: "¿Quisiste decir…?" con ``difflib.SequenceMatcher`` sobre ese conjunto acotado.
* ``decade_bounds``: convierte ``2020s`` / ``clasicos`` en un rango de años.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from collections.abc import Iterable
from typing import TypeVar

T = TypeVar("T")

_PUNCT = re.compile(r"[^\w\s]")
_SPACES = re.compile(r"\s+")
SIMILARITY_CUTOFF = 0.7
CLASSICS_BEFORE = 1980


def fold(text: str | None) -> str:
    """Forma de búsqueda: NFKD sin marcas combinantes, minúsculas, puntuación → espacio."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _SPACES.sub(" ", _PUNCT.sub(" ", plain.casefold())).strip()


def search_keys(title: str | None, original_title: str | None) -> tuple[str, str]:
    """Claves persistidas. Si no hay título original, la clave original queda vacía (no duplica el título)."""
    return fold(title), fold(original_title)


def candidate_bounds(key: str) -> tuple[str, int, int]:
    """(prefijo, longitud mínima, longitud máxima) para acotar candidatos en SQL.

    El prefijo son los dos primeros caracteres: un typo en la primera letra no se recupera aquí
    (limitación documentada). Con menos de 2 caracteres no hay candidatos."""
    if len(key) < 2:
        return "", 0, 0
    return key[:2], max(1, len(key) - 3), len(key) + 3


def best_matches(key: str, pool: Iterable[tuple[T, str, str]], *, limit: int = 5,
                 cutoff: float = SIMILARITY_CUTOFF) -> list[T]:
    """Elementos de ``pool`` (item, clave_título, clave_original) más parecidos a ``key``.

    Excluye coincidencias exactas: esas ya son resultados de búsqueda, no sugerencias."""
    if not key:
        return []
    scored: list[tuple[float, T]] = []
    for item, title_key, original_key in pool:
        scores = [difflib.SequenceMatcher(None, key, k).ratio() for k in (title_key, original_key) if k]
        if not scores:
            continue
        best = max(scores)
        if cutoff <= best < 1.0:
            scored.append((best, item))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in scored[:limit]]


def decade_bounds(name: str | None) -> tuple[int | None, int | None] | None:
    """``2020s`` → (2020, 2029); ``clasicos`` → (None, 1979); desconocido → None."""
    if not name:
        return None
    value = fold(name).replace(" ", "")
    if value in ("clasicos", "clasico", "classics"):
        return None, CLASSICS_BEFORE - 1
    match = re.fullmatch(r"(\d{4})s", value)
    if match:
        start = int(match.group(1))
        if 1870 <= start <= 2090 and start % 10 == 0:
            return start, start + 9
    return None


AVAILABILITY_CHOICES = ("local", "platforms")


def normalize_availability(value: str | None) -> str | None:
    """Sólo ``local`` (reproducible aquí) o ``platforms`` (plataformas oficiales); cualquier otra cosa es None."""
    return value if value in AVAILABILITY_CHOICES else None
