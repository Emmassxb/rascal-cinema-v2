"""Borrado seguro de películas y series.

Orden, pensado para no dejar huérfanos:
1. **Disco primero.** Cada fuente torrent se detiene y se borra su carpeta con la misma validación de
   rutas que la purga. Si un archivo no se puede liberar, se aborta ANTES de tocar la base de datos.
2. **Subtítulos en disco** de la ficha y de sus capítulos, sólo dentro de ``<data>/subtitles``.
3. **Base de datos**, con las dependencias antes que la ficha (las cascadas de SQLite sólo actúan con
   claves foráneas activas; aquí se borra explícitamente para no depender de ello).
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from rascal.config import Settings
from rascal.data.enums import Role
from rascal.data.models import (
    Episode,
    FavoriteMovie,
    MediaSource,
    Movie,
    MovieCredit,
    MovieTechSpecs,
    Review,
    ReviewVote,
    Season,
    WatchLink,
    WatchlistEntry,
    movie_companies,
    movie_genres,
)
from rascal.media.subtitles import episode_folder
from rascal.streaming.downloads import PurgeError, purge_local_download


class DeletionError(RuntimeError):
    """El disco no se pudo liberar: no se ha borrado nada de la base de datos."""


@dataclass(frozen=True)
class DeletionResult:
    sources: int
    episodes: int
    subtitle_dirs: int


def can_delete_title(session: Session, principal: Any, movie: Movie) -> bool:
    """ADMIN: cualquier ficha. PARTNER: sus fichas, o las que no tengan fuentes añadidas por otros."""
    if principal.role is Role.ADMIN:
        return True
    if principal.role is not Role.PARTNER:
        return False
    if movie.owner_id == principal.user_id:
        return True
    foreign = session.scalar(
        select(MediaSource.id)
        .where(MediaSource.movie_id == movie.id, MediaSource.added_by_id.is_not(None),
               MediaSource.added_by_id != principal.user_id)
        .limit(1)
    )
    return foreign is None


def _remove_inside(root: Path, folder: Path) -> bool:
    """Borra ``folder`` sólo si queda dentro de ``root`` y nunca la propia raíz."""
    root_resolved = root.resolve()
    target = folder.resolve()
    if target == root_resolved or root_resolved not in target.parents or not target.exists():
        return False
    shutil.rmtree(target, ignore_errors=True)
    return not target.exists()


def delete_title(session: Session, movie: Movie, *, settings: Settings, engine: Any | None = None) -> DeletionResult:
    sources = list(session.scalars(select(MediaSource).where(MediaSource.movie_id == movie.id)))
    episode_ids = list(session.scalars(
        select(Episode.id).join(Season, Season.id == Episode.season_id).where(Season.series_id == movie.id)
    ))

    # 1) Disco: un fallo aquí aborta sin tocar la base de datos.
    for source in sources:
        if source.info_hash:
            try:
                purge_local_download(engine=engine, settings=settings, source_id=source.id, info_hash=source.info_hash)
            except PurgeError as exc:
                raise DeletionError(f"No se pudo liberar el disco de «{source.label}»: {exc}") from exc

    # 2) Subtítulos de la ficha y de sus capítulos (dentro de <data>/subtitles).
    base = settings.data_dir / "subtitles"
    folders = [base / str(movie.id), *(episode_folder(base, eid) for eid in episode_ids)]
    subtitle_dirs = sum(1 for folder in folders if _remove_inside(base, folder))

    # 3) Base de datos: dependencias primero.
    review_ids = select(Review.id).where(Review.movie_id == movie.id)
    session.execute(delete(ReviewVote).where(ReviewVote.review_id.in_(review_ids)))
    session.execute(delete(Review).where(Review.movie_id == movie.id))
    session.execute(delete(WatchlistEntry).where(WatchlistEntry.movie_id == movie.id))
    session.execute(delete(FavoriteMovie).where(FavoriteMovie.movie_id == movie.id))
    session.execute(delete(WatchLink).where(WatchLink.movie_id == movie.id))
    session.execute(delete(MovieCredit).where(MovieCredit.movie_id == movie.id))
    session.execute(delete(MovieTechSpecs).where(MovieTechSpecs.movie_id == movie.id))
    session.execute(delete(movie_genres).where(movie_genres.c.movie_id == movie.id))
    session.execute(delete(movie_companies).where(movie_companies.c.movie_id == movie.id))
    session.execute(delete(MediaSource).where(MediaSource.movie_id == movie.id))
    session.execute(delete(Episode).where(Episode.season_id.in_(select(Season.id).where(Season.series_id == movie.id))))
    session.execute(delete(Season).where(Season.series_id == movie.id))
    session.execute(delete(Movie).where(Movie.id == movie.id))
    session.flush()
    return DeletionResult(sources=len(sources), episodes=len(episode_ids), subtitle_dirs=subtitle_dirs)
