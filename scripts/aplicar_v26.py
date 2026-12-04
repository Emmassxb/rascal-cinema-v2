from __future__ import annotations

import ast
import sqlite3
from pathlib import Path


def patch_media_py() -> None:
    path = Path("src/rascal/streaming/media.py")
    text = path.read_text(encoding="utf-8")

    if "import shutil" not in text:
        text = text.replace("import json\n", "import json\nimport re\nimport shutil\n", 1)

    if "_parse_ffmpeg_stderr" not in text:
        start = text.find("async def ffprobe(")
        end = text.find("def build_ffmpeg_command(")
        assert start != -1 and end != -1, "No se encontró el bloque ffprobe en media.py"

        replacement = '''_FFMPEG_DUR_RE = re.compile(r"Duration:\\s*(\\d+):(\\d+):(\\d+(?:\\.\\d+)?)")
_FFMPEG_INPUT_RE = re.compile(r"Input #0,\\s*([^,\\s]+)")
_FFMPEG_VIDEO_RE = re.compile(
    r"Stream #\\d+:\\d+[^:]*: Video:\\s*([a-zA-Z0-9_]+)(?:\\s*\\([^)]*\\))?,\\s*([a-zA-Z0-9_]+)(?:\\([^)]*\\))?,\\s*(\\d+)x(\\d+)"
)
_FFMPEG_AUDIO_RE = re.compile(r"Stream #\\d+:\\d+[^:]*: Audio:\\s*([a-zA-Z0-9_]+)")


def _parse_ffmpeg_stderr(stderr_text: str) -> MediaProbe:
    fmt_m = _FFMPEG_INPUT_RE.search(stderr_text)
    dur_m = _FFMPEG_DUR_RE.search(stderr_text)
    vid_m = _FFMPEG_VIDEO_RE.search(stderr_text)
    aud_m = _FFMPEG_AUDIO_RE.search(stderr_text)
    duration_s = None
    if dur_m:
        h, m, s = dur_m.groups()
        duration_s = int(h) * 3600 + int(m) * 60 + float(s)
    return MediaProbe(
        format_name=fmt_m.group(1) if fmt_m else None,
        video_codec=vid_m.group(1).lower() if vid_m else None,
        audio_codec=aud_m.group(1).lower() if aud_m else None,
        pix_fmt=vid_m.group(2).lower() if vid_m else None,
        width=int(vid_m.group(3)) if vid_m else None,
        height=int(vid_m.group(4)) if vid_m else None,
        duration_s=duration_s,
    )


async def ffprobe(url: str, settings: Settings, *, timeout: float = 180.0) -> MediaProbe:
    ffprobe_bin = shutil.which(settings.ffprobe_path)
    if ffprobe_bin:
        cmd = [
            ffprobe_bin, "-v", "error", "-rw_timeout", str(int(settings.stream_piece_timeout_s * 1e6)),
            "-print_format", "json", "-show_format", "-show_streams", url,
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            raise
        if proc.returncode != 0:
            raise RuntimeError(f"ffprobe falló: {stderr.decode(errors='replace').strip()[-500:]}")
        return parse_ffprobe(json.loads(stdout or b"{}"))

    cmd = [
        settings.ffmpeg_path, "-hide_banner", "-nostdin",
        "-rw_timeout", str(int(settings.stream_piece_timeout_s * 1e6)),
        "-i", url,
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise
    err_txt = stderr.decode(errors="replace")
    probe = _parse_ffmpeg_stderr(err_txt)
    if not probe.video_codec and not probe.format_name:
        raise RuntimeError(f"ffmpeg probe falló: {err_txt.strip()[-500:]}")
    return probe


'''
        text = text[:start] + replacement + text[end:]

    ast.parse(text)
    path.write_text(text, encoding="utf-8")
    print("[OK 1/5] media.py actualizado (respaldo ffprobe con ffmpeg.exe)")


