import ast
from pathlib import Path


def patch_stremio_addon() -> None:
    p = Path("src/rascal/providers/stremio_addon.py")
    if not p.exists():
        print("[AVISO] No se encontró src/rascal/providers/stremio_addon.py")
        return

    text = p.read_text(encoding="utf-8")
    updated = text

    replacements = {
        '{"subtitles"}': '{"subtitles", "stream"}',
        "{'subtitles'}": '{"subtitles", "stream"}',
        '("subtitles",)': '("subtitles", "stream")',
        "('subtitles',)": '("subtitles", "stream")',
        '= ["subtitles"]': '= ["subtitles", "stream"]',
        "= ['subtitles']": '= ["subtitles", "stream"]',
        'in ["subtitles"]': 'in ["subtitles", "stream"]',
        "in ['subtitles']": 'in ["subtitles", "stream"]',
        '!= "subtitles"': 'not in ("subtitles", "stream")',
        "!= 'subtitles'": 'not in ("subtitles", "stream")',
    }
    for old, new in replacements.items():
        updated = updated.replace(old, new)

    ast.parse(updated)
    p.write_text(updated, encoding="utf-8")
    print("[OK] Recurso 'stream' habilitado en src/rascal/providers/stremio_addon.py")


def patch_web_route() -> None:
    p = Path("src/rascal/web.py")
    text = p.read_text(encoding="utf-8")

    if "fetch_and_save_movie_streams" in text:
        print("[OK] src/rascal/web.py ya tiene conectado el auto-fetch de add-ons.")
        return

    route_idx = text.find('"/movie/{')
    if route_idx == -1:
        route_idx = text.find("'/movie/{")
    if route_idx == -1:
        print("[ERROR] No se encontró la ruta /movie/{slug} en src/rascal/web.py")
        return

    def_idx = text.find("\ndef ", route_idx)
    if def_idx == -1:
        print("[ERROR] No se encontró la función de /movie/{slug} en src/rascal/web.py")
        return

    colon_idx = text.find(":\n", def_idx)
    if colon_idx == -1:
        print("[ERROR] No se encontró el inicio del bloque de /movie/{slug}")
        return

    body_start = colon_idx + 2
    lines = text[body_start : body_start + 5000].splitlines(keepends=True)

    offset = body_start
    target_pos = None
    indent = "        "
    segment_lines = []

    for line in lines:
        stripped = line.lstrip(" ")
        if stripped and not line.startswith(" "):
            break
        if "MediaSource" in line and not stripped.startswith(("#", "from ", "import ")):
            target_pos = offset
            indent = line[: len(line) - len(stripped)]
            break
        segment_lines.append(line)
        offset += len(line)

    if target_pos is None:
        print("[ERROR] No se encontró consulta a MediaSource dentro de /movie/{slug}")
        return

    segment = "".join(segment_lines)
    sess_var = "session" if "session." in segment else ("db" if "db." in segment else "s")
    movie_var = "movie" if "movie." in segment else "item"

    hook = (
        f"{indent}try:\n"
        f"{indent}    from rascal.providers.addon_streams import fetch_and_save_movie_streams\n"
        f"{indent}    fetch_and_save_movie_streams({sess_var}, {movie_var}, only_missing=True)\n"
        f"{indent}except Exception:\n"
        f"{indent}    pass\n"
    )

    new_text = text[:target_pos] + hook + text[target_pos:]
    ast.parse(new_text)
    p.write_text(new_text, encoding="utf-8")
    print(f"[OK] Ruta /movie/{{slug}} conectada usando ({sess_var}, {movie_var}).")


if __name__ == "__main__":
    patch_stremio_addon()
    patch_web_route()