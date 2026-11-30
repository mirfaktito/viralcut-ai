"""Uji logika murni pelacak pembicara (tanpa video / tanpa Qt).  Jalankan:  python -m unittest discover -s tests -v"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.camera_path import (build_crop_filter, build_keyframes, build_x_expression, merge_close_cuts, rdp,  # noqa: E402
                                  spring_smooth)
from app.core.speaker_tracker import SENSITIVITY, TrackerParams, _speech_mask, speech_intervals  # noqa: E402


class CameraPathTests(unittest.TestCase):
    def test_static_path_gives_plain_crop(self):
        self.assertEqual(build_crop_filter(608, 1080, [(0.0, 300.0), (5.0, 300.4)]), "crop=608:1080:300:0")

    def test_expression_is_piecewise_linear(self):
        expr = build_x_expression([(0, 100), (1, 100), (2, 300), (3, 300)])
        self.assertIn("if(lt(t,1.000),100,", expr)
        self.assertIn("100+200.00*(t-1.000)", expr)

    def test_rdp_keeps_corners_and_drops_straight_points(self):
        pts = [(i * 0.1, 100.0) for i in range(10)] + [(1.0 + i * 0.1, 100.0 + 50 * i) for i in range(1, 6)]
        simp = rdp(pts, 1.0)
        self.assertLess(len(simp), len(pts))
        self.assertEqual(simp[0], pts[0])
        self.assertEqual(simp[-1], pts[-1])

    def test_spring_is_monotonic_and_does_not_overshoot(self):
        out = spring_smooth([0.0] * 5 + [500.0] * 60, 1 / 30, 0.12, 4000.0)
        self.assertTrue(all(b >= a - 1e-9 for a, b in zip(out, out[1:])))
        self.assertLessEqual(max(out), 500.0 + 1e-6)
        self.assertAlmostEqual(out[-1], 500.0, delta=1.0)

    def test_spring_snaps_at_cut(self):
        out = spring_smooth([0.0] * 10 + [800.0] * 10, 1 / 30, 0.12, 4000.0, snap_indexes=[10])
        self.assertEqual(out[10], 800.0)

    def test_cut_creates_a_jump_not_a_pan(self):
        times = [i / 30 for i in range(91)]
        xs = [100.0] * 45 + [700.0] * 46
        kfs = build_keyframes(times, xs, [(0, 44), (45, 90)], [1.5])
        before = [x for t, x in kfs if t < 1.5 - 0.014 + 1e-9]
        after = [x for t, x in kfs if t > 1.5 - 0.010 - 1e-9]
        self.assertTrue(all(abs(x - 100) < 1 for x in before))
        self.assertTrue(all(abs(x - 700) < 1 for x in after))
        self.assertTrue(all(b[0] > a[0] for a, b in zip(kfs, kfs[1:])))

    def test_many_switches_stay_under_keyframe_cap(self):
        times = [i / 30 for i in range(30 * 120 + 1)]
        xs, cur = [], 100.0
        for i in range(len(times)):
            if i % 60 == 0:
                cur = 100.0 if cur > 400 else 700.0
            xs.append(cur)
        sm = spring_smooth(xs, 1 / 30, 0.12, 4000.0)
        kfs = build_keyframes(times, sm, [(0, len(times) - 1)], [], max_keyframes=220)
        self.assertLessEqual(len(kfs), 220)
        self.assertLess(len(build_crop_filter(608, 1080, kfs)), 16000)    # di bawah batas baris perintah Windows (32.767)

    def test_merge_close_cuts(self):
        self.assertEqual(merge_close_cuts([0.05, 4.0, 4.1, 9.0, 59.99], 60.0), [4.0, 9.0])

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg tidak ada")
    def test_deeply_nested_expression_accepted_by_ffmpeg(self):
        times = [i / 30 for i in range(30 * 155 + 1)]
        xs, cur = [], 100.0
        for i in range(len(times)):
            if i % 48 == 0:                      # pergantian tiap 1,6 detik selama 155 detik (kasus terburuk)
                cur = 100.0 if cur > 400 else 700.0
            xs.append(cur)
        kfs = build_keyframes(times, spring_smooth(xs, 1 / 30, 0.12, 4000.0), [(0, len(times) - 1)], [])
        vf = build_crop_filter(404, 720, kfs) + ",scale=270:480"
        self.assertLess(len(vf), 30000)
        with tempfile.TemporaryDirectory() as tmp:
            res = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:d=155:r=5",
                                  "-vf", vf, "-pix_fmt", "yuv420p", str(Path(tmp) / "o.mp4")], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr[-500:])

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg tidak ada")
    def test_expression_accepted_by_ffmpeg(self):
        kfs = [(0, 100), (1, 100), (1.4, 500), (3, 500)]
        vf = build_crop_filter(404, 720, kfs) + ",scale=270:480"
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "o.mp4"
            res = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:d=3:r=25",
                                  "-vf", vf, "-pix_fmt", "yuv420p", str(out)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue(out.exists() and out.stat().st_size > 1000)


class SpeechGateTests(unittest.TestCase):
    def _write(self, tmp, words):
        path = Path(tmp) / "t.json"
        path.write_text(json.dumps({"segments": [{"start": 0, "end": 30, "text": "x", "words": words}]}), encoding="utf-8")
        return str(path)

    def test_intervals_relative_to_clip_and_merged(self):
        with tempfile.TemporaryDirectory() as tmp:
            words = [{"word": "a", "start": 10.0, "end": 10.3}, {"word": "b", "start": 10.5, "end": 10.9},
                     {"word": "c", "start": 15.0, "end": 15.4}]
            iv = speech_intervals(self._write(tmp, words), 10.0, 20.0)
            self.assertEqual(len(iv), 2)
            self.assertAlmostEqual(iv[0][1], 0.9 + 0.2, places=2)
            self.assertAlmostEqual(iv[1][0], 5.0 - 0.2, places=2)

    def test_no_transcript_means_no_gating(self):
        self.assertIsNone(speech_intervals(None, 0, 10))
        self.assertTrue(_speech_mask(None, 40, 8.0).all())

    def test_mask_marks_speech_only(self):
        mask = _speech_mask([(1.0, 2.0)], 80, 8.0)
        self.assertTrue(mask[int(1.5 * 8)])
        self.assertFalse(mask[int(5 * 8)])


class ParamsTests(unittest.TestCase):
    def test_defaults_and_clamping(self):
        p = TrackerParams.from_settings({"speaker_sensitivity": "tinggi", "speaker_min_hold": 99, "speaker_pan_style": "cut"})
        self.assertEqual(p.ratio, SENSITIVITY["tinggi"]["ratio"])
        self.assertEqual(p.hold_s, 10.0)
        self.assertEqual(p.style, "cut")
        q = TrackerParams.from_settings({"speaker_sensitivity": "ngawur", "speaker_min_hold": "abc"})
        self.assertEqual(q.ratio, SENSITIVITY["normal"]["ratio"])
        self.assertEqual(q.hold_s, 1.6)


if __name__ == "__main__":
    unittest.main()