def patch_streaming_and_player() -> None:
    api_path = Path("src/rascal/streaming/api.py")
    api_txt = api_path.read_text(encoding="utf-8")

    old_load = '''            if source.episode_id is not None:
                episode = session.get(Episode, source.episode_id)
                if episode is not None:
                    title = f"{title} · T{episode.season.season_number}E{episode.episode_number}" + (
                        f" · {episode.title}" if episode.title else ""
                    )
            plan = providers.plan(source)
            return {
                "spec": _spec_from(source) if source.is_p2p else None,
                "is_p2p": source.is_p2p,
                "plan": plan,
                "movie_id": source.movie_id,
                "episode_id": source.episode_id,'''

    new_load = '''            season_num = episode_num = None
            if source.episode_id is not None:
                episode = session.get(Episode, source.episode_id)
                if episode is not None:
                    season_num = episode.season.season_number
                    episode_num = episode.episode_number
                    title = f"{title} · T{season_num}E{episode_num}" + (
                        f" · {episode.title}" if episode.title else ""
                    )
            plan = providers.plan(source)
            return {
                "spec": _spec_from(source) if source.is_p2p else None,
                "is_p2p": source.is_p2p,
                "plan": plan,
                "movie_id": source.movie_id,
                "episode_id": source.episode_id,
                "season_number": season_num,
                "episode_number": episode_num,'''

    if '"season_number": season_num' not in api_txt:
        assert old_load in api_txt, "No se encontró _load_source en streaming/api.py"
        api_txt = api_txt.replace(old_load, new_load, 1)

    api_txt = api_txt.replace(
        '                mode = guess_mode_from_container(info["container"])\n'
        '                if mode is PlaybackMode.UNKNOWN:\n'
        '                    mode = PlaybackMode.DIRECT',
        '                mode = guess_mode_from_container(info["container"])\n'
        '                if mode is PlaybackMode.UNKNOWN:\n'
        '                    mode = PlaybackMode.REMUX',
        1,
    )

    api_txt = api_txt.replace(
        '            # Subtítulos de add-ons: sólo películas. En capítulos, movie_id es la serie y daría pistas erróneas.\n'
        '            "movieId": None if target.is_episode else target.movie_id,',
        '            "movieId": target.movie_id,\n'
        '            "season": info.get("season_number"),\n'
        '            "episode": info.get("episode_number"),',
        1,
    )

    ast.parse(api_txt)
    api_path.write_text(api_txt, encoding="utf-8")

    player_path = Path("src/rascal/streaming/templates/player.html")
    player_txt = player_path.read_text(encoding="utf-8")

    old_subs = '''  function loadAddonSubtitles() {
    if (!cfg.movieId) { return; }
    fetch("/api/addons/subtitles/" + cfg.movieId, { credentials: "same-origin", headers: { Accept: "application/json" } })'''

    new_subs = '''  function loadAddonSubtitles() {
    if (!cfg.movieId) { return; }
    var qs = (cfg.season != null && cfg.episode != null) ? ("?season=" + encodeURIComponent(cfg.season) + "&episode=" + encodeURIComponent(cfg.episode)) : "";
    fetch("/api/addons/subtitles/" + cfg.movieId + qs, { credentials: "same-origin", headers: { Accept: "application/json" } })'''

    if old_subs in player_txt:
        player_txt = player_txt.replace(old_subs, new_subs, 1)

    player_txt = player_txt.replace(
        "usesFfmpeg(s.playback_mode) !== usesFfmpeg(cfg.mode) && !switched",
        "s.playback_mode !== cfg.mode && !switched",
        1,
    )

    player_path.write_text(player_txt, encoding="utf-8")
    print("[OK 2/5] streaming/api.py y player.html actualizados")


