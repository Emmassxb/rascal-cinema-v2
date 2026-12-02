import hashlib
import re
import time
from urllib.parse import quote

import httpx
from sqlalchemy import select, text

from rascal.data.models import MediaSource, Movie, User

_COOLDOWN: dict[int, float] = {}
COOLDOWN_SECONDS = 900  # 15 minutos entre consultas por película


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


def _extract_seeds(txt: str) -> int:
    m = re.search(r"(?:👤|seeders?[:\s]*)\s*(\d+)", txt, re.IGNORECASE)
    return int(m.group(1)) if m else 0


def _extract_size(txt: str) -> str:
    m = re.search(r"(\d+(?:[.,]\d+)?\s*[GMK]B)", txt, re.IGNORECASE)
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
    rows = session.execute(
        text(f"SELECT {name_col}, {url_col} FROM stremio_addons {where_clause}")
    ).fetchall()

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
    max_sources: int = 5,
    only_missing: bool = True,
    force: bool = False,
) -> int:
    mid = int(movie.id)

    if only_missing:
        existing = session.scalar(
            select(MediaSource.id).where(MediaSource.movie_id == mid).limit(1)
        )
        if existing is not None:
            return 0

    now = time.time()
    if not force and (now - _COOLDOWN.get(mid, 0)) < COOLDOWN_SECONDS:
        return 0
    _COOLDOWN[mid] = now

    addons = _get_enabled_addons(session)
    if not addons:
        return 0

    ext_ids: list[str] = []
    if getattr(movie, "imdb_id", None):
        ext_ids.append(str(movie.imdb_id).strip())
    if getattr(movie, "tmdb_id", None):
        ext_ids.append(f"tmdb:{int(movie.tmdb_id)}")
    if not ext_ids:
        return 0

    media_type = (
        "series"
        if getattr(movie, "is_series", False)
        else "movie"
    )
    candidates: list[dict] = []

    for addon_name, base_url in addons:
        for ext_id in ext_ids:
            endpoint = f"{base_url}/stream/{media_type}/{ext_id}.json"
            try:
                resp = httpx.get(endpoint, timeout=12.0, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0", "Accept": "application/json"})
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
                full_txt = f"{raw_name} {raw_title}".strip()

                direct_url = str(st.get("url") or "").strip()
                info_hash = str(st.get("infoHash") or "").strip().lower()
                file_idx = st.get("fileIdx")

                if not direct_url.startswith(("http://", "https://")) and not info_hash:
                    continue

                quality = _detect_quality(full_txt)
                lang = _detect_lang(full_txt)
                seeds = _extract_seeds(full_txt)
                size_lbl = _extract_size(full_txt)

                lang_score = (
                    3
                    if lang == "Español Latino"
                    else (2 if lang in ("Dual", "Castellano") else 1)
                )
                qual_score = 3 if quality == "1080p" else (2 if quality == "4K" else 1)
                score = (lang_score * 10000) + (qual_score * 1000) + seeds

                candidates.append(
                    {
                        "score": score,
                        "addon": addon_name,
                        "direct_url": direct_url
                        if direct_url.startswith(("http://", "https://"))
                        else None,
                        "info_hash": info_hash or None,
                        "file_idx": int(file_idx) if file_idx is not None else None,
                        "sources": st.get("sources") or [],
                        "quality": quality,
                        "lang": lang,
                        "size": size_lbl,
                        "seeds": seeds,
                    }
                )
            break

    if not candidates:
        return 0

    candidates.sort(key=lambda x: x["score"], reverse=True)
    table = MediaSource.__table__
    cols = {c.name for c in table.columns}
    admin = session.scalar(
        select(User).where(User.username == "emmassxb")
    ) or session.scalar(select(User))
    admin_id = int(admin.id) if admin else None
    created = 0

    for c in candidates:
        if created >= max_sources:
            break

        stream_url = c["direct_url"]
        info_hash = c["info_hash"]
        url_hash = (
            hashlib.sha256(stream_url.encode("utf-8")).hexdigest()
            if stream_url
            else None
        )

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
            (
                ["HLS", "M3U8", "URL"]
                if ".m3u8" in stream_url.lower()
                else ["URL", "DIRECT_URL", "HTTP", "STREAM"]
            )
            if stream_url
            else ["MAGNET", "TORRENT", "P2P"]
        )

        data = {
            "movie_id": mid,
            "kind": _resolve_enum(table.c.kind, kind_prefs),
            "label": label[:180],
            "audio_language": c["lang"],
            "quality": c["quality"],
            "magnet_uri": magnet_uri,
            "info_hash": info_hash,
            "stream_url": stream_url,
            "url_hash": url_hash,
            "file_index": c["file_idx"],
            "status": _resolve_enum(
                table.c.status, ["READY", "ACTIVE", "AVAILABLE", "PENDING"]
            ),
            "rights_statement": f"Obtenido vía add-on {c['addon']}",
            "added_by_id": admin_id,
        }
        session.add(
            MediaSource(**{k: v for k, v in data.items() if k in cols and v is not None})
        )
        created += 1

    if created:
        session.commit()
    return created