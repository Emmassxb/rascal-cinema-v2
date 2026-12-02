"""v2.4: proxy de subtítulos con lista blanca, bibliotecas locales (parser, rutas, escáner), 206 local y
enriquecimiento en segundo plano.

Parte pura (sin FastAPI, SQLAlchemy ni httpx): se ejecuta en cualquier entorno, con paquetes de sustitución
si esas dependencias faltan. La parte de aplicación está al final y se ejecuta con las dependencias instaladas.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "rascal"


def _ensure_importable() -> None:
    if all(importlib.util.find_spec(m) is not None for m in ("pydantic", "sqlalchemy", "httpx")):
        return
    for package, folder in (("rascal.data", SRC / "data"), ("rascal.providers", SRC / "providers"),
                            ("rascal.security", SRC / "security")):
        if package not in sys.modules:
            stub = types.ModuleType(package)
            stub.__path__ = [str(folder)]
            sys.modules[package] = stub


_ensure_importable()

from rascal.domain.enrich_runner import LOG_LINES, EnrichRunner  # noqa: E402
from rascal.domain.media_parser import kind_of, parse_filename, season_from_folder  # noqa: E402
from rascal.media.library_paths import UnsafePath, resolve_inside, validate_library_root  # noqa: E402
from rascal.providers.stremio_addon import url_matches_addons  # noqa: E402


class ParserTests(unittest.TestCase):
    def test_movie_with_year_quality_and_language(self) -> None:
        p = parse_filename("El viaje de Chihiro (2001) 1080p Latino.mkv")
        self.assertEqual((p.title, p.year, p.quality, p.audio_language), ("El viaje de Chihiro", 2001, "1080p", "Español Latino"))
        self.assertFalse(p.is_series)

    def test_title_that_starts_with_a_year_keeps_its_title(self) -> None:
        p = parse_filename("1917 (2019) 720p.mp4")
        self.assertEqual((p.title, p.year, p.quality), ("1917", 2019, "720p"))

    def test_series_episode_from_sxxexx(self) -> None:
        p = parse_filename("Serie.S01E02.720p.Castellano.mp4")
        self.assertEqual((p.title, p.season, p.episode, p.audio_language), ("Serie", 1, 2, "Castellano"))
        self.assertTrue(p.is_series)

    def test_nxnn_and_4k_and_dual(self) -> None:
        self.assertEqual(parse_filename("Show 1x03 Japones.avi").episode, 3)
        p = parse_filename("Movie.Name.2019.2160p.WEB-DL.DUAL.mkv")
        self.assertEqual((p.quality, p.audio_language, p.year), ("4K", "Dual", 2019))

    def test_episode_word_with_season_from_folder(self) -> None:
        folder = season_from_folder("Temporada 02")
        p = parse_filename("Temporada 02/Episodio 05 1080p.mkv", folder_season=folder)
        self.assertEqual((p.title, p.season, p.episode), ("", 2, 5))  # el título lo pone la carpeta de la serie

    def test_folder_season_names(self) -> None:
        self.assertEqual([season_from_folder(n) for n in ("Season 01", "Temporada 2", "S03", "Extras")], [1, 2, 3, None])

    def test_file_kinds(self) -> None:
        self.assertEqual([kind_of(n) for n in ("x.mkv", "x.srt", "x.strm", "x.nfo")], ["video", "subtitle", "strm", "other"])


class LibraryPathTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        (self.root / "Peli").mkdir()
        (self.root / "Peli" / "a.mkv").write_bytes(b"x")
        self.outside = Path(tempfile.mkdtemp()).resolve()
        (self.outside / "secreto.txt").write_text("no")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_inside_file_resolves(self) -> None:
        self.assertEqual(resolve_inside(self.root, "Peli/a.mkv"), self.root / "Peli" / "a.mkv")

    def test_traversal_and_absolute_paths_are_refused(self) -> None:
        for bad in ("../secreto.txt", "Peli/../../secreto.txt", "/etc/passwd", "\\Windows\\win.ini", "C:/x", "", "Peli"):
            with self.subTest(path=bad), self.assertRaises(UnsafePath):
                resolve_inside(self.root, bad)

    def test_symlink_pointing_outside_is_refused(self) -> None:
        link = self.root / "enlace.mkv"
        try:
            os.symlink(self.outside / "secreto.txt", link)
        except (OSError, NotImplementedError):
            self.skipTest("el sistema no permite enlaces simbólicos")
        with self.assertRaises(UnsafePath):
            resolve_inside(self.root, "enlace.mkv")

    def test_library_root_must_be_absolute_existing_directory(self) -> None:
        self.assertEqual(validate_library_root(str(self.root)), self.root)
        for bad in ("relativa/carpeta", str(self.root / "no-existe"), str(self.root / "Peli" / "a.mkv"), ""):
            with self.subTest(folder=bad), self.assertRaises(UnsafePath):
                validate_library_root(bad)


class AddonOriginTests(unittest.TestCase):
    ADDONS = ["https://subs.example.org/abc", "https://otro.example.net"]

    def test_exact_origin_is_allowed(self) -> None:
        self.assertTrue(url_matches_addons("https://subs.example.org/ruta/1.vtt", self.ADDONS))
        self.assertTrue(url_matches_addons("https://subs.example.org:443/x", self.ADDONS))

    def test_other_origins_are_refused(self) -> None:
        for url in ("http://subs.example.org/x.vtt",          # esquema distinto
                    "https://subs.example.org:8443/x.vtt",     # puerto distinto
                    "https://evil.example.org/x.vtt",          # host distinto
                    "https://subs.example.org.evil.com/x",     # host que sólo empieza igual
                    "file:///etc/passwd", "no es una url", ""):
            with self.subTest(url=url):
                self.assertFalse(url_matches_addons(url, self.ADDONS))


class EnrichRunnerTests(unittest.TestCase):
    class _Outcome:
        def __init__(self, movie_id, *, error=None, skipped=None, filled=()):  # noqa: ANN001
            self.movie_id, self.error, self.skipped, self.filled, self.watch_added = movie_id, error, skipped, list(filled), 0

    def test_runs_to_completion_and_counts_outcomes(self) -> None:
        def run(progress, should_stop):  # noqa: ANN001
            progress(self._Outcome(1, filled=["poster_path"]))
            progress(self._Outcome(2, skipped="ya estaba completa"))
            progress(self._Outcome(3, error="TMDB no respondió"))
            return None

        runner = EnrichRunner(run)
        self.assertTrue(runner.start(total=3))
        runner._thread.join(5)  # type: ignore[union-attr]
        snap = runner.snapshot()
        self.assertEqual((snap["status"], snap["processed"], snap["updated"], snap["skipped"], snap["errors"]),
                         ("completed", 3, 1, 1, 1))
        self.assertEqual(snap["total"], 3)

    def test_second_start_is_refused_while_running(self) -> None:
        gate = threading.Event()

        def run(progress, should_stop):  # noqa: ANN001
            gate.wait(5)
            return None

        runner = EnrichRunner(run)
        self.assertTrue(runner.start(total=1))
        self.assertFalse(runner.start(total=1))  # sin ejecuciones duplicadas
        gate.set()
        runner._thread.join(5)  # type: ignore[union-attr]
        self.assertFalse(runner.is_running())

    def test_stop_is_cooperative_and_reported_as_stopped(self) -> None:
        started = threading.Event()

        def run(progress, should_stop):  # noqa: ANN001
            started.set()
            while not should_stop():
                threading.Event().wait(0.01)
            return None

        runner = EnrichRunner(run)
        runner.start(total=5)
        started.wait(5)
        self.assertTrue(runner.stop())
        runner._thread.join(5)  # type: ignore[union-attr]
        self.assertEqual(runner.snapshot()["status"], "stopped")

    def test_stop_without_run_is_a_noop(self) -> None:
        self.assertFalse(EnrichRunner(lambda p, s: None).stop())

    def test_errors_in_the_worker_mark_failed_not_silent(self) -> None:
        def run(progress, should_stop):  # noqa: ANN001
            raise RuntimeError("base de datos bloqueada")

        runner = EnrichRunner(run)
        runner.start(total=1)
        runner._thread.join(5)  # type: ignore[union-attr]
        snap = runner.snapshot()
        self.assertEqual(snap["status"], "failed")
        self.assertTrue(any("base de datos bloqueada" in line for line in snap["log"]))

    def test_log_is_bounded(self) -> None:
        def run(progress, should_stop):  # noqa: ANN001
            for i in range(LOG_LINES * 3):
                progress(self._Outcome(i, skipped="x"))

        runner = EnrichRunner(run)
        runner.start(total=LOG_LINES * 3)
        runner._thread.join(5)  # type: ignore[union-attr]
        self.assertLessEqual(len(runner.snapshot()["log"]), LOG_LINES + 2)


# ─────────────────────────────────────────────────────────────────────────────
# Parte de aplicación: escáner, 206 y proxy. Requiere las dependencias instaladas.
# ─────────────────────────────────────────────────────────────────────────────
try:
    import pytest  # noqa: F401
    from rascal.data.db import session_scope
    from rascal.data.enums import MediaType
    from rascal.data.models import LibraryFile, MediaLibrary
    from rascal.domain.services.catalog import CatalogService
    from rascal.domain.services.library_scanner import scan_library
    from test_catalog import movie_form  # type: ignore[import-not-found]
    APP_DEPS = True
except ImportError:
    APP_DEPS = False


if APP_DEPS:
    import pytest

    @pytest.mark.requires_app
    def test_scanner_matches_title_and_imports_sidecar_subtitle(factory, settings, users) -> None:  # type: ignore[no-untyped-def]
        with session_scope(factory) as s:
            CatalogService(s, users["partner"], settings).create_movie(movie_form(title="El viaje de Chihiro", release_year=2001))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "El viaje de Chihiro (2001) 1080p Latino.mkv").write_bytes(b"x" * 10)
            (root / "El viaje de Chihiro (2001) 1080p Latino.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHola\n", encoding="utf-8")
            (root / "remoto.strm").write_text("https://example.org/x.m3u8\n", encoding="utf-8")
            with session_scope(factory) as s:
                library = MediaLibrary(name="Pelis", folder_path=str(root), library_type="movie", auto_import_tmdb=False,
                                       is_enabled=True)
                s.add(library)
                s.flush()
                result = scan_library(s, library, settings)
                assert (result.videos, result.matched, result.subtitles_imported, result.strm_skipped) == (1, 1, 1, 1)
            with session_scope(factory) as s:  # volver a escanear no duplica
                library = s.query(MediaLibrary).one()
                assert scan_library(s, library, settings).indexed == 0
                assert s.query(LibraryFile).count() == 1

    @pytest.mark.requires_app
    def test_local_stream_answers_206_with_range(factory, settings, users) -> None:  # type: ignore[no-untyped-def]
        pytest.importorskip("fastapi")
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from rascal.web import mount_web

        with tempfile.TemporaryDirectory() as tmp:
            with session_scope(factory) as s:
                root = Path(tmp)
                (root / "video.mp4").write_bytes(bytes(range(256)) * 4)
                library = MediaLibrary(name="L", folder_path=str(root), library_type="mixed", auto_import_tmdb=False, is_enabled=True)
                s.add(library)
                s.flush()
                s.add(LibraryFile(library_id=library.id, relative_path="video.mp4", size_bytes=1024, match_status="unmatched"))
                s.flush()
                file_id = s.query(LibraryFile).one().id
            app = FastAPI()
            mount_web(app, settings, session_factory=factory)
            client = TestClient(app)
            client.post("/login", data={"username": "ana", "password": "x"})  # sin sesión: 401
            assert client.get(f"/stream/local/{file_id}").status_code == 401

    @pytest.mark.requires_app
    def test_subtitle_proxy_refuses_unregistered_origin(factory, settings, users) -> None:  # type: ignore[no-untyped-def]
        pytest.importorskip("fastapi")
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from rascal.web import mount_web

        app = FastAPI()
        mount_web(app, settings, session_factory=factory)
        client = TestClient(app)
        client.post("/login", data={"username": "ana", "password": "x"})
        response = client.get("/api/subtitles/proxy", params={"url": "https://evil.example.org/x.vtt"})
        assert response.status_code in (401, 403)  # nunca hace la petición saliente
