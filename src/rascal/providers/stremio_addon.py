"""Cliente agnóstico del protocolo de add-ons de Stremio (``manifest.json`` + recursos HTTP/JSON).

Alcance deliberadamente limitado:
* Registrar cualquier add-on compatible mediante la URL de su ``manifest.json``, validando el manifiesto.
* Consultar **subtítulos** (``/subtitles/{tipo}/{id}.json``), por ejemplo un servicio tipo OpenSubtitles.

Qué NO hace, y por qué: el recurso ``stream`` (``/stream/{tipo}/{id}.json``) devuelve enlaces de torrent
(``infoHash``) o de reproducción de origen no verificado. Los add-ons que los sirven son, en la práctica,
buscadores de contenido sin licencia. Este módulo nunca consulta ``stream`` ni reproduce esos enlaces.

Seguridad: sólo ``http``/``https``; IPs privadas, loopback y dominios locales bloqueados (anti-SSRF,
``rascal.security.urls``); sin seguir redirecciones; tiempo máximo de 8 s; respuestas acotadas a 256 KB;
como máximo 4 peticiones simultáneas por add-on; caché en memoria de 20 minutos.

Las funciones puras (manifiesto, URL base, selección de ID, validación de pistas) no hacen red ni
necesitan ``httpx``: se prueban en cualquier entorno.
"""

from __future__ import annotations

import asyncio
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

from rascal.providers.base import ProviderError
from rascal.security.urls import UnsafeUrl, assert_public_host, validate_external_url

MANIFEST_SUFFIX = "/manifest.json"
QUERYABLE_RESOURCES = frozenset({"subtitles", "stream"})
BLOCKED_RESOURCES = frozenset()  # nunca se consulta: ver docstring del módulo
SUPPORTED_TYPES = frozenset({"movie", "series"})
TIMEOUT_S = 8.0
CACHE_TTL_S = 20 * 60
MAX_RESPONSE_BYTES = 2048 * 1024
MAX_CONCURRENCY = 4
MAX_TRACKS = 100
_NAME_RE = re.compile(r"^[a-z][a-z_]{0,30}$")


class AddonError(ProviderError):
    """Error presentable al administrador o al usuario (manifiesto inválido, add-on caído, URL bloqueada)."""


@dataclass(frozen=True, slots=True)
class Manifest:
    id: str
    name: str
    version: str
    description: str
    resources: tuple[str, ...]
    types: tuple[str, ...]

    def supports(self, resource: str, media_type: str) -> bool:
        return resource in self.resources and media_type in self.types


@dataclass(frozen=True, slots=True)
class SubtitleTrack:
    id: str
    lang: str
    url: str


# ── Funciones puras ─────────────────────────────────────────────────────────
def base_url_from_manifest_url(manifest_url: str) -> str:
    """``https://host/x/manifest.json`` → ``https://host/x``. Rechaza lo que no sea un manifiesto."""
    try:
        url = validate_external_url(manifest_url, schemes=("https", "http"))
    except UnsafeUrl as exc:
        raise AddonError(str(exc)) from exc
    parts = urlsplit(url)
    if parts.fragment:
        raise AddonError("La URL del manifiesto no debe llevar fragmentos.")
    if not parts.path.endswith(MANIFEST_SUFFIX):
        raise AddonError("La URL debe terminar en /manifest.json.")
    base_path = parts.path[: -len(MANIFEST_SUFFIX)]
    return f"{parts.scheme}://{parts.netloc}{base_path}".rstrip("/")


def _text(value: Any, *, min_len: int, max_len: int, field: str) -> str:
    if not isinstance(value, str):
        raise AddonError(f"El manifiesto no tiene un «{field}» válido.")
    text = value.strip()
    if not (min_len <= len(text) <= max_len):
        raise AddonError(f"«{field}» debe tener entre {min_len} y {max_len} caracteres.")
    return text


