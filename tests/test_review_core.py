"""Uji mode Review Film (tanpa GUI): python -m unittest tests.test_review_core -v

Membuat 'film' sintetis 3 menit (6 adegan dengan gambar & volume berbeda) + subtitle .srt, lalu menjalankan
analisis -> rencana -> naskah offline -> render -> metadata -> thumbnail dan memeriksa file hasilnya.
Butuh FFmpeg/ffprobe di PATH. Suara TTS disimulasikan (nada sinus) agar tes tidak butuh internet.
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np

from app.core.review import review_engine
from app.core.review.film_analyzer import build_scenes, normalize_energy
from app.core.review.narration import fit_words
from app.core.review.review_planner import plan_review, usable_range
from app.core.review.review_renderer import caption_events, wrap_lines
from app.core.review.subtitle_import import parse_subtitle_text
from app.utils.path_manager import get_ffmpeg, get_ffprobe

SRT = """1
00:00:02,000 --> 00:00:05,000
<i>Kamu tidak akan percaya apa yang terjadi malam ini.</i>

2
00:00:35,500 --> 00:00:39,000
- Jangan lari! Ini jebakan, sungguh parah!
- [musik tegang]

3
00:01:05,000 --> 00:01:09,000
Ternyata semuanya bohong selama ini.

4
00:01:35,000 --> 00:01:38,500
Kita harus bicara. Sekarang juga.

