#!/usr/bin/env python3
"""Enriquece fichas desde TMDB: rellena sólo campos vacíos y añade "Dónde ver" (región MX por defecto).

    python scripts/enrich_catalog.py --dry-run --limit 20        # muestra qué haría, sin escribir
    python scripts/enrich_catalog.py --limit 500                 # procesa hasta 500 títulos
    python scripts/enrich_catalog.py --all --region ES           # todo el catálogo con tmdb_id

Requiere RASCAL_TMDB_API_KEY. Pausa aleatoria de 1,5 a 2,5 s entre títulos (no se puede bajar).
Es reanudable: sólo procesa títulos con tmdb_id a los que les falte algún campo.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rascal.config import get_settings  # noqa: E402
from rascal.data.db import get_sessionmaker  # noqa: E402
from rascal.domain.enrichment_rules import MAX_PAUSE_S, MIN_PAUSE_S, RatePacer  # noqa: E402
from rascal.domain.services.enrichment import EnrichmentService  # noqa: E402
from rascal.providers.metadata import TmdbMetadataProvider  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--limit", type=int, default=100, help="máximo de títulos a procesar (por defecto 100)")
    parser.add_argument("--all", action="store_true", help="procesar todo el catálogo con tmdb_id (ignora --limit)")
    parser.add_argument("--region", default="MX", help="región para 'Dónde ver' (ISO 3166-1, por defecto MX)")
    parser.add_argument("--complete", action="store_true", help="incluir también fichas que ya tienen todos los campos")
    parser.add_argument("--dry-run", action="store_true", help="no escribe en la base: sólo informa")
    args = parser.parse_args()

    settings = get_settings()
    metadata = TmdbMetadataProvider(settings.tmdb_api_key.get_secret_value() if settings.tmdb_api_key else None)
    if not metadata.enabled:
        print("Falta RASCAL_TMDB_API_KEY en .env: no se puede enriquecer el catálogo.", file=sys.stderr)
        return 2

    pacer = RatePacer(MIN_PAUSE_S, MAX_PAUSE_S)
    service = EnrichmentService(metadata.client, region=args.region, pacer=pacer)
    factory = get_sessionmaker()
    limit = None if args.all else args.limit

    def report(outcome) -> None:  # noqa: ANN001 - EnrichOutcome
        if outcome.error:
            line = f"  ✗ {outcome.movie_id}: {outcome.error}"
        elif outcome.skipped:
            line = f"  · {outcome.movie_id}: {outcome.skipped}"
        else:
            line = f"  ✓ {outcome.movie_id}: campos {', '.join(outcome.filled) or '—'}; dónde ver +{outcome.watch_added}"
        print(line, flush=True)

    if args.dry_run:
        print("Modo simulación: no se escribe nada en la base de datos.")
    summary = service.enrich_all(factory, limit=limit, only_missing=not args.complete, progress=report,
                                 commit=not args.dry_run)
    print(
        f"\nTerminado: {summary.processed} actualizados · {summary.filled_fields} campos rellenados · "
        f"{summary.watch_added} enlaces de 'Dónde ver' · {summary.skipped} sin cambios · {summary.errors} con error"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
