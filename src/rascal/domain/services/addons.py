"""Gestión de add-ons externos (protocolo Stremio) y consulta de subtítulos.

Permisos:
* Registrar, activar/desactivar y eliminar: ``PARTNER_PANEL`` (partner y admin).
* Consultar subtítulos de una ficha: ``STREAM_WATCH`` (cualquier usuario autenticado).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from rascal.auth.rbac import Permission, Principal, require
from rascal.data.enums import MediaType
from rascal.data.models import Movie, StremioAddon, utcnow
from rascal.data.repositories.media import AuditRepository
from rascal.domain.services.catalog import CatalogError, NotFound
from rascal.providers.stremio_addon import (
    AddonError,
    Manifest,
    StremioAddonClient,
    choose_external_id,
    fetch_manifest,
    normalize_manifest_base,
)


class AddonService:
    def __init__(self, session: Session, principal: Principal | None, *, transport: Any | None = None,
                 resolve_dns: bool = True) -> None:
        self.session = session
        self.principal = principal
        self.transport = transport
        self.resolve_dns = resolve_dns
        self.audit = AuditRepository(session)

    def all_addons(self) -> list[StremioAddon]:
        require(self.principal, Permission.PARTNER_PANEL)
        return list(self.session.scalars(select(StremioAddon).order_by(StremioAddon.id)))

    def register(self, manifest_url: str) -> int:
        actor = require(self.principal, Permission.PARTNER_PANEL)
        normalized, base = normalize_manifest_base(manifest_url)  # SSRF y esquema antes de cualquier petición
        if self.session.scalar(select(StremioAddon.id).where(StremioAddon.manifest_url == normalized)) is not None:
            raise CatalogError("Ya registraste este add-on.")
        try:
            manifest, _ = asyncio.run(fetch_manifest(normalized, transport=self.transport,
                                                     resolve_dns=self.resolve_dns))
        except AddonError as exc:
            raise CatalogError(str(exc)) from exc
        if self.session.scalar(select(StremioAddon.id).where(StremioAddon.base_url == base)) is not None:
            raise CatalogError("Ya hay un add-on registrado en ese mismo servidor.")
        addon = StremioAddon(
            name=manifest.name[:120],
            manifest_url=normalized,
            base_url=base,
            description=manifest.description[:500] or None,
            resources_json=json.dumps(list(manifest.resources)),
            types_json=json.dumps(list(manifest.types)),
            is_enabled=True,
            created_at=utcnow(),
        )
        self.session.add(addon)
        self.session.flush()
        self.audit.record(actor_id=actor.user_id, action="addon.register", entity_type="stremio_addon",
                          entity_id=addon.id, payload={"name": addon.name, "resources": manifest.resources})
        return addon.id

    def set_enabled(self, addon_id: int, enabled: bool) -> None:
        actor = require(self.principal, Permission.PARTNER_PANEL)
        addon = self._get(addon_id)
        addon.is_enabled = enabled
        self.session.flush()
        self.audit.record(actor_id=actor.user_id, action="addon.toggle", entity_type="stremio_addon",
                          entity_id=addon_id, payload={"enabled": enabled})

    def delete(self, addon_id: int) -> None:
        actor = require(self.principal, Permission.PARTNER_PANEL)
        addon = self._get(addon_id)
        self.session.delete(addon)
        self.session.flush()
        self.audit.record(actor_id=actor.user_id, action="addon.delete", entity_type="stremio_addon",
                          entity_id=addon_id, payload={})

    def subtitles_for_movie(self, movie: Movie, *, season: int | None = None,
                            episode: int | None = None) -> dict[str, list[dict[str, Any]]]:
        """Pistas de subtítulos de los add-ons activos. Un add-on caído no bloquea a los demás."""
        require(self.principal, Permission.STREAM_WATCH)
        external = choose_external_id(movie.imdb_id, movie.tmdb_id)
        if external is None:
            raise CatalogError("Esta ficha no tiene IMDb ni TMDB: no se pueden consultar add-ons.")
        media_type = "series" if movie.media_type is MediaType.SERIES else "movie"
        if media_type == "series" and (season is None or episode is None):
            season = episode = None  # sin capítulo concreto: el add-on devuelve el recurso de la serie
        addons = self.session.scalars(
            select(StremioAddon).where(StremioAddon.is_enabled.is_(True)).order_by(StremioAddon.id)
        )
        tracks: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for addon in addons:
            manifest = Manifest(
                id=str(addon.id), name=addon.name, version="", description="",
                resources=tuple(json.loads(addon.resources_json)), types=tuple(json.loads(addon.types_json)),
            )
            if not manifest.supports("subtitles", media_type):
                continue
            client = StremioAddonClient(addon.base_url, transport=self.transport, resolve_dns=self.resolve_dns)
            try:
                found = asyncio.run(client.subtitles(manifest, media_type=media_type, external_id=external,
                                                     season=season, episode=episode))
            except AddonError as exc:
                errors.append({"addon": addon.name, "error": str(exc)})
                continue
            tracks.extend({"addon": addon.name, "id": t.id, "lang": t.lang, "url": t.url} for t in found)
        return {"tracks": tracks, "errors": errors}

    def _get(self, addon_id: int) -> StremioAddon:
        addon = self.session.get(StremioAddon, addon_id)
        if addon is None:
            raise NotFound("Add-on no encontrado")
        return addon
