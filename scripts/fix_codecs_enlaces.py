from __future__ import annotations

import ast
import sqlite3
from pathlib import Path


def patch_config() -> None:
    cfg_path = Path("src/rascal/config.py")
    txt = cfg_path.read_text(encoding="utf-8")
    if "allow_full_transcode: bool = False" in txt:
        txt = txt.replace("allow_full_transcode: bool = False", "allow_full_transcode: bool = True", 1)
        ast.parse(txt)
        cfg_path.write_text(txt, encoding="utf-8")
    print("[OK 1/5] config.py verificado (allow_full_transcode=True)")


def patch_streaming_api() -> None:
    api_path = Path("src/rascal/streaming/api.py")
    txt = api_path.read_text(encoding="utf-8")

    old_remux = '''    @app.get("/remux/{source_id}", dependencies=[Depends(require_play)])
    async def remux(request: Request, source_id: int, start: Annotated[float, Query(ge=0)] = 0.0) -> Response:
        info = await _ensure_running(request, source_id)
        mode: PlaybackMode = info["mode"]
        if mode in (PlaybackMode.UNKNOWN, PlaybackMode.DIRECT):
            mode = PlaybackMode.REMUX  # intento sin recodificar (seguro para H.264/AAC)
        if mode is PlaybackMode.TRANSCODE and not settings.allow_full_transcode:
            raise HTTPException(422, "Transcodificación completa deshabilitada en este servidor")
        if mode is PlaybackMode.UNSUPPORTED:
            raise HTTPException(422, "Formato no reproducible en navegador")
        try:
            await _engine(request).target(source_id, timeout=settings.stream_metadata_timeout_s)
        except MetadataTimeout as exc:
            return JSONResponse({"detail": str(exc)}, status_code=503, headers={"Retry-After": "5"})
        url = (
            f"{settings.streamer_internal_url}/internal/raw/{source_id}"
            f"?token={quote(internal_token(secret, source_id=source_id))}"
        )
        cmd = build_ffmpeg_command(settings, url, mode, start_s=start)
        return StreamingResponse(
            ffmpeg_stream(cmd), media_type="video/mp4",
            headers={"Cache-Control": "no-store", "X-Playback-Mode": mode.value},
        )'''

    new_remux = '''    @app.get("/remux/{source_id}", dependencies=[Depends(require_play)])
    async def remux(
        request: Request,
        source_id: int,
        start: Annotated[float, Query(ge=0)] = 0.0,
        mode: Annotated[str | None, Query()] = None,
    ) -> Response:
        info = await _ensure_running(request, source_id, allow_direct=True)
        pb_mode: PlaybackMode = info["mode"]
        if mode in ("remux", "remux_audio", "transcode"):
            pb_mode = PlaybackMode(mode)
        elif pb_mode in (PlaybackMode.UNKNOWN, PlaybackMode.DIRECT):
            pb_mode = PlaybackMode.REMUX_AUDIO
        if pb_mode is PlaybackMode.UNSUPPORTED:
            pb_mode = PlaybackMode.TRANSCODE
        if info["is_p2p"]:
            try:
                await _engine(request).target(source_id, timeout=settings.stream_metadata_timeout_s)
            except MetadataTimeout as exc:
                return JSONResponse({"detail": str(exc)}, status_code=503, headers={"Retry-After": "5"})
            url = (
                f"{settings.streamer_internal_url}/internal/raw/{source_id}"
                f"?token={quote(internal_token(secret, source_id=source_id))}"
            )
        else:
            url = info["plan"].url
        cmd = build_ffmpeg_command(settings, url, pb_mode, start_s=start)
        return StreamingResponse(
            ffmpeg_stream(cmd), media_type="video/mp4",
            headers={"Cache-Control": "no-store", "X-Playback-Mode": pb_mode.value},
        )'''

    if "allow_direct=True)" not in txt.split('@app.get("/remux/{source_id}"')[1][:600]:
        assert old_remux in txt, "No se encontró la ruta /remux/{source_id} en streaming/api.py"
        txt = txt.replace(old_remux, new_remux, 1)

    old_else = '''        else:
            mode_value, mime, stream_url, status_url = "external", plan.mime, plan.url, None'''

    new_else = '''        else:
            db_mode: PlaybackMode = info["mode"]
            clean_path = plan.url.split("?", 1)[0].lower()
            if db_mode in FFMPEG_MODES:
                mode_value, mime = db_mode.value, "video/mp4"
            elif db_mode is PlaybackMode.UNSUPPORTED or clean_path.endswith((".hevc", ".h265", ".avi", ".wmv", ".flv")):
                mode_value, mime = "transcode", "video/mp4"
            elif clean_path.endswith((".mkv", ".ts", ".m2ts", ".mov")):
                mode_value, mime = "remux_audio", "video/mp4"
            else:
                mode_value, mime = "external", plan.mime
            stream_url, status_url = plan.url, None'''

    if old_else in txt:
        txt = txt.replace(old_else, new_else, 1)

    ast.parse(txt)
    api_path.write_text(txt, encoding="utf-8")
    print("[OK 2/5] streaming/api.py actualizado (FFmpeg habilitado para enlaces directos/HLS)")