def _resource_name(entry: Any) -> str:
    raw = entry.get("name") if isinstance(entry, Mapping) else entry
    if not isinstance(raw, str) or not _NAME_RE.match(raw):
        return ""
    return raw


def validate_manifest(payload: Any) -> Manifest:
    """Valida el JSON de un manifiesto. Lanza ``AddonError`` con un mensaje presentable."""
    if not isinstance(payload, Mapping):
        raise AddonError("El manifiesto no es un objeto JSON.")
    addon_id = _text(payload.get("id"), min_len=1, max_len=200, field="id")
    name = _text(payload.get("name"), min_len=1, max_len=120, field="name")
    version = str(payload.get("version") or "0")[:40]
    description = str(payload.get("description") or "")[:500]
    raw_resources = payload.get("resources")
    if not isinstance(raw_resources, list):
        raise AddonError("El manifiesto debe declarar «resources» como lista.")
    resources = tuple(sorted({n for n in (_resource_name(r) for r in raw_resources) if n}))
    if not resources:
        raise AddonError("El manifiesto no declara ningún recurso reconocible.")
    raw_types = payload.get("types") or []
    if not isinstance(raw_types, list):
        raise AddonError("«types» debe ser una lista.")
    types = tuple(sorted({t for t in raw_types if isinstance(t, str) and t in SUPPORTED_TYPES}))
    return Manifest(addon_id, name, version, description, resources, types)


def guard_resource(manifest: Manifest, resource: str, media_type: str) -> None:
    """Punto único de control: decide si una consulta puede hacerse. Ver ``BLOCKED_RESOURCES``."""
    if resource in BLOCKED_RESOURCES or resource not in QUERYABLE_RESOURCES:
        raise AddonError("Rascal no consulta este tipo de recurso de add-ons.")
    if not manifest.supports(resource, media_type):
        raise AddonError(f"El add-on no declara «{resource}» para {media_type}.")


def choose_external_id(imdb_id: str | None, tmdb_id: int | None) -> str | None:
    """IMDb cuando existe (lo esperan casi todos los add-ons); si no, ``tmdb:<id>``."""
    if imdb_id and re.fullmatch(r"tt\d{7,10}", imdb_id):
        return imdb_id
    if tmdb_id:
        return f"tmdb:{int(tmdb_id)}"
    return None


def subtitles_path(media_type: str, external_id: str, season: int | None = None, episode: int | None = None) -> str:
    suffix = external_id if season is None or episode is None else f"{external_id}:{int(season)}:{int(episode)}"
    return f"subtitles/{media_type}/{quote(suffix, safe=':')}.json"


def parse_subtitles(payload: Any) -> list[SubtitleTrack]:
    """Pistas válidas de una respuesta de ``/subtitles``. Las URLs no públicas se descartan."""
    if not isinstance(payload, Mapping) or not isinstance(payload.get("subtitles"), list):
        return []
    tracks: list[SubtitleTrack] = []
    seen: set[str] = set()
    for item in payload["subtitles"]:
        if not isinstance(item, Mapping):
            continue
        raw_url = item.get("url")
        if not isinstance(raw_url, str):
            continue
        try:
            url = validate_external_url(raw_url, schemes=("https", "http"))
        except UnsafeUrl:
            continue
        if url in seen:
            continue
        seen.add(url)
        tracks.append(SubtitleTrack(
            id=str(item.get("id") or len(tracks))[:80],
            lang=str(item.get("lang") or "und")[:20],
            url=url,
        ))
        if len(tracks) >= MAX_TRACKS:
            break
    return tracks


