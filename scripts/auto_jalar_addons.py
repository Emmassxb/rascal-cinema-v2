import sys
import time
from pathlib import Path

from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rascal.data.db import get_sessionmaker
from rascal.data.models import MediaSource, Movie
from rascal.providers.addon_streams import fetch_and_save_movie_streams


def main() -> None:
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 50
    Session = get_sessionmaker()

    with Session() as session:
        stmt = (
            select(Movie)
            .outerjoin(MediaSource, MediaSource.movie_id == Movie.id)
            .where(MediaSource.id.is_(None))
            .limit(limit)
        )
        if hasattr(Movie, "popularity"):
            stmt = stmt.order_by(Movie.popularity.desc())

        movies = session.scalars(stmt).all()
        print(f"Procesando {len(movies)} películas sin fuentes...")

        total_added = 0
        for idx, movie in enumerate(movies, start=1):
            added = fetch_and_save_movie_streams(
                session, movie, max_sources=5, only_missing=False, force=True
            )
            total_added += added
            print(f"[{idx}/{len(movies)}] {movie.title} ({movie.release_year}) -> +{added} fuentes")
            time.sleep(1.5)

    print(f"Listo. Total de fuentes agregadas: {total_added}")


if __name__ == "__main__":
    main()