def patch_addons() -> None:
    streams_code = '''from __future__ import annotations

import hashlib
import re
import time
from urllib.parse import quote

import httpx
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from rascal.data.models import Episode, MediaSource, Movie, User

_COOLDOWN: dict[tuple[int, int | None], float] = {}
COOLDOWN_SECONDS = 900


def _resolve_enum(col, prefs: list[str]) -> str:
    enums = getattr(col.type, "enums", None)
    if not enums:
        return prefs[0].lower()
    up = {e.upper(): e for e in enums}
    for p in prefs:
        if p.upper() in up:
            return up[p.upper()]
    return enums[0]


def _detect_quality(txt: str) -> str:
    u = txt.upper()
    if "2160P" in u or "4K" in u:
        return "4K"
    if "1080P" in u:
        return "1080p"
    if "720P" in u:
        return "720p"
    if "480P" in u:
        return "480p"
    return "1080p"


def _detect_lang(txt: str) -> str:
    u = txt.upper()
    if "LATINO" in u or "LAT" in u or "🇲🇽" in txt:
        return "Español Latino"
    if "CASTELLANO" in u or "🇪🇸" in txt:
        return "Castellano"
    if "DUAL" in u or "MULTI" in u:
        return "Dual"
    if "ENGLISH" in u or "ENG" in u or "🇬🇧" in txt or "🇺🇸" in txt:
        return "Inglés"
    return "Original"


def _detect_playback_mode(txt: str, direct_url: str | None) -> str:
    if direct_url:
        return "direct"
    u = txt.upper()
    if any(tok in u for tok in ("EAC3", "AC3", "DTS", "TRUEHD", "FLAC", "DDP5", "DD5")):
        return "remux_audio"
    if any(tok in u for tok in (".MP4", ".WEBM", ".MOV")) and ".MKV" not in u:
        return "direct"
    return "remux"


def _extract_seeds(txt: str) -> int:
    m = re.search(r"(?:👤|seeders?[:\\s]*)\\s*(\\d+)", txt, re.IGNORECASE)
    return int(m.group(1)) if m else 0


def _extract_size(txt: str) -> str:
    m = re.search(r"(\\d+(?:[.,]\\d+)?\\s*[GMK]B)", txt, re.IGNORECASE)
    return m.group(1).upper() if m else ""


def _get_enabled_addons(session) -> list[tuple[str, str]]:
    cols_info = session.execute(text("PRAGMA table_info(stremio_addons)")).fetchall()
    col_names = [row[1] for row in cols_info]
    if not col_names:
        return []
    url_col = next((c for c in ("base_url", "manifest_url", "url") if c in col_names), None)
    if not url_col:
        return []
    name_col = "name" if "name" in col_names else url_col
    where_clause = "WHERE is_enabled = 1" if "is_enabled" in col_names else ""
    rows = session.execute(text(f"SELECT {name_col}, {url_col} FROM stremio_addons {where_clause}")).fetchall()
    addons: list[tuple[str, str]] = []
    for name, raw_url in rows:
        if not raw_url:
            continue
        clean = str(raw_url).split("?")[0].strip()
        if clean.endswith("/manifest.json"):
            clean = clean[: -len("/manifest.json")]
        clean = clean.rstrip("/")
        if clean.startswith(("http://", "https://")):
            addons.append((str(name or "Add-on"), clean))
    return addons


def fetch_and_save_movie_streams(
    session,
    movie: Movie,
    *,
    episode: Episode | None = None,
    max_sources: int = 5,
    only_missing: bool = True,
    force: bool = False,
) -> int:
    mid = int(movie.id)
    ep_id = int(episode.id) if episode is not None else None

    if only_missing:
        q = select(MediaSource.id).where(MediaSource.movie_id == mid)
        q = q.where(MediaSource.episode_id == ep_id) if ep_id is not None else q.where(MediaSource.episode_id.is_(None))
        if session.scalar(q.limit(1)) is not None:
            return 0

    now = time.time()
    cache_key = (mid, ep_id)
    if not force and (now - _COOLDOWN.get(cache_key, 0)) < COOLDOWN_SECONDS:
        return 0
    _COOLDOWN[cache_key] = now

    addons = _get_enabled_addons(session)
    if not addons:
        return 0

    base_ids: list[str] = []
    if getattr(movie, "imdb_id", None):
        base_ids.append(str(movie.imdb_id).strip())
    if getattr(movie, "tmdb_id", None):
        base_ids.append(f"tmdb:{int(movie.tmdb_id)}")
    if not base_ids:
        return 0

    is_series = bool(getattr(movie, "is_series", False))
    if is_series and episode is None:
        return 0

    media_type = "series" if is_series else "movie"
    if is_series and episode is not None:
        s_num = int(getattr(episode, "season_number", None) or episode.season.season_number)
        e_num = int(episode.episode_number)
        ext_ids = [f"{bid}:{s_num}:{e_num}" for bid in base_ids]
    else:
        ext_ids = base_ids

    candidates: list[dict] = []
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0",
        "Accept": "application/json",
    }

    for addon_name, base_url in addons:
        for ext_id in ext_ids:
            endpoint = f"{base_url}/stream/{media_type}/{quote(ext_id, safe=':')}.json"
            try:
                resp = httpx.get(endpoint, timeout=12.0, follow_redirects=True, headers=headers)
                if resp.status_code != 200:
                    continue
                payload = resp.json()
            except Exception:
                continue

            streams = payload.get("streams") or []
            if not streams:
                continue

            for st in streams:
                raw_name = str(st.get("name") or "")
                raw_title = str(st.get("title") or st.get("description") or "")
                hints = st.get("behaviorHints") if isinstance(st.get("behaviorHints"), dict) else {}
                filename = str(hints.get("filename") or "")
                full_txt = f"{raw_name} {raw_title} {filename}".strip()

                direct_url = str(st.get("url") or "").strip()
                info_hash = str(st.get("infoHash") or "").strip().lower()
                file_idx = st.get("fileIdx")

                if not direct_url.startswith(("http://", "https://")) and not info_hash:
                    continue

                quality = _detect_quality(full_txt)
                lang = _detect_lang(full_txt)
                seeds = _extract_seeds(full_txt)
                size_lbl = _extract_size(full_txt)
                valid_url = direct_url if direct_url.startswith(("http://", "https://")) else None
                pb_mode = _detect_playback_mode(full_txt, valid_url)

                lang_score = 3 if lang == "Español Latino" else (2 if lang in ("Dual", "Castellano") else 1)
                qual_score = 3 if quality == "1080p" else (2 if quality == "4K" else 1)
                score = (lang_score * 10000) + (qual_score * 1000) + seeds

                candidates.append({
                    "score": score,
                    "addon": addon_name,
                    "direct_url": valid_url,
                    "info_hash": info_hash or None,
                    "file_idx": int(file_idx) if file_idx is not None else None,
                    "file_path": filename or None,
                    "sources": st.get("sources") or [],
                    "quality": quality,
                    "lang": lang,
                    "size": size_lbl,
                    "seeds": seeds,
                    "playback_mode": pb_mode,
                })
            break

    if not candidates:
        return 0

    candidates.sort(key=lambda x: x["score"], reverse=True)
    table = MediaSource.__table__
    cols = {c.name for c in table.columns}
    admin = session.scalar(select(User).where(User.username == "emmassxb")) or session.scalar(select(User))
    admin_id = int(admin.id) if admin else None
    created = 0

    for c in candidates:
        if created >= max_sources:
            break
        stream_url = c["direct_url"]
        info_hash = c["info_hash"]
        url_hash = hashlib.sha256(stream_url.encode("utf-8")).hexdigest() if stream_url else None

        exists_q = select(MediaSource.id).where(MediaSource.movie_id == mid)
        if url_hash and "url_hash" in cols:
            exists_q = exists_q.where(MediaSource.url_hash == url_hash)
        elif info_hash and "info_hash" in cols:
            exists_q = exists_q.where(MediaSource.info_hash == info_hash)
        if session.scalar(exists_q) is not None:
            continue

        magnet_uri = None
        if info_hash and not stream_url:
            dn = quote(str(movie.title or info_hash))
            trackers = "".join(
                f"&tr={quote(s.replace('tracker:', ''))}"
                for s in c["sources"]
                if isinstance(s, str) and s.startswith("tracker:")
            )
            magnet_uri = f"magnet:?xt=urn:btih:{info_hash}&dn={dn}{trackers}"

        extra = f" · {c['size']}" if c["size"] else ""
        seeds_txt = f" · 👤{c['seeds']}" if c["seeds"] else ""
        label = f"{c['quality']} · {c['lang']}{extra}{seeds_txt} [{c['addon']}]"

        kind_prefs = (
            (["HLS", "M3U8", "URL"] if ".m3u8" in stream_url.lower() else ["URL", "DIRECT_URL", "HTTP", "STREAM"])
            if stream_url
            else ["MAGNET", "TORRENT", "P2P"]
        )

        data = {
            "movie_id": mid,
            "episode_id": ep_id,
            "kind": _resolve_enum(table.c.kind, kind_prefs),
            "label": label[:180],
            "audio_language": c["lang"],
            "quality": c["quality"],
            "magnet_uri": magnet_uri,
            "info_hash": info_hash,
            "stream_url": stream_url,
            "url_hash": url_hash,
            "file_index": c["file_idx"],
            "file_path": c["file_path"],
            "playback_mode": _resolve_enum(table.c.playback_mode, [c["playback_mode"], "REMUX", "UNKNOWN"]),
            "status": _resolve_enum(table.c.status, ["PENDING"]),
            "rights_statement": f"Obtenido vía add-on {c['addon']}",
            "added_by_id": admin_id,
        }
        try:
            with session.begin_nested():
                session.add(MediaSource(**{k: v for k, v in data.items() if k in cols and v is not None}))
                session.flush()
            created += 1
        except IntegrityError:
            continue

    if created:
        session.commit()
    return created
'''
    ast.parse(streams_code)
    Path("src/rascal/providers/addon_streams.py").write_text(streams_code, encoding="utf-8")

    svc_path = Path("src/rascal/domain/services/addons.py")
    svc_txt = svc_path.read_text(encoding="utf-8")
    dup_block = (
        '        if self.session.scalar(select(StremioAddon.id).where(StremioAddon.base_url == base)) is not None:\n'
        '            raise CatalogError("Ya hay un add-on registrado en ese mismo servidor.")\n'
    )
    if dup_block in svc_txt:
        svc_txt = svc_txt.replace(dup_block, "", 1)
    ast.parse(svc_txt)
    svc_path.write_text(svc_txt, encoding="utf-8")
    print("[OK 3/5] addon_streams.py y domain/services/addons.py actualizados")


