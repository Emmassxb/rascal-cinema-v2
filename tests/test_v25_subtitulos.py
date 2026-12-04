"""v2.5 · Conversión de subtítulos a WebVTT UTF-8 sin BOM (pruebas puras, sin FastAPI)."""

from __future__ import annotations

import unittest

from rascal.media.subtitles import SubtitleError, to_webvtt, webvtt_bytes

BOM = b"\xef\xbb\xbf"


class WebVttConversionTests(unittest.TestCase):
    def test_srt_with_bom_and_crlf(self) -> None:
        raw = BOM + "1\r\n00:00:01,000 --> 00:00:02,500\r\nHola\r\n".encode("utf-8")
        out = webvtt_bytes(raw)
        self.assertFalse(out.startswith(BOM))
        self.assertEqual(out.decode("utf-8"), "WEBVTT\n\n1\n00:00:01.000 --> 00:00:02.500\nHola\n")

    def test_bom_inside_text_after_decoding(self) -> None:
        # Archivo guardado dos veces con BOM: tras decodificar queda un ﻿ extra al inicio.
        raw = BOM + "﻿WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nx\n".encode("utf-8")
        self.assertTrue(webvtt_bytes(raw).startswith(b"WEBVTT\n"))

    def test_tolerant_timestamps(self) -> None:
        vtt = to_webvtt("1\n0:01:02,5 --> 01:04,25\nTexto\n")
        self.assertIn("00:01:02.500 --> 00:01:04.250", vtt)

    def test_text_that_looks_like_time_is_untouched(self) -> None:
        vtt = to_webvtt("1\n00:00:01,000 --> 00:00:02,000\nA las 12:30,500 en punto\n")
        self.assertIn("A las 12:30,500 en punto", vtt)

    def test_ass_tags_removed(self) -> None:
        vtt = to_webvtt("1\n00:00:01,000 --> 00:00:02,000\n{\\an8}Arriba\n")
        self.assertIn("\nArriba\n", vtt)

    def test_cp1252_spanish(self) -> None:
        raw = "1\n00:00:01,000 --> 00:00:02,000\nCanción ñandú\n".encode("cp1252")
        self.assertIn("Canción ñandú", webvtt_bytes(raw).decode("utf-8"))

    def test_existing_vtt_with_commas_is_normalized(self) -> None:
        vtt = to_webvtt("WEBVTT\r\n\r\n00:00:01,000 --> 00:00:02,000\r\nx\r\n")
        self.assertEqual(vtt, "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nx\n")

    def test_not_a_subtitle(self) -> None:
        with self.assertRaises(SubtitleError):
            to_webvtt("sin marcas de tiempo")
        self.assertEqual(webvtt_bytes(BOM + b"basura"), b"basura")


if __name__ == "__main__":
    unittest.main()
