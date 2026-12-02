"""Add-ons con protocolo Stremio (subtítulos) y file_idx en fuentes

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-27

* ``stremio_addons``: add-ons registrados por la URL de su ``manifest.json``.
* ``media_sources.file_idx``: índice de archivo dentro de una fuente multi-archivo. Se reserva para
  fuentes con varios archivos; hoy no lo usa ninguna consulta.

Sin ``batch_alter_table``: ADD COLUMN y CREATE TABLE directos, para no reconstruir ``media_sources`` ni ``movies``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "stremio_addons",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("manifest_url", sa.String(length=1000), nullable=False),
        sa.Column("base_url", sa.String(length=1000), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column("resources_json", sa.Text(), nullable=False),
        sa.Column("types_json", sa.Text(), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stremio_addons")),
        sa.UniqueConstraint("manifest_url", name="uq_stremio_addons_manifest_url"),
    )
    op.add_column("media_sources", sa.Column("file_idx", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("media_sources", "file_idx")
    op.drop_table("stremio_addons")
