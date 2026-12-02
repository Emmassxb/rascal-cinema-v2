"""Búsqueda normalizada: claves sin acentos en movies + índices

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-26

* ``movies.search_title`` y ``movies.search_original``: título y título original en forma de búsqueda
  (minúsculas, sin acentos ni puntuación). Permiten encontrar "elie" → "Amélie" sin funciones SQL
  específicas de cada motor.
* Backfill por lotes con paginación por clave: nunca se carga el catálogo completo en memoria.
  Usa la misma función ``fold`` que la aplicación, así las filas antiguas y las nuevas coinciden.
* Índices sobre ambas claves para búsquedas por prefijo (rango) y para el filtro previo de sugerencias.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from rascal.domain.search_text import search_keys

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BATCH = 500


def upgrade() -> None:
    # ADD COLUMN directo (sin batch): SQLite lo hace sin reconstruir la tabla, así que las claves
    # foráneas de reseñas, watchlist y fuentes no se tocan (ver el riesgo descrito en la 0003).
    op.add_column("movies", sa.Column("search_title", sa.String(length=300), nullable=False, server_default=""))
    op.add_column("movies", sa.Column("search_original", sa.String(length=300), nullable=False, server_default=""))

    bind = op.get_bind()
    select_batch = sa.text(
        "SELECT id, title, original_title FROM movies WHERE id > :last ORDER BY id LIMIT :limit"
    )
    update = sa.text("UPDATE movies SET search_title = :st, search_original = :so WHERE id = :id")
    last = 0
    while True:
        rows = bind.execute(select_batch, {"last": last, "limit": BATCH}).all()
        if not rows:
            break
        for movie_id, title, original in rows:
            st, so = search_keys(title, original)
            bind.execute(update, {"st": st, "so": so, "id": movie_id})
        last = rows[-1][0]

    op.create_index("ix_movies_search_title", "movies", ["search_title"], unique=False)
    op.create_index("ix_movies_search_original", "movies", ["search_original"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_movies_search_original", table_name="movies")
    op.drop_index("ix_movies_search_title", table_name="movies")
    op.drop_column("movies", "search_original")  # DROP COLUMN nativo (SQLite ≥ 3.35), sin reconstruir
    op.drop_column("movies", "search_title")
