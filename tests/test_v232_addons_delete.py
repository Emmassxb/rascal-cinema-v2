"""v2.3.2: add-ons (protocolo Stremio, sólo subtítulos), borrado seguro de fichas y diagnóstico de conflictos.

Parte pura (sin FastAPI, SQLAlchemy ni Pydantic): se ejecuta en cualquier entorno. Si esas dependencias
faltan, se crean paquetes de sustitución para ``rascal.providers`` y ``rascal.security``; con las
dependencias instaladas se usa el código real.

Parte de aplicación (BD, rutas, borrado en disco): al final, marcada como ``requires_app``.
"""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "rascal"


def _ensure_importable() -> None:
    if all(importlib.util.find_spec(m) is not None for m in ("pydantic", "sqlalchemy", "httpx")):
        return
    # rascal.data/__init__ importa SQLAlchemy y rascal.security/__init__ importa FastAPI: se sustituyen los
    # paquetes contenedores; los submódulos que usamos (enums, urls, base) son puros y se cargan igual.
    for package, folder in (("rascal.data", SRC / "data"), ("rascal.providers", SRC / "providers"),
                            ("rascal.security", SRC / "security")):
        if package not in sys.modules:
            stub = types.ModuleType(package)
            stub.__path__ = [str(folder)]  # el paquete real no se ejecuta; sus submódulos sí se importan
            sys.modules[package] = stub


_ensure_importable()

from rascal.domain.conflicts import format_conflict_message  # noqa: E402
from rascal.providers import stremio_addon as sa  # noqa: E402


class ManifestTests(unittest.TestCase):
    def test_base_url_strips_manifest_suffix(self) -> None:
        self.assertEqual(sa.base_url_from_manifest_url("https://addons.example.org/abc/manifest.json"),
                         "https://addons.example.org/abc")
        self.assertEqual(sa.base_url_from_manifest_url("https://addons.example.org/manifest.json"),
                         "https://addons.example.org")

    def test_rejects_unsafe_or_malformed_manifest_urls(self) -> None:
        for bad in (
            "http://127.0.0.1/manifest.json",          # loopback
            "http://localhost/manifest.json",          # local
            "https://10.0.0.5/manifest.json",          # privada
            "https://nas.local/manifest.json",         # dominio local
            "file:///etc/passwd",                      # esquema
            "ftp://ejemplo.org/manifest.json",         # esquema
            "https://ejemplo.org/otra-cosa.json",      # no es un manifiesto
            "https://ejemplo.org/manifest.json?k=1",   # parámetros no permitidos
        ):
            with self.subTest(url=bad), self.assertRaises(sa.AddonError):
                sa.base_url_from_manifest_url(bad)

    def test_validates_manifest_payload(self) -> None:
        m = sa.validate_manifest({
            "id": "org.ejemplo.subs", "name": "Subtítulos Demo", "version": "1.0.0",
            "resources": ["subtitles", {"name": "catalog"}], "types": ["movie", "series", "tv"],
        })
        self.assertEqual(m.resources, ("catalog", "subtitles"))
        self.assertEqual(m.types, ("movie", "series"))  # "tv" no es un tipo soportado
        self.assertTrue(m.supports("subtitles", "movie"))
        self.assertFalse(m.supports("subtitles", "tv"))

    def test_rejects_invalid_manifests(self) -> None:
        for bad in ([], {"name": "x", "resources": ["subtitles"]}, {"id": "a", "name": "x", "resources": "subtitles"},
                    {"id": "a", "name": "x", "resources": []}, {"id": "a", "name": "x", "resources": ["Ruta/../x"]}):
            with self.subTest(payload=bad), self.assertRaises(sa.AddonError):
                sa.validate_manifest(bad)


class ResourcePolicyTests(unittest.TestCase):
    def test_stream_is_never_queried_even_if_declared(self) -> None:
        m = sa.validate_manifest({"id": "x", "name": "x", "resources": ["stream", "subtitles"], "types": ["movie"]})
        with self.assertRaises(sa.AddonError) as ctx:
            sa.guard_resource(m, "stream", "movie")
        self.assertIn("no consulta", str(ctx.exception))

    def test_subtitles_allowed_only_when_declared(self) -> None:
        m = sa.validate_manifest({"id": "x", "name": "x", "resources": ["catalog"], "types": ["movie"]})
        with self.assertRaises(sa.AddonError):
            sa.guard_resource(m, "subtitles", "movie")
        ok = sa.validate_manifest({"id": "x", "name": "x", "resources": ["subtitles"], "types": ["movie"]})
        sa.guard_resource(ok, "subtitles", "movie")  # no lanza


