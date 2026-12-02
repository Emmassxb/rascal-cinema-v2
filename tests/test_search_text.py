"""Búsqueda: normalización, ranking, sugerencias y reglas de enriquecimiento (lógica pura)."""

from __future__ import annotations

import random
import unittest

from rascal.domain.enrichment_rules import MAX_PAUSE_S, MIN_PAUSE_S, RatePacer, merge_missing, missing_fields
from rascal.domain.search_text import (
    best_matches,
    candidate_bounds,
    decade_bounds,
    fold,
    normalize_availability,
    search_keys,
)


class FoldTests(unittest.TestCase):
    def test_accents_case_and_punctuation(self) -> None:
        self.assertEqual(fold("Amélie"), "amelie")
        self.assertEqual(fold("  El   viaje de Chihiro "), "el viaje de chihiro")
        self.assertEqual(fold("Spider-Man: Un nuevo universo"), "spider man un nuevo universo")
        self.assertEqual(fold("¿Dónde estás?"), "donde estas")
        self.assertEqual(fold(None), "")

    def test_queries_and_titles_meet_in_the_middle(self) -> None:
        self.assertEqual(fold("elie"), "elie")
        self.assertEqual(fold("AMELIE"), fold("amélie"))

    def test_search_keys_leave_original_empty_when_absent(self) -> None:
        self.assertEqual(search_keys("Amélie", None), ("amelie", ""))
        self.assertEqual(search_keys("El viaje de Chihiro", "千と千尋の神隠し")[0], "el viaje de chihiro")


class CandidateTests(unittest.TestCase):
    def test_bounds_for_typo_queries(self) -> None:
        prefix, lo, hi = candidate_bounds(fold("Incepcion"))
        self.assertEqual((prefix, lo, hi), ("in", 6, 12))

    def test_too_short_queries_have_no_candidates(self) -> None:
        self.assertEqual(candidate_bounds("a"), ("", 0, 0))


class SuggestionTests(unittest.TestCase):
    POOL = [
        ("inception", "inception", ""),
        ("interstellar", "interstellar", ""),
        ("interview", "interview", ""),
        ("intolerable", "intolerable", ""),
    ]

    def test_typo_finds_the_intended_title(self) -> None:
        self.assertEqual(best_matches("interstelar", [(t, tk, ok) for t, tk, ok in self.POOL])[:1], ["interstellar"])
        self.assertEqual(best_matches("incepcion", [(t, tk, ok) for t, tk, ok in self.POOL])[:1], ["inception"])

    def test_exact_matches_are_not_suggestions(self) -> None:
        self.assertNotIn("inception", best_matches("inception", [(t, tk, ok) for t, tk, ok in self.POOL]))

    def test_unrelated_text_yields_nothing(self) -> None:
        self.assertEqual(best_matches("zzqx", [(t, tk, ok) for t, tk, ok in self.POOL]), [])

    def test_original_title_can_be_the_match(self) -> None:
        pool = [("Sen to Chihiro", "el viaje de chihiro", "sen to chihiro")]
        self.assertEqual(best_matches("sen to chihro", pool), ["Sen to Chihiro"])


class DecadeTests(unittest.TestCase):
    def test_decades_and_classics(self) -> None:
        self.assertEqual(decade_bounds("2020s"), (2020, 2029))
        self.assertEqual(decade_bounds("1980s"), (1980, 1989))
        self.assertEqual(decade_bounds("clasicos"), (None, 1979))
        self.assertEqual(decade_bounds("Clásicos"), (None, 1979))
        self.assertIsNone(decade_bounds("2025s"))  # no es múltiplo de 10
        self.assertIsNone(decade_bounds("abc"))
        self.assertIsNone(decade_bounds(None))

    def test_availability_whitelist(self) -> None:
        self.assertEqual(normalize_availability("local"), "local")
        self.assertEqual(normalize_availability("platforms"), "platforms")
        self.assertIsNone(normalize_availability("torrent"))
        self.assertIsNone(normalize_availability(""))


class EnrichmentRuleTests(unittest.TestCase):
    def test_only_empty_fields_are_filled(self) -> None:
        current = {"synopsis": "Escrita por el partner", "poster_path": None, "runtime_min": "",
                   "tagline": "   ", "imdb_id": None}
        incoming = {"synopsis": "Texto de TMDB", "poster_path": "https://img/p.jpg", "runtime_min": 125,
                    "tagline": "Frase", "imdb_id": "tt0245429", "release_year": 2001}
        changes = merge_missing(current, incoming)
        self.assertNotIn("synopsis", changes)  # lo escrito a mano manda
        self.assertEqual(changes["poster_path"], "https://img/p.jpg")
        self.assertEqual(changes["runtime_min"], 125)
        self.assertEqual(changes["tagline"], "Frase")
        self.assertEqual(changes["release_year"], 2001)

    def test_missing_fields_lists_gaps(self) -> None:
        self.assertIn("poster_path", missing_fields({"poster_path": None}))
        self.assertNotIn("synopsis", missing_fields({"synopsis": "x"}, fields=("synopsis",)))

    def test_pacer_stays_in_range_and_calls_sleep(self) -> None:
        pauses: list[float] = []
        pacer = RatePacer(sleep=pauses.append, rng=random.Random(42))
        for _ in range(50):
            pacer.wait()
        self.assertEqual(len(pauses), 50)
        self.assertTrue(all(MIN_PAUSE_S <= p <= MAX_PAUSE_S for p in pauses))

    def test_pacer_refuses_unsafe_values(self) -> None:
        with self.assertRaises(ValueError):
            RatePacer(min_pause=0.1)
        with self.assertRaises(ValueError):
            RatePacer(min_pause=2.0, max_pause=1.5)
        with self.assertRaises(ValueError):
            RatePacer(max_pause=10)


if __name__ == "__main__":
    unittest.main()
