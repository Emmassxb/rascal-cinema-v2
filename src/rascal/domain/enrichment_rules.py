"""Reglas de enriquecimiento de fichas (sin dependencias externas: se prueba en cualquier entorno).

Principios:
* Sólo se RELLENAN campos vacíos. Nunca se sobrescribe lo que el partner escribió o corrigió.
* Un ritmo de peticiones acotado (1,5–2,5 s por título) para no saturar TMDB ni SQLite.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Mapping
from typing import Any

ENRICHABLE_FIELDS: tuple[str, ...] = (
    "original_title",
    "release_year",
    "runtime_min",
    "tagline",
    "synopsis",
    "poster_path",
    "backdrop_path",
    "imdb_id",
)
MIN_PAUSE_S = 1.5
MAX_PAUSE_S = 2.5


def _is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def merge_missing(current: Mapping[str, Any], incoming: Mapping[str, Any],
                  fields: tuple[str, ...] = ENRICHABLE_FIELDS) -> dict[str, Any]:
    """Devuelve sólo los campos que estaban vacíos en ``current`` y tienen valor en ``incoming``."""
    changes: dict[str, Any] = {}
    for name in fields:
        if _is_empty(current.get(name)) and not _is_empty(incoming.get(name)):
            changes[name] = incoming[name]
    return changes


def missing_fields(current: Mapping[str, Any], fields: tuple[str, ...] = ENRICHABLE_FIELDS) -> list[str]:
    return [name for name in fields if _is_empty(current.get(name))]


class RatePacer:
    """Pausa aleatoria entre títulos. ``sleep`` y ``rng`` se inyectan para probarlo sin esperar."""

    def __init__(self, min_pause: float = MIN_PAUSE_S, max_pause: float = MAX_PAUSE_S, *,
                 sleep: Callable[[float], None] = time.sleep, rng: random.Random | None = None) -> None:
        if min_pause < MIN_PAUSE_S or max_pause > MAX_PAUSE_S or min_pause > max_pause:
            raise ValueError(f"La pausa debe estar entre {MIN_PAUSE_S} y {MAX_PAUSE_S} segundos")
        self.min_pause = min_pause
        self.max_pause = max_pause
        self._sleep = sleep
        self._rng = rng or random.Random()

    def wait(self) -> float:
        pause = self._rng.uniform(self.min_pause, self.max_pause)
        self._sleep(pause)
        return pause
