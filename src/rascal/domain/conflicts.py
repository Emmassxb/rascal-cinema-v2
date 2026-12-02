"""Mensajes de conflicto de identificadores externos (sin dependencias: se prueban en cualquier entorno)."""

from __future__ import annotations


def format_conflict_message(label: str, value: object, title: str, release_year: int | None,
                            movie_id: int, slug: str) -> str:
    """Mensaje que indica exactamente qué ficha ya usa el ID, con enlace por slug para abrirla."""
    year = str(release_year) if release_year else "s/f"
    return f'Ya existe otra ficha con el ID de {label} {value}: "{title}" ({year}) [ID #{movie_id} · /movie/{slug}]'
