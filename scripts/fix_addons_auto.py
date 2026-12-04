from __future__ import annotations

import ast
from pathlib import Path


def patch_media_headers() -> None:
    path = Path("src/rascal/streaming/media.py")
    txt = path.read_text(encoding="utf-8")

    target = '    cmd += ["-i", input_url, "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]'
    replacement = '''    if input_url.startswith(("http://", "https://")) and "127.0.0.1" not in input_url and "localhost" not in input_url:
        cmd += [
            "-user_agent",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        ]
        if not input_url.lower().split("?", 1)[0].endswith(".m3u8"):
            cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"]
    cmd += ["-i", input_url, "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]'''

    if "-user_agent" not in txt:
        assert target in txt, "No se encontró build_ffmpeg_command en media.py"
        txt = txt.replace(target, replacement, 1)
        ast.parse(txt)
        path.write_text(txt, encoding="utf-8")
    print("[OK 1/4] media.py actualizado (User-Agent navegador + reconexión HTTP)")


def patch_addon_streams_and_catalogs() -> None:
    code = '''from __future__ import annotations

import hashlib
import re
import threading
import time
from urllib.parse import quote

import httpx
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from rascal.data.models import Episode, MediaSource, Movie, User

_COOLDOWN: dict[tuple[int, int | None], float] = {}
COOLDOWN_SECONDS = 900  # 15 minutos entre actualizaciones automáticas por título


def clear_addons_cooldown() -> None:
    """Fuerza que la próxima apertura de cualquier ficha reconsulte todos los add-ons."""
    _COOLDOWN.clear()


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
    u = f"{txt} {direct_url or ''}".upper()
    if any(tok in u for tok in ("HEVC", "H265", "H.265", "X265", "10BIT", "10-BIT", "XVID")):
        return "transcode"
    if any(tok in u for tok in ("EAC3", "AC3", "DTS", "TRUEHD", "FLAC", "DDP5", "DD5", ".MKV", ".AVI")):
        return "remux_audio"
    if direct_url:
        return "direct"
    if any(tok in u for tok in (".MP4", ".WEBM", ".MOV")):
        return "direct"
    return "remux"


def _extract_seeds(txt: str) -> int:
    m = re.search(r"(?:👤|seeders?[:\\s]*)\\s*(\\d+)", txt, re.IGNORECASE)
    return int(m.group(1)) if m else 0


def _extract_size(txt: str) -> str:
    m = re.search(r"(\\d+(?:[.,]\\d+)?\\s*[GMK]B)", txt, re.IGNORECASE)
    return m.group(1).upper() if m else ""


def _get_enabled_addons(session) -> list[tuple[str, str, str]]:
    cols_info = session.execute(text("PRAGMA table_info(stremio_addons)")).fetchall()
    col_names = [row[1] for row in cols_info]
    if not col_names:
        return []
    url_col = next((c for c in ("base_url", "manifest_url", "url") if c in col_names), None)
    if not url_col:
        return []
    man_col = "manifest_url" if "manifest_url" in col_names else url_col
    name_col = "name" if "name" in col_names else url_col
    where_clause = "WHERE is_enabled = 1" if "is_enabled" in col_names else ""
    rows = session.execute(
        text(f"SELECT {name_col}, {url_col}, {man_col} FROM stremio_addons {where_clause}")
    ).fetchall()
    addons: list[tuple[str, str, str]] = []
    for name, raw_url, raw_man in rows:
        if not raw_url:
            continue
        clean = str(raw_url).split("?")[0].strip()
        if clean.endswith("/manifest.json"):
            clean = clean[: -len("/manifest.json")]
        clean = clean.rstrip("/")
        manifest_full = str(raw_man or f"{clean}/manifest.json").strip()
        if clean.startswith(("http://", "https://")):
            addons.append((str(name or "Add-on"), clean, manifest_full))
    return addons


def fetch_and_save_movie_streams(
    session,
    movie: Movie,
    *,
    episode: Episode | None = None,
    max_sources: int = 12,
    only_missing: bool = False,
    force: bool = False,
) -> int:
    """Consulta todos los add-ons activos y actualiza automáticamente las fuentes disponibles."""
    mid = int(movie.id)
    ep_id = int(episode.id) if episode is not None else None

    if only_missing and not force:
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

    for addon_name, base_url, _ in addons:
        addon_hits: list[dict] = []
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

                addon_hits.append({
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
        addon_hits.sort(key=lambda x: x["score"], reverse=True)
        candidates.extend(addon_hits[:4])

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
        if ep_id is not None:
            exists_q = exists_q.where(MediaSource.episode_id == ep_id)
        else:
            exists_q = exists_q.where(MediaSource.episode_id.is_(None))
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


def _slugify(text_val: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text_val.lower()).strip("-")
    return s or "titulo"


def sync_addon_catalogs(session, *, max_per_catalog: int = 20) -> int:
    """Importa automáticamente películas y series nuevas desde los catálogos de los add-ons activos."""
    addons = _get_enabled_addons(session)
    if not addons:
        return 0

    table = Movie.__table__
    cols = {c.name for c in table.columns}
    admin = session.scalar(select(User).where(User.username == "emmassxb")) or session.scalar(select(User))
    owner_id = int(admin.id) if admin else None
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0",
        "Accept": "application/json",
    }
    imported = 0

    for _, base_url, manifest_url in addons:
        try:
            m_resp = httpx.get(manifest_url, timeout=8.0, follow_redirects=True, headers=headers)
            if m_resp.status_code != 200:
                continue
            manifest = m_resp.json()
        except Exception:
            continue

        catalogs = manifest.get("catalogs") or []
        for cat in catalogs[:4]:
            ctype = str(cat.get("type") or "")
            cid = str(cat.get("id") or "")
            if ctype not in ("movie", "series") or not cid:
                continue
            cat_url = f"{base_url}/catalog/{ctype}/{quote(cid)}.json"
            try:
                c_resp = httpx.get(cat_url, timeout=10.0, follow_redirects=True, headers=headers)
                if c_resp.status_code != 200:
                    continue
                metas = (c_resp.json().get("metas") or [])[:max_per_catalog]
            except Exception:
                continue

            for meta in metas:
                raw_id = str(meta.get("imdb_id") or meta.get("id") or "").strip()
                title = str(meta.get("name") or "").strip()
                if not title or not raw_id.startswith("tt"):
                    continue

                if "imdb_id" in cols and session.scalar(select(Movie.id).where(Movie.imdb_id == raw_id)) is not None:
                    continue

                rel = str(meta.get("releaseInfo") or "")
                ym = re.search(r"(19\\d{2}|20\\d{2})", rel)
                year = int(ym.group(1)) if ym else None

                base_slug = _slugify(f"{title}-{year}" if year else title)[:90]
                slug = base_slug
                suffix = 2
                while "slug" in cols and session.scalar(select(Movie.id).where(Movie.slug == slug)) is not None:
                    slug = f"{base_slug[:84]}-{suffix}"
                    suffix += 1

                data = {
                    "title": title[:200],
                    "original_title": title[:200],
                    "slug": slug,
                    "imdb_id": raw_id,
                    "media_type": _resolve_enum(table.c.media_type, ["SERIES" if ctype == "series" else "MOVIE"]),
                    "release_year": year,
                    "overview": str(meta.get("description") or "")[:2000] or None,
                    "poster_path": str(meta.get("poster") or "")[:500] or None,
                    "backdrop_path": str(meta.get("background") or "")[:500] or None,
                    "is_published": True,
                    "owner_id": owner_id,
                }
                try:
                    with session.begin_nested():
                        session.add(Movie(**{k: v for k, v in data.items() if k in cols and v is not None}))
                        session.flush()
                    imported += 1
                except IntegrityError:
                    continue

    if imported:
        session.commit()
    return imported


_SYNC_STARTED = False


def start_catalog_auto_sync(factory, interval_s: int = 1800) -> None:
    """Hilo en segundo plano que sincroniza catálogos de add-ons al arrancar y cada 30 min."""
    global _SYNC_STARTED
    if _SYNC_STARTED:
        return
    _SYNC_STARTED = True

    def _worker() -> None:
        time.sleep(10)
        while True:
            try:
                with factory() as session:
                    n = sync_addon_catalogs(session)
                    if n:
                        print(f"[ADDON CATALOG] {n} títulos nuevos importados automáticamente.", flush=True)
            except Exception as exc:
                print("[ADDON CATALOG ERROR]", exc, flush=True)
            time.sleep(interval_s)

    threading.Thread(target=_worker, name="rascal-addon-sync", daemon=True).start()
'''
    ast.parse(code)
    Path("src/rascal/providers/addon_streams.py").write_text(code, encoding="utf-8")
    print("[OK 2/4] addon_streams.py actualizado (refresco automático + sincronización de catálogos)")


