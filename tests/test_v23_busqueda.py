"""v2.3: búsqueda sin acentos, ranking, sugerencias, filtros del catálogo, enriquecimiento TMDB y migración 0004.

Requiere la aplicación completa (BD SQLite temporal y fixtures de conftest). Las partes puras están
en tests/test_search_text.py y se ejecutan en cualquier entorno.
"""

from __future__ import annotations

import itertools
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import select

from rascal.data.db import session_scope
from rascal.data.enums import OfferType
from rascal.data.models import Genre, Movie, MovieTechSpecs, WatchLink
from rascal.domain.enrichment_rules import RatePacer
from rascal.domain.services.catalog import CatalogService
from rascal.domain.services.enrichment import EnrichmentService
from rascal.domain.services.queries import CatalogQueries
from rascal.integrations.tmdb import TmdbMovie, WatchOffer

from test_catalog import MAGNET, movie_form

ROOT = Path(__file__).resolve().parents[1]


_IMDB_IDS = itertools.count(7_000_001)  # imdb_id es único: cada película de prueba necesita el suyo


def _create(factory, settings, users, **overrides) -> int:  # type: ignore[no-untyped-def]
    overrides.setdefault("imdb_id", f"tt{next(_IMDB_IDS):07d}")
    with session_scope(factory) as s:
        return CatalogService(s, users["partner"], settings).create_movie(movie_form(**overrides))


def test_search_ignores_accents_and_finds_original_title(factory, settings, users) -> None:  # type: ignore[no-untyped-def]
    _create(factory, settings, users, title="Amélie", original_title="Le Fabuleux Destin d'Amélie Poulain",
            release_year=2001)
    with session_scope(factory) as s:
        q = CatalogQueries(s, None)
        assert [h.title for h in q.search("elie")] == ["Amélie"]
        assert [h.title for h in q.search("AMELIE")] == ["Amélie"]
        assert [h.title for h in q.search("poulain")] == ["Amélie"]  # título original


def test_ranking_puts_prefix_matches_first(factory, settings, users) -> None:  # type: ignore[no-untyped-def]
    _create(factory, settings, users, title="Chihiro, la nueva", release_year=2020)
    _create(factory, settings, users, title="El viaje de Chihiro", release_year=2001)
    with session_scope(factory) as s:
        titles = [h.title for h in CatalogQueries(s, None).search("chihiro")]
    assert titles[0] == "Chihiro, la nueva"  # empieza por la búsqueda: rank 1 antes que "contiene"


def test_similar_titles_catch_typos(factory, settings, users) -> None:  # type: ignore[no-untyped-def]
    _create(factory, settings, users, title="Inception", release_year=2010)
    with session_scope(factory) as s:
        q = CatalogQueries(s, None)
        assert q.search("Incepcion") == []
        assert [h.title for h in q.similar("Incepcion")] == ["Inception"]


def test_suggest_is_capped_and_needs_two_letters(factory, settings, users) -> None:  # type: ignore[no-untyped-def]
    for n in range(10):
        _create(factory, settings, users, title=f"Noche {n}", release_year=2000 + n)
    with session_scope(factory) as s:
        assert len(CatalogQueries(s, None).suggest("noche")) == 8


def test_browse_decade_genre_exclusion_and_availability(factory, settings, users) -> None:  # type: ignore[no-untyped-def]
    from rascal.domain.schemas import FilmographyFilters

    early = _create(factory, settings, users, title="Vieja", release_year=1995)
    recent = _create(factory, settings, users, title="Nueva", release_year=2023)
    with session_scope(factory) as s:
        s.get(Movie, recent).watch_links.append(WatchLink(platform_name="Demo", platform_slug="demo",
                                                          url="https://example.com/x", offer_type=OfferType.RENT,
                                                          region="MX"))
        s.add(MovieTechSpecs(movie_id=recent, original_language="ja", country="Japón"))
    with session_scope(factory) as s:
        q = CatalogQueries(s, None)
        only_90s, _ = q.browse(FilmographyFilters(limit=50), decade="1990s")
        assert [c.title for c in only_90s] == ["Vieja"]
        on_platforms, _ = q.browse(FilmographyFilters(limit=50), availability="platforms")
        assert [c.title for c in on_platforms] == ["Nueva"]
        japanese, _ = q.browse(FilmographyFilters(limit=50), original_language="ja")
        assert [c.title for c in japanese] == ["Nueva"]
        by_country, _ = q.browse(FilmographyFilters(limit=50), country="japón")
        assert [c.title for c in by_country] == ["Nueva"]


