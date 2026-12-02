"""Enriquecimiento automático de fichas desde TMDB.

Qué hace:
* Rellena **sólo campos vacíos** (sinopsis, póster, fondo, duración, año, IMDb...). Lo que el partner
  escribió nunca se sobrescribe (regla en ``rascal.domain.enrichment_rules``).
* Añade enlaces de "Dónde ver" de TMDB para la región indicada, evitando duplicados por plataforma.
  Son páginas de la región en TMDB; el partner puede reemplazarlas por el enlace directo.

Qué NO hace: no busca ni guarda torrents ni enlaces de reproducción. Las fuentes de vídeo sólo las
registra un partner con derechos sobre ellas (ver ``rights_statement``).

Procesamiento por lotes con paginación por clave (``id > último``): nunca carga el catálogo entero,
confirma cada título por separado (se puede reanudar tras un corte) y espera entre títulos.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from rascal.data.enums import MediaType, OfferType
from rascal.data.models import Movie, WatchLink
from rascal.domain.enrichment_rules import ENRICHABLE_FIELDS, RatePacer, merge_missing
from rascal.integrations.tmdb import TmdbError
from rascal.providers.base import ProviderError


@dataclass
class EnrichOutcome:
    movie_id: int
    filled: list[str] = field(default_factory=list)
    watch_added: int = 0
    skipped: str | None = None
    error: str | None = None


@dataclass
class EnrichSummary:
    processed: int = 0
    filled_fields: int = 0
    watch_added: int = 0
    skipped: int = 0
    errors: int = 0


class EnrichmentService:
    def __init__(self, client_factory: Callable[[], Any], *, region: str = "MX",
                 pacer: RatePacer | None = None, batch_size: int = 200) -> None:
        self._client = client_factory  # p. ej. TmdbMetadataProvider.client (lanza ProviderError si no hay clave)
        self.region = region.upper()[:2]
        self.pacer = pacer or RatePacer()
        self.batch_size = max(1, min(batch_size, 500))

    # ── Un título ────────────────────────────────────────────────────────────
    def enrich_movie(self, session: Session, movie: Movie) -> EnrichOutcome:
        outcome = EnrichOutcome(movie.id)
        if not movie.tmdb_id:
            outcome.skipped = "sin tmdb_id: impórtala desde TMDB primero"
            return outcome
        try:
            client = self._client()
            is_series = movie.media_type is MediaType.SERIES
            if is_series:
                incoming_movie, _seasons = client.fetch_series(movie.tmdb_id)
            else:
                incoming_movie = client.fetch_movie(movie.tmdb_id)

            current = {name: getattr(movie, name) for name in ENRICHABLE_FIELDS}
            incoming = {
                "original_title": incoming_movie.original_title,
                "release_year": incoming_movie.release_year,
                "runtime_min": incoming_movie.runtime_min,
                "tagline": incoming_movie.tagline,
                "synopsis": incoming_movie.synopsis,
                "poster_path": incoming_movie.poster_url,
                "backdrop_path": incoming_movie.backdrop_url,
                "imdb_id": incoming_movie.imdb_id,
            }
            changes = merge_missing(current, incoming)
            if "imdb_id" in changes and self._imdb_taken(session, movie.id, changes["imdb_id"]):
                del changes["imdb_id"]  # único en la base: no se duplica
            for name, value in changes.items():
                setattr(movie, name, value)
            outcome.filled = sorted(changes)

            offers = client.fetch_watch_providers("tv" if is_series else "movie", movie.tmdb_id, self.region)
            outcome.watch_added = self._add_watch_links(session, movie, offers)

            if not outcome.filled and not outcome.watch_added:
                outcome.skipped = "ya estaba completa"
        except (TmdbError, ProviderError) as exc:
            outcome.error = str(exc)
        return outcome

    @staticmethod
    def _imdb_taken(session: Session, movie_id: int, imdb_id: str) -> bool:
        return session.scalar(select(Movie.id).where(Movie.imdb_id == imdb_id, Movie.id != movie_id).limit(1)) is not None

    def _add_watch_links(self, session: Session, movie: Movie, offers: list[Any]) -> int:
        existing = {(link.platform_slug, link.region) for link in movie.watch_links}
        added = 0
        for offer in offers:
            key = (offer.platform_slug, self.region)
            if key in existing:
                continue
            try:
                offer_type = OfferType(offer.offer_type)
            except ValueError:
                offer_type = OfferType.SUBSCRIPTION
            session.add(
                WatchLink(
                    movie_id=movie.id,
                    platform_name=offer.platform_name[:80],
                    platform_slug=offer.platform_slug[:80],
                    url=offer.url[:1000],
                    offer_type=offer_type,
                    region=self.region,
                    logo_path=(offer.logo_url or "")[:500] or None,
                )
            )
            existing.add(key)
            added += 1
        return added

    # ── Catálogo completo, por lotes ─────────────────────────────────────────
    def count_pending(self, session: Session, *, only_missing: bool = True) -> int:
        stmt = select(func.count()).select_from(Movie).where(Movie.tmdb_id.is_not(None))
        if only_missing:
            stmt = stmt.where(or_(
                Movie.poster_path.is_(None), Movie.backdrop_path.is_(None), Movie.synopsis.is_(None),
                Movie.tagline.is_(None), Movie.runtime_min.is_(None), Movie.imdb_id.is_(None),
            ))
        return int(session.scalar(stmt) or 0)

    def enrich_all(self, factory: sessionmaker[Session], *, limit: int | None = None, only_missing: bool = True,
                   progress: Callable[[EnrichOutcome], None] | None = None, commit: bool = True,
                   should_stop: Callable[[], bool] | None = None) -> EnrichSummary:
        """``commit=False`` (simulación): se calcula todo pero cada título se deshace al terminar."""
        summary = EnrichSummary()
        last_id = 0
        seen = 0
        while limit is None or seen < limit:
            with factory() as session:
                stmt = select(Movie.id).where(Movie.tmdb_id.is_not(None), Movie.id > last_id)
                if only_missing:
                    stmt = stmt.where(or_(
                        Movie.poster_path.is_(None), Movie.backdrop_path.is_(None), Movie.synopsis.is_(None),
                        Movie.tagline.is_(None), Movie.runtime_min.is_(None), Movie.imdb_id.is_(None),
                    ))
                ids = list(session.scalars(stmt.order_by(Movie.id).limit(self.batch_size)))
                if not ids:
                    break
                for movie_id in ids:
                    if limit is not None and seen >= limit:
                        break
                    if should_stop is not None and should_stop():
                        return summary  # parada limpia: no se empieza otro título
                    movie = session.get(Movie, movie_id)
                    outcome = self.enrich_movie(session, movie)
                    if commit:
                        session.commit()  # un título cada vez: un corte no pierde el progreso anterior
                    else:
                        session.rollback()  # simulación: nada llega a la base de datos
                    seen += 1
                    if outcome.error:
                        summary.errors += 1
                    elif outcome.skipped:
                        summary.skipped += 1
                    else:
                        summary.processed += 1
                        summary.filled_fields += len(outcome.filled)
                        summary.watch_added += outcome.watch_added
                    if progress:
                        progress(outcome)
                    self.pacer.wait()
                last_id = ids[-1]
        return summary
