#!/usr/bin/env python3
"""Escanea las bibliotecas locales habilitadas (indexa vídeos y empareja con el catálogo).

    python scripts/scan_libraries.py                # todas las bibliotecas habilitadas
    python scripts/scan_libraries.py --library 3    # una sola

Los archivos ``.strm`` se cuentan pero no se indexan (ver domain/services/library_scanner.py).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sqlalchemy import select  # noqa: E402

from rascal.config import get_settings  # noqa: E402
from rascal.data.db import get_sessionmaker, session_scope  # noqa: E402
from rascal.data.models import MediaLibrary  # noqa: E402
from rascal.domain.services.library_scanner import scan_library  # noqa: E402
from rascal.media.library_paths import UnsafePath  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--library", type=int, help="id de una biblioteca concreta")
    args = parser.parse_args()
    settings = get_settings()
    factory = get_sessionmaker()
    with session_scope(factory) as session:
        stmt = select(MediaLibrary).where(MediaLibrary.is_enabled.is_(True))
        if args.library:
            stmt = stmt.where(MediaLibrary.id == args.library)
        libraries = list(session.scalars(stmt.order_by(MediaLibrary.id)))
        if not libraries:
            print("No hay bibliotecas habilitadas.")
            return 0
        for library in libraries:
            try:
                s = scan_library(session, library, settings)
            except UnsafePath as exc:
                print(f"[{library.id}] {library.name}: {exc}")
                continue
            print(f"[{library.id}] {library.name}: {s.videos} vídeos · {s.matched} emparejados · "
                  f"{s.unmatched} sin ficha · {s.subtitles_imported} subtítulos · {s.strm_skipped} .strm omitidos")
            for error in s.errors[:20]:
                print(f"    ! {error}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