def test_browse_title_desc_order(factory, settings, users) -> None:  # type: ignore[no-untyped-def]
    from rascal.domain.schemas import FilmographyFilters

    for t in ("Alfa", "Zeta", "Medio"):
        _create(factory, settings, users, title=t, release_year=2000)
    with session_scope(factory) as s:
        titles = [c.title for c in CatalogQueries(s, None).browse(FilmographyFilters(sort="title_desc", limit=50))[0]]
    assert titles.index("Zeta") < titles.index("Medio") < titles.index("Alfa")


class _FakeTmdb:
    def fetch_movie(self, tmdb_id: int) -> TmdbMovie:
        return TmdbMovie(tmdb_id=tmdb_id, title="Big Buck Bunny", synopsis="Texto de TMDB",
                         poster_url="https://image.tmdb.org/t/p/w500/p.jpg",
                         backdrop_url="https://image.tmdb.org/t/p/original/b.jpg",
                         imdb_id="tt9999999", release_year=2008, runtime_min=10, tagline="Frase")

    def fetch_watch_providers(self, kind: str, tmdb_id: int, region: str) -> list[WatchOffer]:
        return [WatchOffer(platform_name="Demo+", platform_slug="demo-plus", offer_type="subscription",
                           logo_url=None, url="https://www.themoviedb.org/movie/1/watch?locale=MX")]


def test_enrichment_fills_only_empty_fields_and_never_duplicates_links(factory, settings, users) -> None:  # type: ignore[no-untyped-def]
    mid = _create(factory, settings, users, synopsis="Escrita a mano", tmdb_id=1)
    service = EnrichmentService(lambda: _FakeTmdb(), pacer=RatePacer(sleep=lambda _s: None))
    with session_scope(factory) as s:
        outcome = service.enrich_movie(s, s.get(Movie, mid))
        assert "synopsis" not in outcome.filled and "poster_path" in outcome.filled
        assert outcome.watch_added == 1
    with session_scope(factory) as s:
        movie = s.get(Movie, mid)
        assert movie.synopsis == "Escrita a mano"
        assert movie.poster_path.endswith("/p.jpg")
        again = service.enrich_movie(s, movie)
        assert again.watch_added == 0  # la plataforma ya estaba vinculada
        assert len(s.scalars(select(WatchLink).where(WatchLink.movie_id == mid)).all()) == 1


def test_enrichment_dry_run_leaves_database_untouched(factory, settings, users) -> None:  # type: ignore[no-untyped-def]
    mid = _create(factory, settings, users, tmdb_id=1)
    service = EnrichmentService(lambda: _FakeTmdb(), pacer=RatePacer(sleep=lambda _s: None))
    summary = service.enrich_all(factory, only_missing=True, commit=False)
    assert summary.processed >= 1
    with session_scope(factory) as s:
        assert s.get(Movie, mid).poster_path is None
        assert s.scalars(select(WatchLink).where(WatchLink.movie_id == mid)).all() == []


def test_titles_without_tmdb_id_are_skipped_not_guessed(factory, settings, users) -> None:  # type: ignore[no-untyped-def]
    mid = _create(factory, settings, users)
    with session_scope(factory) as s:
        outcome = EnrichmentService(lambda: _FakeTmdb(), pacer=RatePacer(sleep=lambda _s: None)).enrich_movie(
            s, s.get(Movie, mid))
    assert outcome.skipped and "tmdb_id" in outcome.skipped


def test_migration_0004_upgrades_and_downgrades(tmp_path: Path) -> None:
    pytest.importorskip("alembic")
    url = f"sqlite:///{(tmp_path / 'm4.db').as_posix()}"
    env = {**os.environ, "RASCAL_DATABASE_URL": url, "PYTHONPATH": str(ROOT / "src")}
    run = lambda *a: subprocess.run([sys.executable, "-m", "alembic", *a], cwd=ROOT, env=env,  # noqa: E731
                                    check=True, capture_output=True)
    run("upgrade", "head")
    run("downgrade", "0003")
    run("upgrade", "head")  # ida y vuelta: el backfill sobre tabla vacía no falla


def test_suggest_endpoint_is_public_json(factory, settings, users) -> None:  # type: ignore[no-untyped-def]
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from rascal.web import mount_web

    _create(factory, settings, users, title="Amélie", release_year=2001)
    app = FastAPI()
    mount_web(app, settings, session_factory=factory)
    client = TestClient(app)
    data = client.get("/api/search/suggest", params={"q": "elie"}).json()
    assert data["items"][0]["title"] == "Amélie"
    assert {"id", "slug", "original_title", "release_year", "media_type", "poster_path"} <= set(data["items"][0])
    assert client.get("/api/search/suggest", params={"q": "a"}).json() == {"items": []}