def patch_web_and_templates() -> None:
    web_path = Path("src/rascal/web.py")
    web_txt = web_path.read_text(encoding="utf-8")

    if "PlaybackMode" not in web_txt:
        web_txt = web_txt.replace(
            "from rascal.data.enums import ColorKind, CreditRole, MediaType, Role, SourceStatus",
            "from rascal.data.enums import ColorKind, CreditRole, MediaType, PlaybackMode, Role, SourceStatus",
            1,
        )

    if "local_file: int | None = None" not in web_txt:
        web_txt = web_txt.replace(
            '        source: int | None = None,\n'
            '        play: str = "",\n'
            '        season: int | None = None,\n'
            '        episode: int | None = None,',
            '        source: int | None = None,\n'
            '        local_file: int | None = None,\n'
            '        play: str = "",\n'
            '        season: int | None = None,\n'
            '        episode: int | None = None,',
            1,
        )

    old_sources = '''            try:
                from rascal.providers.addon_streams import fetch_and_save_movie_streams
                if fetch_and_save_movie_streams(session, movie, only_missing=True):
                    session.expire(movie, ["sources"])
            except Exception as _e:
                print("[ADDON ERROR]", _e, flush=True)
            sources = list(movie.sources)
            if movie.is_series:
                series_q = SeriesQueries(session)
                if episode is not None:
                    found = series_q.episode(episode)
                    if found and found[1].series_id == movie.id:
                        season = found[1].season_number
                    else:
                        episode = None
                seasons = movie.seasons
                selected_season = next((x for x in seasons if x.season_number == season), None) or next(
                    (x for x in seasons if x.season_number > 0), seasons[0] if seasons else None
                )
                if selected_season is not None:
                    episodes = series_q.episodes(selected_season.id, include_disabled_sources=can_edit)
                    selected_episode = next((e for e in episodes if e.id == episode), None)
                sources = (
                    queries.title_sources(movie.id, movie.owner_id, episode_id=selected_episode.id)
                    if selected_episode else []
                )'''

    new_sources = '''            if not movie.is_series:
                try:
                    from rascal.providers.addon_streams import fetch_and_save_movie_streams
                    if fetch_and_save_movie_streams(session, movie, only_missing=True):
                        session.expire(movie, ["sources"])
                except Exception as _e:
                    print("[ADDON ERROR]", _e, flush=True)
            sources = list(movie.sources)
            if movie.is_series:
                series_q = SeriesQueries(session)
                if episode is not None:
                    found = series_q.episode(episode)
                    if found and found[1].series_id == movie.id:
                        season = found[1].season_number
                    else:
                        episode = None
                seasons = movie.seasons
                selected_season = next((x for x in seasons if x.season_number == season), None) or next(
                    (x for x in seasons if x.season_number > 0), seasons[0] if seasons else None
                )
                if selected_season is not None:
                    episodes = series_q.episodes(selected_season.id, include_disabled_sources=can_edit)
                    selected_episode = next((e for e in episodes if e.id == episode), None)
                if selected_episode is not None:
                    try:
                        from rascal.providers.addon_streams import fetch_and_save_movie_streams
                        fetch_and_save_movie_streams(session, movie, episode=selected_episode, only_missing=True)
                    except Exception as _e:
                        print("[ADDON SERIES ERROR]", _e, flush=True)
                sources = (
                    queries.title_sources(movie.id, movie.owner_id, episode_id=selected_episode.id)
                    if selected_episode else []
                )'''

    if "ADDON SERIES ERROR" not in web_txt:
        assert old_sources in web_txt, "No se encontró el bloque sources en web.py"
        web_txt = web_txt.replace(old_sources, new_sources, 1)

    old_player = '''            player_src = stream_err = None
            plan = ctx.providers.plan(selected_source) if selected_source is not None else None
            if play.lower()'''

    new_player = '''            lf_stmt = select(LibraryFile).where(LibraryFile.movie_id == movie.id).order_by(LibraryFile.id)
            if movie.is_series and selected_episode is not None:
                lf_stmt = lf_stmt.where(
                    LibraryFile.season_number == selected_episode.season_number,
                    LibraryFile.episode_number == selected_episode.episode_number,
                )
            elif movie.is_series:
                lf_stmt = lf_stmt.where(LibraryFile.id == -1)
            local_files = list(session.scalars(lf_stmt))
            selected_local = next((lf for lf in local_files if lf.id == local_file), None)

            player_src = stream_err = None
            plan = ctx.providers.plan(selected_source) if selected_source is not None else None
            if selected_local is not None:
                if viewer is None:
                    stream_err = "Inicia sesión para reproducir archivos locales."
                else:
                    player_src = f"/player/local/{selected_local.id}"
            elif play.lower()'''

    if "selected_local = next" not in web_txt:
        assert old_player in web_txt, "No se encontró el bloque player_src en web.py"
        web_txt = web_txt.replace(old_player, new_player, 1)

    if "local_files=local_files" not in web_txt:
        web_txt = web_txt.replace(
            "                sources=sources,\n                selected_source=selected_source,",
            "                sources=sources,\n                local_files=local_files,\n                selected_local=selected_local,\n                selected_source=selected_source,",
            1,
        )

    local_routes = '''    def _resolve_local_library_path(session: Any, file_id: int) -> tuple[LibraryFile, Path]:
        item = session.get(LibraryFile, file_id)
        library = session.get(MediaLibrary, item.library_id) if item else None
        if item is None or library is None or not library.is_enabled:
            raise HTTPException(status_code=404, detail="Archivo no encontrado")
        try:
            path = resolve_inside(validate_library_root(library.folder_path), item.relative_path)
        except UnsafePath as exc:
            raise HTTPException(status_code=404, detail="Archivo no disponible") from exc
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Archivo no existe en disco")
        return item, path

    def _find_local_subtitles(video_path: Path) -> list[Path]:
        parent = video_path.parent
        if not parent.is_dir():
            return []
        stem = video_path.stem.lower()
        exact, others = [], []
        for p in sorted(parent.iterdir()):
            if p.is_file() and p.suffix.lower() in (".srt", ".vtt"):
                (exact if p.stem.lower().startswith(stem) else others).append(p)
        return (exact or others)[:10]

    @router.get("/remux/local/{file_id}")
    async def remux_library_file(request: Request, file_id: int, start: float = 0.0):
        with session_scope(factory) as session:
            if current_viewer(request, session) is None:
                return JSONResponse({"error": "Inicia sesión."}, status_code=401)
            _, path = _resolve_local_library_path(session, file_id)
        from rascal.streaming.media import build_ffmpeg_command, ffmpeg_stream
        cmd = build_ffmpeg_command(cfg, str(path), PlaybackMode.REMUX_AUDIO, start_s=max(0.0, float(start)))
        return StreamingResponse(
            ffmpeg_stream(cmd),
            media_type="video/mp4",
            headers={"Cache-Control": "private, no-store"},
        )

    @router.get("/subtitles/local/{file_id}/{idx}")
    def local_library_subtitle(request: Request, file_id: int, idx: int):
        with session_scope(factory) as session:
            if current_viewer(request, session) is None:
                return JSONResponse({"error": "Inicia sesión."}, status_code=401)
            _, path = _resolve_local_library_path(session, file_id)
        subs = _find_local_subtitles(path)
        if idx < 0 or idx >= len(subs):
            raise HTTPException(status_code=404, detail="Subtítulo no encontrado")
        return Response(
            content=webvtt_bytes(subs[idx].read_bytes()),
            media_type="text/vtt; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    @router.get("/player/local/{file_id}", response_class=HTMLResponse)
    def local_library_player(request: Request, file_id: int, t: float = 0.0):
        with session_scope(factory) as session:
            if current_viewer(request, session) is None:
                raise HTTPException(status_code=401, detail="Inicia sesión")
            item, path = _resolve_local_library_path(session, file_id)
            movie = session.get(Movie, item.movie_id) if item.movie_id else None
            title = f"{movie.title} · {path.name}" if movie else path.name
            movie_id = movie.id if movie else None
        needs_remux = path.suffix.lower() in (".mkv", ".avi", ".ts", ".m2ts", ".mov")
        subs_paths = _find_local_subtitles(path)
        subtitles = [
            {
                "url": f"/subtitles/local/{file_id}/{idx}",
                "srclang": "es" if any(k in sp.stem.lower() for k in ("es", "spa", "lat", "cast")) else "und",
                "label": sp.stem,
            }
            for idx, sp in enumerate(subs_paths)
        ]
        config = {
            "sourceId": file_id,
            "mode": "remux_audio" if needs_remux else "direct",
            "sourceType": "direct_url",
            "isP2P": False,
            "streamUrl": f"/stream/local/{file_id}",
            "remuxUrl": f"/remux/local/{file_id}?t=1",
            "statusUrl": None,
            "mime": "video/mp4",
            "durationS": None,
            "startAt": max(0.0, float(t)),
            "alternatives": [],
            "subtitles": subtitles,
            "movieId": movie_id,
            "season": item.season_number,
            "episode": item.episode_number,
        }
        import html as _html
        from importlib import resources as _res
        from string import Template as _Tpl
        tpl = _Tpl(_res.files("rascal.streaming").joinpath("templates/player.html").read_text(encoding="utf-8"))
        page = tpl.safe_substitute(
            title=_html.escape(title),
            config_json=json.dumps(config).replace("</", "<\\/"),
            nonce="rascal",
        )
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

'''

    if "/player/local/{file_id}" not in web_txt:
        anchor = '    @router.get("/api/addons/subtitles/{movie_id}")'
        assert anchor in web_txt, "No se encontró el ancla /api/addons/subtitles en web.py"
        web_txt = web_txt.replace(anchor, local_routes + anchor, 1)

    ast.parse(web_txt)
    web_path.write_text(web_txt, encoding="utf-8")

    movie_tpl = Path("src/rascal/templates/web/movie.html")
    m_txt = movie_tpl.read_text(encoding="utf-8")
    local_ui = '''    {% if local_files %}
      <h4 style="margin:14px 0 8px;">Archivos en biblioteca local</h4>
      <div class="table-responsive" style="margin-bottom:14px;">
        <table class="sources-table">
          <thead><tr><th>Archivo</th><th>Calidad</th><th>Idioma</th><th>Tamaño</th><th>Acciones</th></tr></thead>
          <tbody>
            {% for lf in local_files %}
              <tr{% if selected_local and lf.id == selected_local.id %} class="is-selected"{% endif %}>
                <td><strong>{{ lf.relative_path }}</strong><div class="muted small">{{ 'Remux FFmpeg' if lf.relative_path.lower().endswith(('.mkv', '.avi', '.ts')) else 'Directo HTML5' }}</div></td>
                <td>{{ lf.quality or '—' }}</td>
                <td>{{ lf.audio_language or '—' }}</td>
                <td>{{ fmt_bytes(lf.size_bytes) }}</td>
                <td class="actions">{% if viewer %}<a class="btn btn-sm" href="/movie/{{ movie.slug }}?local_file={{ lf.id }}{{ episode_qs }}#p2p">▶ Reproducir local</a>{% else %}<a class="btn btn-secondary btn-sm" href="/login">Inicia sesión</a>{% endif %}</td>
              </tr>
            {% endfor %}
          </tbody>
        </table>
      </div>
    {% endif %}

    {% if sources %}'''
    if "Archivos en biblioteca local" not in m_txt:
        assert "    {% if sources %}" in m_txt, "No se encontró el bloque sources en movie.html"
        m_txt = m_txt.replace("    {% if sources %}", local_ui, 1)
    movie_tpl.write_text(m_txt, encoding="utf-8")

    partner_tpl = Path("src/rascal/templates/web/partner_list.html")
    p_txt = partner_tpl.read_text(encoding="utf-8")
    old_p = (
        '  <p class="muted small">Registra un add-on con la URL de su <code>manifest.json</code>. Rascal sólo consulta\n'
        '    <strong>subtítulos</strong>. Los recursos <em>stream</em> no se consultan ni se reproducen.</p>'
    )
    new_p = (
        '  <p class="muted small">Registra un add-on compatible con Stremio mediante la URL de su <code>manifest.json</code>.\n'
        '    Rascal consulta <strong>streams</strong> y <strong>subtítulos</strong> de todos los add-ons activos.</p>'
    )
    if old_p in p_txt:
        p_txt = p_txt.replace(old_p, new_p, 1)
    partner_tpl.write_text(p_txt, encoding="utf-8")
    print("[OK 4/5] web.py, movie.html y partner_list.html actualizados")