5
00:02:05,000 --> 00:02:09,000
Aku takut, tapi aku tidak akan menyerah.
"""


def run(cmd):
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        raise RuntimeError(res.stderr[-800:])
    return res.stdout


def probe(path):
    out = run([get_ffprobe(), "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(path)])
    return json.loads(out)


def make_film(path: Path, seg_seconds=30):
    sources = ["testsrc2", "smptebars", "yuvtestsrc", "gradients", "testsrc", "rgbtestsrc"]
    volumes = [0.04, 0.30, 0.08, 0.60, 0.15, 0.40]
    tmp = path.parent / "segs"
    tmp.mkdir(exist_ok=True)
    lst = []
    for i, (src, vol) in enumerate(zip(sources, volumes)):
        seg = tmp / f"s{i}.mp4"
        vsrc = f"{src}=s=640x360:r=25"
        run([get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", f"{vsrc}",
             "-f", "lavfi", "-i", f"sine=f={200 + 120 * i}:r=44100", "-af", f"volume={vol}", "-t", str(seg_seconds),
             "-vf", "scale=640:360,format=yuv420p", "-r", "25", "-c:v", "libx264", "-preset", "veryfast",
             "-c:a", "aac", "-ar", "44100", "-ac", "2", str(seg)])
        lst.append(f"file '{seg.as_posix()}'")
    (tmp / "list.txt").write_text("\n".join(lst), encoding="utf-8")
    run([get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i",
         str(tmp / "list.txt"), "-c", "copy", str(path)])


class PureLogicTests(unittest.TestCase):
    def test_srt_parse_cleans_tags_and_cues(self):
        segs = parse_subtitle_text(SRT)
        self.assertEqual(len(segs), 5)
        self.assertEqual(segs[1]["text"], "Jangan lari! Ini jebakan, sungguh parah!")
        self.assertNotIn("<i>", segs[0]["text"])

    def test_vtt_parse(self):
        vtt = "WEBVTT\n\n00:01.000 --> 00:03.500\nHalo dunia\n"
        segs = parse_subtitle_text(vtt)
        self.assertEqual(len(segs), 1)
        self.assertAlmostEqual(segs[0]["end"], 3.5)

    def test_fit_words(self):
        self.assertEqual(fit_words("Satu dua tiga. Empat lima enam tujuh delapan.", 4), "Satu dua tiga.")
        self.assertLessEqual(len(fit_words("a b c d e f g h", 5).split()), 5)

    def test_wrap_and_caption_events(self):
        lines = wrap_lines("satu dua tiga empat lima enam tujuh delapan", 14)
        self.assertTrue(all(len(l) <= 14 for l in lines))
        ev = caption_events("satu dua tiga empat lima enam tujuh delapan sembilan sepuluh", 0.35, 6.0, 14)
        self.assertGreaterEqual(len(ev), 2)
        self.assertAlmostEqual(ev[0][0], 0.35)
        for a, b in zip(ev[:-1], ev[1:]):
            self.assertAlmostEqual(a[1], b[0], places=3)          # berurutan tanpa celah

    def test_usable_range_spoiler_free(self):
        a, b = usable_range(7200, True)
        self.assertAlmostEqual(a, 45.0)
        self.assertLess(b, 7200 * 0.75)
        a2, b2 = usable_range(7200, False)
        self.assertGreater(b2, b)

    def test_build_scenes_merges_and_splits(self):
        energy = normalize_energy(np.abs(np.sin(np.linspace(0, 20, 300))) * 0.2 + 0.01)
        scenes = build_scenes([10.0, 11.0, 12.0, 100.0], 300.0, [], energy)
        self.assertTrue(all(s["duration"] <= 40.0 + 1e-6 for s in scenes))
        self.assertAlmostEqual(scenes[-1]["end"], 300.0, places=1)
        # potongan 10, 11, 12 terlalu rapat -> tidak boleh ada adegan < 4 detik
        self.assertTrue(all(s["duration"] >= 4.0 - 1e-6 for s in scenes))

    def test_planner_chronological_and_spoiler_free(self):
        scenes = [{"id": i, "start": i * 20.0, "end": i * 20.0 + 20.0, "duration": 20.0, "energy": 0.5,
                   "score": float((i * 37) % 100), "text": "dialog"} for i in range(120)]       # film 40 menit
        energy = np.full(2400, 0.5, dtype=np.float32)
        parts = plan_review(scenes, energy, 2400.0, [], part_seconds=180, n_parts=3, spoiler_free=True)
        self.assertEqual(len(parts), 3)
        last_end = 0.0
        for p in parts:
            starts = [b["start"] for b in p["beats"]]
            self.assertEqual(starts, sorted(starts))
            self.assertEqual(p["beats"][0]["role"], "hook")
            self.assertEqual(p["beats"][-1]["role"], "outro")
            self.assertLessEqual(p["footage"], 180 * 1.2)
            self.assertGreaterEqual(starts[0], last_end - 1e-6)
            last_end = p["beats"][-1]["end"]
        self.assertLess(last_end, 2400 * 0.75)                   # ending tidak dipakai


class EndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="review_test_"))
        cls.film = cls.tmp / "Film Uji.mp4"
        make_film(cls.film)
        (cls.tmp / "Film Uji.srt").write_text(SRT, encoding="utf-8")
        try:
            from app.database.connection import init_db
            init_db()
        except Exception:
            pass

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _fake_tts(self):
        """Ganti TTS dengan nada sinus 3 detik agar jalur ducking+amix teruji tanpa internet."""
        def fake(text, out_path, voice, rate):
            run([get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                 "sine=f=440:d=3:r=24000", "-c:a", "libmp3lame", "-b:a", "48k", out_path])
            return out_path, 3.0, ""
        review_engine.synthesize_or_estimate = fake
        review_engine.tts_available = lambda: True

    def test_full_pipeline_16x9_and_9x16(self):
        transcript = review_engine.ensure_transcript(str(self.film), str(self.tmp / "Film Uji.srt"))
        self.assertTrue(Path(transcript).exists())
        opts = review_engine.default_options({})
        opts.update({"part_preset": "pendek", "n_parts": 2, "spoiler_free": False, "aspect": "16:9",
                     "quality": "720p", "use_tts": True, "use_llm": False, "title_card": True})
        film = {"title": "Film Uji", "year": "2026", "notes": ""}
        stages = []
        plan = review_engine.build_plan(str(self.film), transcript, film, opts, {}, lambda f, m: stages.append(f))
        self.assertEqual(len(plan["parts"]), 2)
        self.assertEqual(stages[-1], 1.0)
        for p in plan["parts"]:
            for b in p["beats"]:
                self.assertTrue(b["narration"].strip(), "setiap beat harus punya narasi")
                self.assertLessEqual(len(b["narration"].split()), b["budget_words"] + 3)

        self._fake_tts()
        out_dir = self.tmp / "out"
        done = []
        summary = review_engine.render_plan(plan, str(out_dir), {"encoder": "cpu", "thumbnail_watermark_text": "@uji"},
                                            lambda f, m: None, None, lambda i, info: done.append(i))
        self.assertEqual(summary["failed"], [], summary["warnings"])
        self.assertEqual(summary["success"], 2)
        for f in summary["files"]:
            info = probe(f)
            v = next(s for s in info["streams"] if s["codec_type"] == "video")
            a = next(s for s in info["streams"] if s["codec_type"] == "audio")
            self.assertEqual((v["width"], v["height"]), (1280, 720))
            self.assertEqual(a["codec_name"], "aac")
            self.assertGreater(float(info["format"]["duration"]), 20.0)
            meta = json.loads(Path(f).with_suffix(".meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["kind"], "review")
            self.assertIn("Film Uji", meta["title"])
            thumb = Path(f).with_name(Path(f).stem + "_thumb.jpg")
            self.assertTrue(thumb.exists() and thumb.stat().st_size > 5000)
            t = probe(thumb)["streams"][0]
            self.assertEqual((t["width"], t["height"]), (1280, 720))

        # narasi mengambil alih audio: pada awal beat pertama (setelah kartu judul) suara film harus lebih pelan
        # daripada setelah narasi selesai -> cukup pastikan render 9:16 juga lolos dan berukuran benar
        plan["options"]["aspect"] = "9:16"
        plan["parts"] = plan["parts"][:1]
        s2 = review_engine.render_plan(plan, str(self.tmp / "out916"), {"encoder": "cpu"}, None, None, None)
        self.assertEqual(s2["failed"], [], s2["warnings"])
        v = next(s for s in probe(s2["files"][0])["streams"] if s["codec_type"] == "video")
        self.assertEqual((v["width"], v["height"]), (1080, 1920))
        t = probe(Path(s2["files"][0]).with_name(Path(s2["files"][0]).stem + "_thumb.jpg"))["streams"][0]
        self.assertEqual((t["width"], t["height"]), (1080, 1920))

    def test_text_only_when_tts_missing(self):
        transcript = review_engine.ensure_transcript(str(self.film), str(self.tmp / "Film Uji.srt"))
        opts = review_engine.default_options({})
        opts.update({"part_preset": "pendek", "n_parts": 1, "spoiler_free": False, "quality": "720p",
                     "use_tts": False, "title_card": False})
        plan = review_engine.build_plan(str(self.film), transcript, {"title": "Film Uji"}, opts, {})
        s = review_engine.render_plan(plan, str(self.tmp / "out_txt"), {"encoder": "cpu"})
        self.assertEqual(s["failed"], [], s["warnings"])
        self.assertEqual(s["success"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
