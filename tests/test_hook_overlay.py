"""Uji teks hook & pemangkasan awal klip. python -m unittest tests.test_hook_overlay -v"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core import hook_overlay as ho
from app.core.subtitle_renderer import SubtitleRenderer, SubtitleStyle


def W(text, start, dur=0.4):
    return {"raw": text, "start": start, "end": start + dur}


def words_from(seq, t0=10.0, step=0.45):
    return [W(w, t0 + i * step) for i, w in enumerate(seq)]


class TrimTests(unittest.TestCase):
    def test_trim_fillers_and_silence(self):
        ws = words_from("Eh jadi uang itu bukan soal gaji tapi soal kebiasaan ya".split(), t0=11.2)
        new = ho.trim_start(ws, 10.0, 60.0)
        self.assertGreater(new, 11.2 + 0.4, "eh + jadi dibuang")
        self.assertLess(new, ws[2]["start"])

    def test_no_trim_when_clean_start(self):
        ws = words_from("Uang itu bukan soal gaji tapi kebiasaan".split(), t0=10.05)
        self.assertEqual(ho.trim_start(ws, 10.0, 60.0), 10.0)

    def test_never_cuts_too_much_or_short_clip(self):
        ws = words_from("hmm eh anu jadi nah uang itu bukan soal gaji".split(), t0=14.0)
        new = ho.trim_start(ws, 10.0, 60.0)
        self.assertLessEqual(new - 10.0, ho.MAX_TRIM_SECONDS + 1e-6)
        self.assertEqual(ho.trim_start(ws, 10.0, 16.0), 10.0, "klip jadi terlalu pendek -> tidak dipangkas")
        self.assertEqual(ho.trim_start(ws[:4], 10.0, 60.0), 10.0, "kata terlalu sedikit -> aman")


class HookTextTests(unittest.TestCase):
    def test_first_sentence(self):
        ws = words_from("Stop trading pakai emosi. Karena itu bikin rugi terus".split(), 10.0)
        ws[3]["raw"] = "emosi."
        self.assertEqual(ho.pick_hook_text(ws, 10.0), "Stop trading pakai emosi.")

    def test_long_sentence_cut_at_clause_or_ellipsis(self):
        long_ = "Kalau kamu belum punya dana darurat, jangan dulu belanja investasi apa pun yang kelihatan menggiurkan itu".split()
        ws = words_from(long_, 10.0)
        t = ho.pick_hook_text(ws, 10.0)
        self.assertLessEqual(len(t.split()), ho.MAX_WORDS)
        self.assertTrue(t.endswith("darurat") or t.endswith("…"), t)

    def test_skips_leading_filler_and_short_sentence(self):
        ws = words_from("Oke jadi gini. Bitcoin itu bukan investasi pemula".split(), 10.0)
        ws[2]["raw"] = "gini."
        t = ho.pick_hook_text(ws, 10.0)
        self.assertTrue(t.lower().startswith("bitcoin"), t)
        self.assertEqual(ho.pick_hook_text([], 0), "")

    def test_hook_text_never_exceeds_char_limit(self):
        ws = words_from("Kalau kamu belum punya dana darurat jangan dulu investasi apa pun".split(), 10.0)
        t = ho.pick_hook_text(ws, 10.0)
        self.assertLessEqual(len(t), ho.MAX_CHARS)
        self.assertTrue(t.endswith("…"), t)
        ws2 = words_from("Kalau kamu belum punya dana darurat, jangan dulu investasi apa pun".split(), 10.0)
        self.assertEqual(ho.pick_hook_text(ws2, 10.0), "Kalau kamu belum punya dana darurat")

    def test_wrap(self):
        lines = ho.wrap_hook("STOP TRADING PAKAI EMOSI KARENA BIKIN RUGI TERUS MENERUS HARI INI", 16, 3)
        self.assertLessEqual(len(lines), 3)
        self.assertTrue(all(len(x) <= 17 for x in lines))
        self.assertTrue(lines[-1].endswith("…"))

    def test_prepare_never_raises(self):
        self.assertEqual(ho.prepare("/tidak/ada.json", 5.0, 40.0)["start"], 5.0)
        tmp = Path(tempfile.mkdtemp())
        try:
            p = tmp / "t.json"
            p.write_text("{rusak", encoding="utf-8")
            self.assertEqual(ho.prepare(str(p), 5.0, 40.0)["hook_text"], "")
            segs = [{"start": 10.0, "end": 14.0, "text": "Eh jadi uang itu bukan soal gaji. Tapi soal kebiasaan harian kamu semua",
                     "words": [{"word": w, "start": 10.4 + i * 0.4, "end": 10.7 + i * 0.4}
                               for i, w in enumerate("Eh jadi uang itu bukan soal gaji. Tapi soal kebiasaan harian kamu semua".split())]}]
            p.write_text(json.dumps({"segments": segs}), encoding="utf-8")
            r = ho.prepare(str(p), 10.0, 60.0)
            self.assertGreater(r["start"], 10.0)
            self.assertIn("uang", r["hook_text"].lower())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class AssTests(unittest.TestCase):
    def test_hook_event_in_ass(self):
        style = SubtitleStyle()
        words = [{"text": "HALO", "start": 0.0, "end": 0.4, "ends_sentence": True, "ends_clause": False}]
        ass = SubtitleRenderer.build_ass(words, style, {"text": "Stop trading pakai emosi.", "seconds": 2.8})
        self.assertIn("Style: Hook,", ass)
        self.assertIn(",Hook,,0,0,0,,", ass)
        self.assertIn("STOP TRADING", ass)
        self.assertIn("\\N", ass, "teks panjang dibungkus manual (WrapStyle 2)")
        self.assertNotIn(",Hook,", SubtitleRenderer.build_ass(words, style) .split("[Events]")[1])

    def test_hook_only_without_words(self):
        self.assertIsNotNone(SubtitleRenderer.build_ass([], SubtitleStyle(), {"text": "Halo dunia semuanya"}))
        self.assertIsNone(SubtitleRenderer.build_ass([], SubtitleStyle(), None))

    @unittest.skipUnless(shutil.which("ffmpeg") and b" ass " in subprocess.run(
        ["ffmpeg", "-hide_banner", "-filters"], capture_output=True).stdout, "ffmpeg+libass tidak ada")
    def test_renders_with_ffmpeg(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            ass = SubtitleRenderer.build_ass([], SubtitleStyle(), {"text": "Stop trading pakai emosi karena bikin rugi terus", "seconds": 2.8})
            (tmp / "s.ass").write_text(ass, encoding="utf-8")
            r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0x223344:s=1080x1920:d=1:r=10",
                                "-vf", "ass=s.ass", "-frames:v", "3", "o.mp4"], cwd=tmp, capture_output=True)
            self.assertEqual(r.returncode, 0, r.stderr.decode()[-300:])
            self.assertTrue((tmp / "o.mp4").stat().st_size > 0)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