class IdAndPathTests(unittest.TestCase):
    def test_prefers_imdb_then_tmdb(self) -> None:
        self.assertEqual(sa.choose_external_id("tt0245429", 129), "tt0245429")
        self.assertEqual(sa.choose_external_id(None, 129), "tmdb:129")
        self.assertEqual(sa.choose_external_id("basura", 129), "tmdb:129")
        self.assertIsNone(sa.choose_external_id(None, None))

    def test_paths_for_movies_and_episodes(self) -> None:
        self.assertEqual(sa.subtitles_path("movie", "tt0245429"), "subtitles/movie/tt0245429.json")
        self.assertEqual(sa.subtitles_path("series", "tt0944947", 1, 3), "subtitles/series/tt0944947:1:3.json")
        self.assertEqual(sa.subtitles_path("movie", "tmdb:129"), "subtitles/movie/tmdb:129.json")


class ParseSubtitlesTests(unittest.TestCase):
    def test_keeps_public_https_and_drops_unsafe_urls(self) -> None:
        tracks = sa.parse_subtitles({"subtitles": [
            {"id": "1", "lang": "spa", "url": "https://subs.example.org/1.vtt"},
            {"id": "2", "lang": "eng", "url": "http://192.168.1.10/2.vtt"},   # privada: fuera
            {"id": "3", "lang": "fra", "url": "file:///etc/hosts"},          # esquema: fuera
            {"id": "4", "lang": "spa", "url": "https://subs.example.org/1.vtt"},  # duplicada: fuera
            "no es un objeto",
        ]})
        self.assertEqual([(t.lang, t.url) for t in tracks], [("spa", "https://subs.example.org/1.vtt")])

    def test_empty_or_malformed_payload_yields_no_tracks(self) -> None:
        self.assertEqual(sa.parse_subtitles({}), [])
        self.assertEqual(sa.parse_subtitles({"subtitles": "x"}), [])


class CacheTests(unittest.TestCase):
    def setUp(self) -> None:
        sa.clear_cache()

    def test_entries_expire_after_twenty_minutes(self) -> None:
        sa.cache_put("k", ["pista"], now=100.0)
        self.assertEqual(sa.cache_get("k", now=100.0 + sa.CACHE_TTL_S - 1), ["pista"])
        self.assertIsNone(sa.cache_get("k", now=100.0 + sa.CACHE_TTL_S))


class ConflictMessageTests(unittest.TestCase):
    def test_message_names_the_conflicting_title(self) -> None:
        text = format_conflict_message("TMDB", 129, "El viaje de Chihiro", 2001, 42, "el-viaje-de-chihiro")
        self.assertEqual(text, 'Ya existe otra ficha con el ID de TMDB 129: "El viaje de Chihiro" (2001) '
                               '[ID #42 · /movie/el-viaje-de-chihiro]')

    def test_missing_year_is_explicit(self) -> None:
        self.assertIn("(s/f)", format_conflict_message("IMDb", "tt1", "Sin año", None, 7, "sin-anio"))


class HttpAddonTests(unittest.TestCase):
    """Cliente HTTP con transporte simulado. Requiere httpx."""

    def setUp(self) -> None:
        self.httpx = __import__("httpx") if importlib.util.find_spec("httpx") else None
        if self.httpx is None:
            self.skipTest("httpx no está instalado")
        sa.clear_cache()
        self.calls: list[str] = []

    def _transport(self, handler):  # noqa: ANN001
        def wrapped(request):  # noqa: ANN001
            self.calls.append(str(request.url))
            return handler(request)
        return self.httpx.MockTransport(wrapped)

    def _manifest(self) -> sa.Manifest:
        return sa.validate_manifest({"id": "x", "name": "Subs", "resources": ["subtitles"], "types": ["movie"]})

    def test_subtitles_request_path_and_result(self) -> None:
        import asyncio

        def handler(request):  # noqa: ANN001
            return self.httpx.Response(200, json={"subtitles": [{"id": "a", "lang": "spa", "url": "https://s.example.org/a.vtt"}]})

        client = sa.StremioAddonClient("https://addons.example.org/x", transport=self._transport(handler), resolve_dns=False)
        tracks = asyncio.run(client.subtitles(self._manifest(), media_type="movie", external_id="tt0245429"))
        self.assertEqual(self.calls, ["https://addons.example.org/x/subtitles/movie/tt0245429.json"])
        self.assertEqual(tracks[0].lang, "spa")

    def test_second_call_is_served_from_cache(self) -> None:
        import asyncio

        handler = lambda request: self.httpx.Response(200, json={"subtitles": []})  # noqa: E731
        client = sa.StremioAddonClient("https://addons.example.org/x", transport=self._transport(handler), resolve_dns=False)
        asyncio.run(client.subtitles(self._manifest(), media_type="movie", external_id="tt1"))
        asyncio.run(client.subtitles(self._manifest(), media_type="movie", external_id="tt1"))
        self.assertEqual(len(self.calls), 1)

    def test_errors_are_presentable(self) -> None:
        import asyncio

        cases = {429: "limitando", 500: "respondió con el código 500", 302: "respondió con el código 302"}
        for status, fragment in cases.items():
            with self.subTest(status=status):
                sa.clear_cache()
                client = sa.StremioAddonClient("https://addons.example.org/x", resolve_dns=False,
                                               transport=self._transport(lambda r, s=status: self.httpx.Response(s)))
                with self.assertRaises(sa.AddonError) as ctx:
                    asyncio.run(client.subtitles(self._manifest(), media_type="movie", external_id="tt9"))
                self.assertIn(fragment, str(ctx.exception))

    def test_oversized_response_is_refused(self) -> None:
        import asyncio

        big = b"{" + b" " * (sa.MAX_RESPONSE_BYTES + 10) + b"}"
        client = sa.StremioAddonClient("https://addons.example.org/x", resolve_dns=False,
                                       transport=self._transport(lambda r: self.httpx.Response(200, content=big)))
        with self.assertRaises(sa.AddonError):
            asyncio.run(client.subtitles(self._manifest(), media_type="movie", external_id="tt9"))

    def test_private_destination_is_blocked_before_any_request(self) -> None:
        import asyncio

        client = sa.StremioAddonClient("http://10.0.0.5", resolve_dns=False,
                                       transport=self._transport(lambda r: self.httpx.Response(200, json={})))
        with self.assertRaises(sa.AddonError):
            asyncio.run(client.subtitles(self._manifest(), media_type="movie", external_id="tt9"))
        self.assertEqual(self.calls, [])