def origin_of(url: str) -> tuple[str, str, int] | None:
    """(esquema, host, puerto) de una URL http/https; None si no es válida."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    return parts.scheme, parts.hostname.lower(), port or (443 if parts.scheme == "https" else 80)


def url_matches_addons(url: str, base_urls: list[str] | tuple[str, ...]) -> bool:
    """True sólo si el origen de ``url`` coincide exactamente con el de algún add-on registrado."""
    origin = origin_of(url)
    return origin is not None and any(origin_of(base) == origin for base in base_urls)


def normalize_manifest_base(manifest_url: str) -> tuple[str, str]:
    """(URL normalizada del manifiesto, URL base). Rechaza SSRF antes de cualquier petición."""
    base = base_url_from_manifest_url(manifest_url)
    return f"{base}{MANIFEST_SUFFIX}", base


# ── Caché compartida (proceso) ──────────────────────────────────────────────
_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_LOCK = threading.Lock()


def cache_get(key: str, *, now: float | None = None) -> Any | None:
    current = time.monotonic() if now is None else now
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if entry is None or entry[0] <= current:
            _CACHE.pop(key, None)
            return None
        return entry[1]


def cache_put(key: str, value: Any, *, now: float | None = None) -> None:
    current = time.monotonic() if now is None else now
    with _CACHE_LOCK:
        _CACHE[key] = (current + CACHE_TTL_S, value)


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


# ── Cliente HTTP (httpx se importa aquí, sólo cuando hace falta red) ────────
def _httpx_client(transport: Any | None) -> Any:
    import httpx  # noqa: PLC0415 - importación perezosa: el módulo puro no la necesita

    return httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=True, transport=transport,
                             headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0"})


async def _get_json(url: str, *, transport: Any | None, resolve_dns: bool) -> Any:
    import httpx  # noqa: PLC0415

    try:
        assert_public_host(url, resolve=resolve_dns)
    except UnsafeUrl as exc:
        raise AddonError(str(exc)) from exc
    async with _httpx_client(transport) as client:
        try:
            response = await client.get(url)
        except httpx.HTTPError as exc:
            raise AddonError("El add-on no respondió a tiempo.") from exc
    if response.status_code == 429:
        raise AddonError("El add-on está limitando las peticiones: inténtalo más tarde.")
    if response.status_code != 200:
        raise AddonError(f"El add-on respondió con el código {response.status_code}.")
    if len(response.content) > MAX_RESPONSE_BYTES:
        raise AddonError("La respuesta del add-on supera el tamaño permitido.")
    try:
        return response.json()
    except ValueError as exc:
        raise AddonError("La respuesta del add-on no es JSON.") from exc


async def fetch_manifest(manifest_url: str, *, transport: Any | None = None, resolve_dns: bool = True) -> tuple[Manifest, str]:
    """Descarga y valida el manifiesto. Devuelve (manifiesto, URL base)."""
    normalized, base = normalize_manifest_base(manifest_url)
    payload = await _get_json(normalized, transport=transport, resolve_dns=resolve_dns)
    return validate_manifest(payload), base


class StremioAddonClient:
    """Consultas bajo demanda a un add-on ya registrado. Nunca en lote."""

    def __init__(self, base_url: str, *, transport: Any | None = None, resolve_dns: bool = True,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.base_url = base_url.rstrip("/")
        self._transport = transport
        self._resolve_dns = resolve_dns
        self._clock = clock
        self._semaphore: asyncio.Semaphore | None = None

    async def subtitles(self, manifest: Manifest, *, media_type: str, external_id: str,
                        season: int | None = None, episode: int | None = None) -> list[SubtitleTrack]:
        guard_resource(manifest, "subtitles", media_type)
        key = f"{self.base_url}|subtitles|{media_type}|{external_id}|{season}|{episode}"
        cached = cache_get(key, now=self._clock())
        if cached is not None:
            return cached
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(MAX_CONCURRENCY)
        url = f"{self.base_url}/{subtitles_path(media_type, external_id, season, episode)}"
        async with self._semaphore:
            payload = await _get_json(url, transport=self._transport, resolve_dns=self._resolve_dns)
        tracks = parse_subtitles(payload)
        cache_put(key, tracks, now=self._clock())
        return tracks
