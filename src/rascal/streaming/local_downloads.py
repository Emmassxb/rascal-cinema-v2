from __future__ import annotations

import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from rascal.config import Settings
from rascal.data.db import session_scope
from rascal.data.models import LibraryFile, MediaSource, Movie

_JOBS: dict[int, dict[str, Any]] = {}
_LOCK = threading.Lock()


def _safe_name(title: str, source_id: int, ext: str = ".mp4") -> str:
    clean = re.sub(r"[^\w\-. ]+", "_", title or "pelicula").strip("._ ")
    clean = re.sub(r"\s+", "_", clean)[:90] or f"pelicula_{source_id}"
    return f"{clean}_src{source_id}{ext}"


def _target_dir(session, settings: Settings) -> Path:
    rows = session.execute(
        text("SELECT root_path FROM library_roots WHERE is_enabled = 1 ORDER BY id ASC LIMIT 1")
    ).fetchall()
    if rows and rows[0][0]:
        out = Path(str(rows[0][0]))
    else:
        out = Path(getattr(settings, "download_dir", None) or "var/downloads")
    out.mkdir(parents=True, exist_ok=True)
    return out


def _register_library_file(session, movie: Movie, file_path: Path) -> int | None:
    table = LibraryFile.__table__
    cols = {c.name for c in table.columns}
    resolved = str(file_path.resolve())
    existing = session.scalar(select(LibraryFile.id).where(LibraryFile.file_path == resolved))
    if existing is not None:
        return int(existing)

    size_bytes = file_path.stat().st_size if file_path.exists() else 0
    ext = file_path.suffix.lstrip(".").lower() or "mp4"

    data: dict[str, Any] = {
        "movie_id": int(movie.id),
        "file_path": resolved,
        "relative_path": file_path.name,
        "file_name": file_path.name,
        "format": ext,
        "container": ext,
        "size_bytes": size_bytes,
        "file_size": size_bytes,
        "is_available": True,
    }
    try:
        with session.begin_nested():
            obj = LibraryFile(**{k: v for k, v in data.items() if k in cols and v is not None})
            session.add(obj)
            session.flush()
            lf_id = int(obj.id)
        session.commit()
        return lf_id
    except IntegrityError:
        return None


def start_source_download(factory, settings: Settings, source_id: int) -> dict[str, Any]:
    with session_scope(factory) as session:
        source = session.get(MediaSource, source_id)
        if source is None:
            return {"ok": False, "error": "Fuente no encontrada"}
        movie = session.get(Movie, source.movie_id)
        if movie is None:
            return {"ok": False, "error": "Película no encontrada"}
        dest_dir = _target_dir(session, settings)
        movie_title = str(movie.title or "pelicula")
        stream_url = str(getattr(source, "stream_url", None) or "").strip()
        magnet_uri = str(getattr(source, "magnet_uri", None) or "").strip()

    if not stream_url and not magnet_uri:
        return {"ok": False, "error": "La fuente no tiene URL directa/HLS ni magnet"}

    with _LOCK:
        cur = _JOBS.get(source_id)
        if cur and cur.get("state") == "downloading":
            return {"ok": True, "job": cur}
        job: dict[str, Any] = {
            "source_id": source_id,
            "state": "downloading",
            "message": "Iniciando descarga local…",
            "file_path": None,
        }
        _JOBS[source_id] = job

    def _run() -> None:
        ffmpeg_bin = getattr(settings, "ffmpeg_path", None) or shutil.which("ffmpeg") or "ffmpeg"
        tmp_path = dest_dir / _safe_name(f"{movie_title}_tmp", source_id, ".mp4")
        final_path = dest_dir / _safe_name(movie_title, source_id, ".mp4")
        try:
            if stream_url:
                cmd = [
                    ffmpeg_bin,
                    "-y",
                    "-user_agent",
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                    "-referer",
                    "https://9xbud.com/",
                    "-headers",
                    "Origin: https://9xbud.com\r\n",
                    "-extension_picky",
                    "0",
                    "-i",
                    stream_url,
                    "-c",
                    "copy",
                    "-bsf:a",
                    "aac_adtstoasc",
                    str(tmp_path),
                ]
                subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                if not tmp_path.exists() or tmp_path.stat().st_size == 0:
                    raise RuntimeError("No se pudo descargar el flujo del enlace (puede haber caducado)")

                remux_cmd = [
                    ffmpeg_bin,
                    "-y",
                    "-i",
                    str(tmp_path),
                    "-c",
                    "copy",
                    "-movflags",
                    "+faststart",
                    str(final_path),
                ]
                subprocess.run(remux_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                if tmp_path.exists():
                    tmp_path.unlink(missing_ok=True)
                if not final_path.exists() or final_path.stat().st_size == 0:
                    raise RuntimeError("Error al finalizar el contenedor MP4")
            else:
                import libtorrent as lt  # type: ignore

                ses = lt.session({"listen_interfaces": "0.0.0.0:6881"})
                params = lt.parse_magnet_uri(magnet_uri)
                params.save_path = str(dest_dir)
                handle = ses.add_torrent(params)
                deadline = time.time() + 1800
                while not handle.status().is_seeding and handle.status().progress < 1.0:
                    if time.time() > deadline:
                        raise RuntimeError("Tiempo de espera agotado en la descarga P2P")
                    time.sleep(2)
                info = handle.get_torrent_info()
                largest = max(info.files(), key=lambda f: f.size, index_range=True)
                src_file = dest_dir / largest.path
                shutil.move(str(src_file), str(final_path))

            with session_scope(factory) as session:
                mov = session.get(Movie, int(job.get("movie_id") or 0))
                if mov is not None and final_path.exists():
                    _register_library_file(session, mov, final_path)

            with _LOCK:
                job["state"] = "completed"
                job["file_path"] = str(final_path)
                job["message"] = f"Guardado local: {final_path.name}"
        except Exception as exc:
            tmp_path.unlink(missing_ok=True)
            with _LOCK:
                job["state"] = "error"
                job["message"] = str(exc)[:220]

    with session_scope(factory) as session:
        src_obj = session.get(MediaSource, source_id)
        if src_obj:
            job["movie_id"] = int(src_obj.movie_id)

    threading.Thread(target=_run, name=f"rascal-dl-{source_id}", daemon=True).start()
    return {"ok": True, "job": job}


def discard_library_file(session, file_id: int) -> tuple[bool, str]:
    lf = session.get(LibraryFile, file_id)
    if lf is None:
        return False, "Archivo local no encontrado"
    raw_path = getattr(lf, "file_path", None)
    if raw_path:
        p = Path(str(raw_path))
        try:
            if p.exists() and p.is_file():
                p.unlink()
        except OSError as exc:
            return False, f"No se pudo borrar el archivo en disco: {exc}"
    session.delete(lf)
    session.commit()
    return True, "Archivo local desechado y espacio liberado"


def get_download_jobs_summary() -> dict[int, dict[str, Any]]:
    with _LOCK:
        return {k: dict(v) for k, v in _JOBS.items()}