def migrate_db() -> None:
    db_path = Path("var/rascal.db")
    if not db_path.exists():
        print("[OK 5/5] var/rascal.db aún no existe; se inicializará al arrancar")
        return
    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    cur.execute(
        """
        UPDATE media_sources
        SET playback_mode = CASE
            WHEN UPPER(COALESCE(label, '') || ' ' || COALESCE(file_path, '')) LIKE '%EAC3%'
              OR UPPER(COALESCE(label, '') || ' ' || COALESCE(file_path, '')) LIKE '%AC3%'
              OR UPPER(COALESCE(label, '') || ' ' || COALESCE(file_path, '')) LIKE '%DTS%'
              OR UPPER(COALESCE(label, '') || ' ' || COALESCE(file_path, '')) LIKE '%TRUEHD%'
            THEN 'remux_audio'
            ELSE 'remux'
        END
        WHERE playback_mode = 'unknown'
          AND kind IN ('magnet', 'torrent_file')
        """
    )
    p2p_count = cur.rowcount
    cur.execute(
        """
        UPDATE media_sources
        SET playback_mode = 'direct'
        WHERE playback_mode = 'unknown'
          AND kind IN ('direct_url', 'hls')
        """
    )
    direct_count = cur.rowcount
    conn.commit()
    conn.close()
    print(f"[OK 5/5] Base de datos migrada ({p2p_count} P2P -> remux/remux_audio, {direct_count} directas)")


if __name__ == "__main__":
    patch_media_py()
    patch_streaming_and_player()
    patch_addons()
    patch_web_and_templates()
    migrate_db()
    print("\n[LISTO] Todos los parches aplicados sin errores.")