def patch_player_html() -> None:
    p_path = Path("src/rascal/streaming/templates/player.html")
    txt = p_path.read_text(encoding="utf-8")

    old_picker = '<span class="field" id="subs-field" hidden><label for="subs">Subtítulos</label><select id="subs"></select></span>'
    new_picker = (
        '<span class="field" id="subs-field" hidden><label for="subs">Subtítulos</label><select id="subs"></select></span>\n'
        '    <span class="field" id="compat-field"><label for="compat">Códec</label><select id="compat">'
        '<option value="auto">Automático</option>'
        '<option value="remux_audio">Remux + Audio AAC</option>'
        '<option value="transcode">Transcodificar H.264</option>'
        '</select></span>'
    )
    if 'id="compat"' not in txt:
        assert old_picker in txt, "No se encontró subs-field en player.html"
        txt = txt.replace(old_picker, new_picker, 1)

    old_set_src = '''  function setSource(startS) {
    if (!usesFfmpeg(cfg.mode)) {
      player.src({ src: cfg.streamUrl, type: cfg.mime });
    } else {
      offset = startS || 0;
      player.src({ src: cfg.remuxUrl + "&start=" + offset, type: "video/mp4" });
    }
    alignAllCues();
  }'''

    new_set_src = '''  function setSource(startS) {
    if (!usesFfmpeg(cfg.mode)) {
      player.src({ src: cfg.streamUrl, type: cfg.mime });
    } else {
      offset = startS || 0;
      var sep = cfg.remuxUrl.indexOf("?") === -1 ? "?" : "&";
      player.src({ src: cfg.remuxUrl + sep + "mode=" + encodeURIComponent(cfg.mode) + "&start=" + offset, type: "video/mp4" });
    }
    alignAllCues();
  }
  if (el("compat")) {
    if (usesFfmpeg(cfg.mode)) { el("compat").value = cfg.mode; }
    el("compat").addEventListener("change", function () {
      var val = el("compat").value;
      if (val === "auto") { return; }
      switched = true;
      cfg.mode = val;
      el("msg").textContent = "Convirtiendo stream con FFmpeg (" + val + ")…";
      player.error(null);
      setSource(position());
      showSeek();
      player.play();
    });
  }'''

    if 'el("compat").addEventListener' not in txt:
        assert old_set_src in txt, "No se encontró setSource en player.html"
        txt = txt.replace(old_set_src, new_set_src, 1)

    old_err = '''  player.on("error", function () {
    if (cfg.mode === "external") {
      el("overlay").classList.add("hidden");
      el("msg").textContent = cfg.sourceType === "hls"
        ? "No se pudo cargar la lista HLS: el servidor de origen debe permitir CORS y el enlace debe seguir vigente."
        : "No se pudo cargar el enlace directo: puede haber caducado, o el formato/códec no es compatible con el navegador.";
      return;
    }
    // P2P: si el navegador no decodifica el contenedor/códec directo, se pasa a remux al vuelo.
    if (!usesFfmpeg(cfg.mode) && !switched) {
      switched = true;
      cfg.mode = "remux";
      el("msg").textContent = "Formato no soportado directamente: usando remux al vuelo.";
      player.error(null);
      setSource(position());
      showSeek();
      player.play();
    }
  });'''

    new_err = '''  player.on("error", function () {
    if (!switched) {
      switched = true;
      cfg.mode = "transcode";
      if (el("compat")) { el("compat").value = "transcode"; }
      el("msg").textContent = "Códec no compatible con el navegador: transcodificando a H.264/AAC al vuelo…";
      player.error(null);
      setSource(position());
      showSeek();
      player.play();
      return;
    }
    el("overlay").classList.add("hidden");
    el("msg").textContent = cfg.sourceType === "hls"
      ? "No se pudo cargar la lista HLS: el enlace puede haber caducado o el servidor bloquea la conexión."
      : "No se pudo reproducir el enlace: puede haber caducado o el origen rechazó la petición.";
  });'''

    if old_err in txt:
        txt = txt.replace(old_err, new_err, 1)

    p_path.write_text(txt, encoding="utf-8")
    print("[OK 3/5] player.html actualizado (fallback automático a H.264/AAC + selector de códec)")