def patch_web_and_templates() -> None:
    web_path = Path("src/rascal/web.py")
    wt = web_path.read_text(encoding="utf-8")

    # 1. Añadir parámetro refresh=0 en movie_page y quitar only_missing=True
    if "refresh: int = 0" not in wt:
        wt = wt.replace(
            '        source: int | None = None,\n'
            '        local_file: int | None = None,\n'
            '        play: str = "",',
            '        source: int | None = None,\n'
            '        local_file: int | None = None,\n'
            '        refresh: int = 0,\n'
            '        play: str = "",',
            1,
        )

    wt = wt.replace(
        "if fetch_and_save_movie_streams(session, movie, only_missing=True):",
        "if fetch_and_save_movie_streams(session, movie, only_missing=False, force=bool(refresh)):",
        1,
    )
    wt = wt.replace(
        "fetch_and_save_movie_streams(session, movie, episode=selected_episode, only_missing=True)",
        "fetch_and_save_movie_streams(session, movie, episode=selected_episode, only_missing=False, force=bool(refresh))",
        1,
    )

    # 2. Limpiar cooldown al añadir/activar/eliminar add-on y añadir ruta manual de sincronización de catálogos
    old_add = '''            try:
                AddonService(session, viewer).register(manifest_url.strip()[:1000])
                return RedirectResponse("/partner?msg=" + quote("Add-on registrado y validado"), status_code=303)'''
    new_add = '''            try:
                AddonService(session, viewer).register(manifest_url.strip()[:1000])
                from rascal.providers.addon_streams import clear_addons_cooldown
                clear_addons_cooldown()
                return RedirectResponse("/partner?msg=" + quote("Add-on registrado y validado"), status_code=303)'''
    if "clear_addons_cooldown()" not in wt:
        assert old_add in wt, "No se encontró partner_addon_add en web.py"
        wt = wt.replace(old_add, new_add, 1)

    old_toggle = '''            try:
                AddonService(session, viewer).set_enabled(addon_id, enabled == "1")
                return RedirectResponse("/partner?msg=" + quote("Estado del add-on actualizado"), status_code=303)'''
    new_toggle = '''            try:
                AddonService(session, viewer).set_enabled(addon_id, enabled == "1")
                from rascal.providers.addon_streams import clear_addons_cooldown
                clear_addons_cooldown()
                return RedirectResponse("/partner?msg=" + quote("Estado del add-on actualizado"), status_code=303)'''
    if old_toggle in wt:
        wt = wt.replace(old_toggle, new_toggle, 1)

    sync_route = '''    @router.post("/partner/addons/sync-catalogs")
    def partner_addon_sync_catalogs(request: Request):
        with session_scope(factory) as session:
            viewer = current_viewer(request, session)
            if not viewer or viewer.role not in PARTNER_ROLES:
                return RedirectResponse("/partner", status_code=303)
            try:
                from rascal.providers.addon_streams import clear_addons_cooldown, sync_addon_catalogs
                clear_addons_cooldown()
                added = sync_addon_catalogs(session, max_per_catalog=30)
                return RedirectResponse(
                    "/partner?msg=" + quote(f"Catálogos sincronizados: {added} títulos nuevos importados"),
                    status_code=303,
                )
            except Exception as exc:  # noqa: BLE001
                return RedirectResponse("/partner?err=" + quote(str(exc)), status_code=303)

'''
    if "/partner/addons/sync-catalogs" not in wt:
        wt = wt.replace('    @router.post("/partner/addons/{addon_id}/delete")', sync_route + '    @router.post("/partner/addons/{addon_id}/delete")', 1)

    # 3. Iniciar hilo automático de catálogos al montar web.py
    if "start_catalog_auto_sync" not in wt:
        wt = wt.replace(
            "    app.include_router(router)",
            "    from rascal.providers.addon_streams import start_catalog_auto_sync\n    start_catalog_auto_sync(factory)\n    app.include_router(router)",
            1,
        )

    ast.parse(wt)
    web_path.write_text(wt, encoding="utf-8")

    # 4. Botón manual en movie.html y partner_list.html
    movie_tpl = Path("src/rascal/templates/web/movie.html")
    mt = movie_tpl.read_text(encoding="utf-8")
    if "?refresh=1" not in mt:
        mt = mt.replace(
            '    {% if local_files %}',
            '    {% if viewer %}\n      <div style="margin:8px 0 12px;"><a class="btn btn-secondary btn-sm" href="/movie/{{ movie.slug }}?refresh=1{{ episode_qs }}#p2p">↻ Actualizar fuentes de add-ons</a></div>\n    {% endif %}\n\n    {% if local_files %}',
            1,
        )
        movie_tpl.write_text(mt, encoding="utf-8")

    partner_tpl = Path("src/rascal/templates/web/partner_list.html")
    pt = partner_tpl.read_text(encoding="utf-8")
    if "/partner/addons/sync-catalogs" not in pt:
        pt = pt.replace(
            '    <button class="btn" type="submit">Añadir add-on</button>\n  </form>',
            '    <button class="btn" type="submit">Añadir add-on</button>\n  </form>\n'
            '  <form method="post" action="/partner/addons/sync-catalogs" style="margin-bottom:14px;">\n'
            '    <button class="btn btn-secondary btn-sm" type="submit">↻ Sincronizar catálogos de add-ons ahora</button>\n'
            '  </form>',
            1,
        )
        partner_tpl.write_text(pt, encoding="utf-8")

    print("[OK 3/4] web.py, movie.html y partner_list.html actualizados")


if __name__ == "__main__":
    patch_media_headers()
    patch_addon_streams_and_catalogs()
    patch_web_and_templates()
    print("[OK 4/4] Parche completo aplicado correctamente.")