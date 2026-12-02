"""Bibliotecas locales (escáner) y retirada de file_idx

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-01

* ``media_libraries`` y ``library_files``: CREATE TABLE directo.
* Se elimina ``media_sources.file_idx`` (añadida en la 0005): duplicaba ``file_index`` y ningún código la usaba.
  DROP COLUMN nativo de SQLite (≥ 3.35), sin reconstruir la tabla.

Desviación respecto al borrador: los archivos locales NO se añaden a ``media_sources`` (ver el docstring del modelo).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "media_libraries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("folder_path", sa.String(length=1000), nullable=False),
        sa.Column("library_type", sa.String(length=10), nullable=False),
        sa.Column("auto_import_tmdb", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("default_rights_statement", sa.String(length=500), nullable=True),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_scanned_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_media_libraries")),
    )
    op.create_table(
        "library_files",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("library_id", sa.Integer(), nullable=False),
        sa.Column("movie_id", sa.Integer(), nullable=True),
        sa.Column("relative_path", sa.String(length=1000), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("quality", sa.String(length=20), nullable=True),
        sa.Column("audio_language", sa.String(length=40), nullable=True),
        sa.Column("season_number", sa.Integer(), nullable=True),
        sa.Column("episode_number", sa.Integer(), nullable=True),
        sa.Column("match_status", sa.String(length=20), nullable=False, server_default="unmatched"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["library_id"], ["media_libraries.id"],
                                name=op.f("fk_library_files_library_id_media_libraries"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["movie_id"], ["movies.id"],
                                name=op.f("fk_library_files_movie_id_movies"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_library_files")),
        sa.UniqueConstraint("library_id", "relative_path", name="uq_library_files_library_path"),
    )
    op.create_index("ix_library_files_library_id", "library_files", ["library_id"], unique=False)
    op.create_index("ix_library_files_movie_id", "library_files", ["movie_id"], unique=False)
    op.drop_column("media_sources", "file_idx")


def downgrade() -> None:
    op.add_column("media_sources", sa.Column("file_idx", sa.Integer(), nullable=True))
    op.drop_index("ix_library_files_movie_id", table_name="library_files")
    op.drop_index("ix_library_files_library_id", table_name="library_files")
    op.drop_table("library_files")
    op.drop_table("media_libraries")