# ─────────────────────────────────────────────────────────────────────────────
# requires_app: BD SQLite temporal, rutas y borrado en disco (ejecutar con las dependencias instaladas)
# ─────────────────────────────────────────────────────────────────────────────
try:
    import pytest  # noqa: F401
    from rascal.data.db import session_scope
    from rascal.data.enums import Role
    from rascal.data.models import Movie, StremioAddon
    from rascal.domain.services.addons import AddonService
    from rascal.domain.services.catalog import CatalogService, DuplicateExternalIdError
    from rascal.domain.services.deletion import can_delete_title
    from rascal.auth.rbac import PermissionDenied
    from test_catalog import MAGNET, movie_form  # type: ignore[import-not-found]
    APP_DEPS = True
except ImportError:
    APP_DEPS = False


if APP_DEPS:
    import pytest

    @pytest.mark.requires_app
    def test_partner_cannot_delete_someone_elses_title(factory, settings, users) -> None:  # type: ignore[no-untyped-def]
        from rascal.domain.schemas import MagnetSourceForm
        with session_scope(factory) as s:
            mid = CatalogService(s, users["partner"], settings).create_movie(movie_form())
            CatalogService(s, users["partner"], settings).add_magnet_source(
                mid, MagnetSourceForm(magnet_uri=MAGNET, label="1080p", rights_statement="Licencia de prueba"))
        with session_scope(factory) as s:
            other = users["partner2"] if "partner2" in users else users["ana"]
            with pytest.raises(PermissionDenied):
                CatalogService(s, other, settings).delete_movie(mid)

    @pytest.mark.requires_app
    def test_admin_deletes_title_and_clears_database(factory, settings, users) -> None:  # type: ignore[no-untyped-def]
        from sqlalchemy import select
        from rascal.data.models import MediaSource
        with session_scope(factory) as s:
            mid = CatalogService(s, users["partner"], settings).create_movie(movie_form())
        with session_scope(factory) as s:
            result = CatalogService(s, users["admin"], settings).delete_movie(mid)
            assert result.sources == 0
        with session_scope(factory) as s:
            assert s.get(Movie, mid) is None
            assert s.scalars(select(MediaSource).where(MediaSource.movie_id == mid)).all() == []

    @pytest.mark.requires_app
    def test_conflict_error_names_the_existing_title(factory, settings, users) -> None:  # type: ignore[no-untyped-def]
        with session_scope(factory) as s:
            CatalogService(s, users["partner"], settings).create_movie(movie_form(tmdb_id=4242, title="Primera"))
        with session_scope(factory) as s, pytest.raises(DuplicateExternalIdError) as ctx:
            CatalogService(s, users["partner"], settings).create_movie(movie_form(tmdb_id=4242, title="Segunda",
                                                                                  imdb_id="tt7777777"))
        assert '"Primera"' in str(ctx.value) and "/movie/" in str(ctx.value)
        assert ctx.value.conflict_slug and ctx.value.conflict_id

    @pytest.mark.requires_app
    def test_user_cannot_register_addons(factory, settings, users) -> None:  # type: ignore[no-untyped-def]
        with session_scope(factory) as s, pytest.raises(PermissionDenied):
            AddonService(s, users["ana"]).register("https://addons.example.org/manifest.json")
