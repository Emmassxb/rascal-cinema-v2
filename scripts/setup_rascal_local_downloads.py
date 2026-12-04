from __future__ import annotations

import ast
import re
from pathlib import Path


def patch_media_hls() -> None:
    path = Path("src/rascal/streaming/media.py")
    txt = path.read_text(encoding="utf-8")

    if "input_url.startswith(" not in txt:
        target = '    cmd += ["-i", input_url, "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]'
        replacement = '''    if input_url.startswith(("http://", "https://")) and "127.0.0.1" not in input_url and "localhost" not in input_url:
        cmd += [
            "-user_agent",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "-referer",
            "https://9xbud.com/",
            "-headers",
            "Origin: https://9xbud.com\\r\\n",
            "-extension_picky",
            "0",
        ]
        if not input_url.lower().split("?", 1)[0].endswith(".m3u8"):
            cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"]
    cmd += ["-i", input_url, "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]'''
        assert target in txt, "No se encontró build_ffmpeg_command en media.py"
        txt = txt.replace(target, replacement, 1)

    if '"-extension_picky", "0"' not in txt:
        txt = txt.replace('cmd += ["-i", input_url,', 'cmd += ["-extension_picky", "0", "-i", input_url,', 1)

    ast.parse(txt)
    path.write_text(txt, encoding="utf-8")
    print("[OK 1/4] media.py listo (HLS sin extensión + encabezados HTTP)")


def create_local_download_manager() -> None:
    mgr_path = Path("src/rascal/streaming/local_downloads.py")
    code = '''from __future__ import annotations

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
    clean = re.sub(r"[^\\w\\-. ]+", "_", title or "pelicula").strip("._ ")
    clean = re.sub(r"\\s+", "_", clean)[:90] or f"pelicula_{source_id}"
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
                    "Origin: https://9xbud.com\\r\\n",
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
'''
    ast.parse(code)
    mgr_path.write_text(code, encoding="utf-8")
    print("[OK 2/4] streaming/local_downloads.py creado")


def patch_web_routes() -> None:
    web_path = Path("src/rascal/web.py")
    wt = web_path.read_text(encoding="utf-8")

    if "/sources/{source_id}/download-local" not in wt:
        m = re.search(r"^(?P<indent>[ \t]*)@router\.post\([\"']/partner/addons/sync-catalogs[\"']\)", wt, re.MULTILINE)
        assert m, "No se encontró @router.post('/partner/addons/sync-catalogs') en web.py"
        ind = m.group("indent")
        routes_block = (
            f'{ind}@router.post("/sources/{{source_id}}/download-local")\n'
            f'{ind}def source_download_local(request: Request, source_id: int):\n'
            f'{ind}    with session_scope(factory) as session:\n'
            f'{ind}        viewer = current_viewer(request, session)\n'
            f'{ind}        if not viewer:\n'
            f'{ind}            return RedirectResponse("/login", status_code=303)\n'
            f'{ind}        src = session.get(MediaSource, source_id)\n'
            f'{ind}        if src is None:\n'
            f'{ind}            return RedirectResponse("/", status_code=303)\n'
            f'{ind}        movie = session.get(Movie, src.movie_id)\n'
            f'{ind}        slug = movie.slug if movie else ""\n'
            f'{ind}    from rascal.streaming.local_downloads import start_source_download\n'
            f'{ind}    res = start_source_download(factory, cfg, source_id)\n'
            f'{ind}    msg = res.get("job", {{}}).get("message") or res.get("error") or "Descarga iniciada"\n'
            f'{ind}    return RedirectResponse(f"/movie/{{slug}}?msg=" + quote(str(msg)), status_code=303)\n\n'
            f'{ind}@router.post("/library-files/{{file_id}}/discard")\n'
            f'{ind}def library_file_discard(request: Request, file_id: int):\n'
            f'{ind}    with session_scope(factory) as session:\n'
            f'{ind}        viewer = current_viewer(request, session)\n'
            f'{ind}        if not viewer:\n'
            f'{ind}            return RedirectResponse("/login", status_code=303)\n'
            f'{ind}        lf = session.get(LibraryFile, file_id)\n'
            f'{ind}        slug = ""\n'
            f'{ind}        if lf is not None and getattr(lf, "movie_id", None):\n'
            f'{ind}            mov = session.get(Movie, lf.movie_id)\n'
            f'{ind}            slug = mov.slug if mov else ""\n'
            f'{ind}        from rascal.streaming.local_downloads import discard_library_file\n'
            f'{ind}        ok, msg = discard_library_file(session, file_id)\n'
            f'{ind}    param = "msg" if ok else "err"\n'
            f'{ind}    dest = f"/movie/{{slug}}?{{param}}=" + quote(msg) if slug else f"/?{{param}}=" + quote(msg)\n'
            f'{ind}    return RedirectResponse(dest, status_code=303)\n\n'
        )
        wt = wt[:m.start()] + routes_block + wt[m.start():]

    ast.parse(wt)
    web_path.write_text(wt, encoding="utf-8")
    print("[OK 3/4] web.py actualizado con rutas de descarga local y desecho")


def patch_movie_template() -> None:
    tpl_path = Path("src/rascal/templates/web/movie.html")
    ht = tpl_path.read_text(encoding="utf-8")

    dl_form = (
        '{% if viewer %}'
        '<form method="post" action="/sources/{{ s.id }}/download-local" style="display:inline;">'
        '<button class="btn btn-secondary btn-sm" type="submit">⬇ Guardar local</button>'
        '</form>'
        '{% endif %}'
    )
    if "/download-local" not in ht:
        target = '<td class="actions"><div class="actions-inner">'
        if target in ht:
            ht = ht.replace(target, target + "\n                  " + dl_form, 1)
        elif "s.id" in ht:
            idx = ht.find("s.id")
            tr_end = ht.find("</tr>", idx)
            if tr_end != -1:
                td_close = ht.rfind("</td>", 0, tr_end)
                if td_close != -1:
                    ht = ht[:td_close] + " " + dl_form + ht[td_close:]

    discard_form = (
        '{% if viewer and lf.id %}'
        '<form method="post" action="/library-files/{{ lf.id }}/discard" style="display:inline;">'
        '<button class="btn btn-secondary btn-sm" type="submit">🗑 Desechar</button>'
        '</form>'
        '{% endif %}'
    )
    if "/discard" not in ht and "lf.id" in ht:
        idx = ht.find("lf.id")
        tr_end = ht.find("</tr>", idx)
        if tr_end != -1:
            td_close = ht.rfind("</td>", 0, tr_end)
            if td_close != -1:
                ht = ht[:td_close] + " " + discard_form + ht[td_close:]

    tpl_path.write_text(ht, encoding="utf-8")
    print("[OK 4/4] movie.html actualizado con botones Guardar local y Desechar")


if __name__ == "__main__":
    patch_media_hls()
    create_local_download_manager()
    patch_web_routes()
    patch_movie_template()
    print("\n[LISTO] Rascal Cinema ya gestiona descargas locales y desechado de archivos.")