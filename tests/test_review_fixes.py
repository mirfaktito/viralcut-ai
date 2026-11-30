"""Uji perbaikan v1.12.1: JSON LLM rusak, judul film, kredit review tanpa link, kartu judul 9:16.
python -m unittest tests.test_review_fixes -v"""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.clip_sidecar import ClipSidecar
from app.core.metadata_generator import MetadataGenerator
from app.core.publish_queue import find_source, prefill_from_clip
from app.core.review import narration
from app.core.review.film_title import guess_film_title
from app.core.review.json_utils import lenient_json_object, parse_narration_reply, salvage_narrations
from app.core.review.review_renderer import build_title_ass, fit_lines
from app.core.source_credit import credit_line, ensure_film_credit, extract_urls

# balasan LLM nyata yang menyebabkan "Expecting ',' delimiter": tanda kutip ganda di dalam teks narasi
BROKEN = ('{"part_title": "Awal yang janggal", "summary": "Desa mulai resah.", "narrations": ['
          '{"id": 1, "text": "Dia berkata "jangan masuk" lalu pergi."}, '
          '{"id": 2, "text": "Suasana menegang, polisi mulai curiga."}, '
          '{"id": 3, "text": "Adegan ini membuka misteri."}]}')
TRUNCATED = ('{"part_title": "Awal", "summary": "Ringkas.", "narrations": ['
             '{"id": 1, "text": "Satu."}, {"id": 2, "text": "Dua."}, {"id": 3, "text": "Ti')


class LlmJsonTests(unittest.TestCase):
    def test_strict_parser_really_fails_on_broken(self):
        with self.assertRaises(json.JSONDecodeError):
            json.loads(BROKEN)
        self.assertIsNone(lenient_json_object(BROKEN))

    def test_salvage_recovers_all_items_from_broken_json(self):
        res = parse_narration_reply(BROKEN)
        self.assertEqual(sorted(res["map"]), ["1", "2", "3"])
        self.assertIn("jangan masuk", res["map"]["1"])
        self.assertEqual(res["title"], "Awal yang janggal")

    def test_salvage_from_truncated_reply_keeps_complete_items(self):
        res = parse_narration_reply(TRUNCATED)
        self.assertEqual(sorted(res["map"]), ["1", "2"])

    def test_valid_json_with_code_fence_and_trailing_comma(self):
        raw = '```json\n{"part_title":"A","summary":"B","narrations":[{"id":1,"text":"x"},]}\n```'
        self.assertEqual(parse_narration_reply(raw)["map"], {"1": "x"})

    def test_garbage_raises(self):
        with self.assertRaises(ValueError):
            parse_narration_reply("maaf saya tidak bisa")

    def test_write_part_retries_then_uses_llm(self):
        part = {"index": 1, "total_parts": 1, "beats": [
            {"id": i, "role": "scene", "start": 10.0 * i, "end": 10.0 * i + 8, "duration": 8.0, "energy_label": "sedang",
             "text": "dialog", "budget_words": 20, "score": 50.0, "narration": "", "enabled": True} for i in (1, 2, 3)]}
        replies = ["bukan json sama sekali", BROKEN]
        calls = []
        orig = MetadataGenerator._chat
        MetadataGenerator._chat = staticmethod(lambda *a, **k: (calls.append(k.get("temperature")), replies.pop(0))[1])
        try:
            info = narration.write_part(part, {"title": "X"}, {}, use_llm=True)
        finally:
            MetadataGenerator._chat = orig
        self.assertEqual(info["engine"], "llm", info)
        self.assertEqual(len(calls), 2)
        self.assertLess(calls[1], calls[0], "percobaan ulang harus lebih deterministik")
        self.assertIn("jangan masuk", part["beats"][0]["narration"])
        self.assertEqual(part["title_hint"], "Awal yang janggal")


class FilmTitleAndCreditTests(unittest.TestCase):
    def test_guess_titles(self):
        self.assertEqual(guess_film_title("Lk21 Nonton The Wailing (2024) Sub Indo"), ("The Wailing", "2024"))
        self.assertEqual(guess_film_title("Inception.2010.1080p.BluRay.x264.mp4"), ("Inception", "2010"))
        self.assertEqual(guess_film_title("2012"), ("2012", ""))

    def test_credit_url_on_own_line_and_extractable(self):
        line = credit_line("https://youtu.be/dQw4w9WgXcQ?si=abc", "Judul", "Kanal")
        last = line.split("\n")[-1]
        self.assertEqual(last, "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        self.assertEqual(extract_urls(f"lihat {last}. Terima kasih"), [last])

    def test_ensure_film_credit_is_idempotent_and_before_hashtags(self):
        out = ensure_film_credit("Ulasan seru.\n\n#Film #Review", "The Wailing", "2024")
        self.assertIn("🎬 Film: The Wailing (2024)", out)
        self.assertTrue(out.rstrip().endswith("#Film #Review"))
        self.assertEqual(ensure_film_credit(out, "The Wailing", "2024"), out)

    def test_review_clip_never_gets_source_link_only_film_title(self):
        tmp = Path(tempfile.mkdtemp(prefix="rev_pub_"))
        try:
            clip = tmp / "review_x_part1.mp4"
            clip.write_bytes(b"x")
            ClipSidecar.save(clip, {"kind": "review", "title": "Review The Wailing", "film_title": "The Wailing",
                                    "film_year": "2024", "caption": "Ulasan seru.\n\n#ReviewFilm",
                                    "source_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"})
            self.assertEqual(find_source(str(clip)), {})
            pre = prefill_from_clip(str(clip))
            self.assertNotIn("http", pre["description"])
            self.assertIn("Film: The Wailing (2024)", pre["description"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_normal_clip_still_gets_source_link(self):
        tmp = Path(tempfile.mkdtemp(prefix="clip_pub_"))
        try:
            clip = tmp / "viral_clip_916_1.mp4"
            clip.write_bytes(b"x")
            ClipSidecar.save(clip, {"title": "T", "caption": "Isi.\n\n#a", "source_url": "https://youtu.be/dQw4w9WgXcQ"})
            self.assertIn("https://www.youtube.com/watch?v=dQw4w9WgXcQ", prefill_from_clip(str(clip))["description"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TitleCardTests(unittest.TestCase):
    def test_vertical_card_wraps_and_fits_width(self):
        size, lines = fit_lines("Lk21 Nonton The Wailing (2024) Sub Indo", 1080 * 0.84, 108, 48, 3)
        self.assertLessEqual(len(lines), 3)
        self.assertTrue(all(len(x) * size * 0.64 <= 1080 * 0.84 + 1 for x in lines))

    def test_very_long_title_is_truncated_not_overflowing(self):
        size, lines = fit_lines("kata " * 60, 1080 * 0.84, 108, 48, 3)
        self.assertLessEqual(len(lines), 3)
        self.assertTrue(lines[-1].endswith("…"))

    def test_title_ass_has_explicit_line_breaks_for_916(self):
        ass = build_title_ass(1080, 1920, "Lk21 Nonton The Wailing (2024) Sub Indo", 1, 3,
                              "Penasaran? Ikutan Lanjut Menonton Bagian Berikutnya Sekarang")
        self.assertIn("\\N", ass.split("[Events]")[1])
        self.assertIn("Part 1/3", ass)


if __name__ == "__main__":
    unittest.main(verbosity=2)