def patch_addon_streams_and_web() -> None:
    s_path = Path("src/rascal/providers/addon_streams.py")
    s_txt = s_path.read_text(encoding="utf-8")

    old_det = '''def _detect_playback_mode(txt: str, direct_url: str | None) -> str:
    if direct_url:
        return "direct"
    u = txt.upper()
    if any(tok in u for tok in ("EAC3", "AC3", "DTS", "TRUEHD", "FLAC", "DDP5", "DD5")):
        return "remux_audio"
    if any(tok in u for tok in (".MP4", ".WEBM", ".MOV")) and ".MKV" not in u:
        return "direct"
    return "remux"'''

    new_det = '''def _detect_playback_mode(txt: str, direct_url: str | None) -> str:
    u = f"{txt} {direct_url or ''}".upper()
    if any(tok in u for tok in ("HEVC", "H265", "H.265", "X265", "10BIT", "10-BIT", "XVID")):
        return "transcode"
    if any(tok in u for tok in ("EAC3", "AC3", "DTS", "TRUEHD", "FLAC", "DDP5", "DD5", ".MKV", ".AVI")):
        return "remux_audio"
    if direct_url:
        return "direct"
    if any(tok in u for tok in (".MP4", ".WEBM", ".MOV")):
        return "direct"
    return "remux"'''

    if old_det in s_txt:
        s_txt = s_txt.replace(old_det, new_det, 1)
        ast.parse(s_txt)
        s_path.write_text(s_txt, encoding="utf-8")

    w_path = Path("src/rascal/web.py")
    w_txt = w_path.read_text(encoding="utf-8")
    old_local_remux = '''    @router.get("/remux/local/{file_id}")
    async def remux_library_file(request: Request, file_id: int, start: float = 0.0):
        with session_scope(factory) as session:
            if current_viewer(request, session) is None:
                return JSONResponse({"error": "Inicia sesión."}, status_code=401)
            _, path = _resolve_local_library_path(session, file_id)
        from rascal.streaming.media import build_ffmpeg_command, ffmpeg_stream
        cmd = build_ffmpeg_command(cfg, str(path), PlaybackMode.REMUX_AUDIO, start_s=max(0.0, float(start)))'''

    new_local_remux = '''    @router.get("/remux/local/{file_id}")
    async def remux_library_file(request: Request, file_id: int, start: float = 0.0, mode: str = "remux_audio"):
        with session_scope(factory) as session:
            if current_viewer(request, session) is None:
                return JSONResponse({"error": "Inicia sesión."}, status_code=401)
            _, path = _resolve_local_library_path(session, file_id)
        from rascal.streaming.media import build_ffmpeg_command, ffmpeg_stream
        pb = PlaybackMode.TRANSCODE if mode == "transcode" else PlaybackMode.REMUX_AUDIO
        cmd = build_ffmpeg_command(cfg, str(path), pb, start_s=max(0.0, float(start)))'''

    if old_local_remux in w_txt:
        w_txt = w_txt.replace(old_local_remux, new_local_remux, 1)
        ast.parse(w_txt)
        w_path.write_text(w_txt, encoding="utf-8")

    print("[OK 4/5] addon_streams.py y web.py actualizados")


def migrate_db_links() -> None:
    db_path = Path("var/rascal.db")
    if not db_path.exists():
        print("[OK 5/5] var/rascal.db aún no existe")
        return
    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    cur.execute(
        """
        UPDATE media_sources
        SET playback_mode = 'transcode'
        WHERE UPPER(COALESCE(label, '') || ' ' || COALESCE(file_path, '') || ' ' || COALESCE(stream_url, ''))
              GLOB '*HEVC*'
           OR UPPER(COALESCE(label, '') || ' ' || COALESCE(file_path, '') || ' ' || COALESCE(stream_url, ''))
              LIKE '%X265%'
           OR UPPER(COALESCE(label, '') || ' ' || COALESCE(file_path, '') || ' ' || COALESCE(stream_url, ''))
              LIKE '%H265%'
           OR UPPER(COALESCE(label, '') || ' ' || COALESCE(file_path, '') || ' ' || COALESCE(stream_url, ''))
              LIKE '%10BIT%'
        """
    )
    t_count = cur.rowcount
    cur.execute(
        """
        UPDATE media_sources
        SET playback_mode = 'remux_audio'
        WHERE playback_mode = 'direct'
          AND (
              UPPER(COALESCE(label, '') || ' ' || COALESCE(file_path, '') || ' ' || COALESCE(stream_url, '')) LIKE '%.MKV%'
              OR UPPER(COALESCE(label, '') || ' ' || COALESCE(file_path, '') || ' ' || COALESCE(stream_url, '')) LIKE '%EAC3%'
              OR UPPER(COALESCE(label, '') || ' ' || COALESCE(file_path, '') || ' ' || COALESCE(stream_url, '')) LIKE '%AC3%'
              OR UPPER(COALESCE(label, '') || ' ' || COALESCE(file_path, '') || ' ' || COALESCE(stream_url, '')) LIKE '%DTS%'
          )
        """
    )
    r_count = cur.rowcount
    conn.commit()
    conn.close()
    print(f"[OK 5/5] Base de datos actualizada ({t_count} fuentes -> transcode, {r_count} enlaces -> remux_audio)")


if __name__ == "__main__":
    patch_config()
    patch_streaming_api()
    patch_player_html()
    patch_addon_streams_and_web()
    migrate_db_links()
    print("\n[LISTO] Soporte de códecs para enlaces directos/HLS aplicado.")