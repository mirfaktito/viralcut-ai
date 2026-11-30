"""Uji mode split-screen (dua orang ditumpuk atas-bawah). python -m unittest tests.test_split_screen -v
Bagian logika murni (tanpa video) + render nyata dengan video sintetis & detektor wajah palsu (butuh FFmpeg, OpenCV)."""
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2
import numpy as np

from app.core import speaker_tracker as st
from app.core.face_detect import Face, RoiLayout
from app.core.ffmpeg_engine import FFmpegEngine
from app.core.split_layout import ASPECT, SplitLayout, build_split_filter, choose_pair, plan_split_layout
from app.utils.path_manager import get_ffmpeg

FPS_A = 8.0


def arrays(n, xs, fw=150.0, fh=200.0, y=400.0):
    T = len(xs)
    present = np.ones((T, n), dtype=bool)
    cx = np.tile(np.array(xs, dtype=float)[:, None], (1, n))
    return (present, cx, np.full((T, n), y), np.full((T, n), fw), np.full((T, n), fh))


class SplitPlanningTests(unittest.TestCase):
    def test_left_person_on_top_right_on_bottom(self):
        n = 160
        present, cx, cy, fw, fh = arrays(n, [1500.0, 400.0])        # track 0 di kanan, track 1 di kiri
        score = np.ones((2, n))
        shot = np.zeros(n, dtype=int)
        self.assertEqual(choose_pair(present, cx, fw, score, np.arange(n)), (1, 0))
        lay = plan_split_layout(present, cx, cy, fw, fh, score, shot, [], FPS_A, 1920, 1080, n / FPS_A)
        self.assertIsNotNone(lay)
        self.assertTrue(lay.full)
        self.assertLess(lay.still[0], lay.still[2], "x jendela atas (kiri) < x jendela bawah (kanan)")
        self.assertAlmostEqual(lay.cw / lay.ch, ASPECT, delta=0.02)

    def test_picks_two_highest_scores_among_three(self):
        n = 160
        present, cx, cy, fw, fh = arrays(n, [300.0, 960.0, 1620.0])
        score = np.zeros((3, n))
        score[0] = 5.0                                              # kiri paling aktif
        score[2] = 4.0                                              # kanan kedua
        score[1] = 0.2                                              # tengah diam
        self.assertEqual(choose_pair(present, cx, fw, score, np.arange(n)), (0, 2))

    def test_duplicate_track_of_same_person_is_not_a_second_person(self):
        n = 160
        present, cx, cy, fw, fh = arrays(n, [800.0, 830.0])         # dua track hampir di posisi sama
        self.assertIsNone(choose_pair(present, cx, fw, np.ones((2, n)), np.arange(n)))

    def test_single_person_clip_has_no_split(self):
        n = 160
        present, cx, cy, fw, fh = arrays(n, [800.0, 1400.0])
        present[1] = False
        lay = plan_split_layout(present, cx, cy, fw, fh, np.ones((2, n)), np.zeros(n, dtype=int), [], FPS_A, 1920, 1080,
                                n / FPS_A)
        self.assertIsNone(lay)

    def test_mixed_shots_produce_interval_and_overlay_filter(self):
        n = 240                                                     # 30 dtk; cut pada 10 dtk
        present, cx, cy, fw, fh = arrays(n, [400.0, 1500.0])
        shot = np.zeros(n, dtype=int)
        shot[80:] = 1
        present[1, 80:] = False                                     # shot 2: hanya satu orang
        lay = plan_split_layout(present, cx, cy, fw, fh, np.ones((2, n)), shot, [10.0], FPS_A, 1920, 1080, 30.0)
        self.assertFalse(lay.full)
        self.assertEqual(len(lay.intervals), 1)
        self.assertAlmostEqual(lay.intervals[0][1], 10.0, places=1)
        flt = build_split_filter(lay, "crop=606:1080:100:0")
        self.assertTrue(flt.startswith("split=3"))
        self.assertIn("overlay=enable='between(t,0.000,10.000)'", flt)

    def test_person_leaving_mid_shot_ends_split_without_any_cut(self):
        n = 240
        present, cx, cy, fw, fh = arrays(n, [400.0, 1500.0])
        present[1, 100:] = False                                    # B pergi di detik 12,5, tanpa cut kamera
        lay = plan_split_layout(present, cx, cy, fw, fh, np.ones((2, n)), np.zeros(n, dtype=int), [], FPS_A, 1920, 1080, 30.0)
        self.assertFalse(lay.full)
        self.assertAlmostEqual(lay.intervals[0][1], 100 / FPS_A, delta=0.2)

    def test_short_dropout_does_not_break_split(self):
        n = 240
        present, cx, cy, fw, fh = arrays(n, [400.0, 1500.0])
        present[1, 100:106] = False                                 # hilang 0,75 dtk (tertutup tangan)
        lay = plan_split_layout(present, cx, cy, fw, fh, np.ones((2, n)), np.zeros(n, dtype=int), [], FPS_A, 1920, 1080, 30.0)
        self.assertTrue(lay.full)

    def test_window_size_is_clamped_for_huge_faces(self):
        n = 160
        present, cx, cy, fw, fh = arrays(n, [400.0, 1500.0], fw=500.0, fh=700.0)
        lay = plan_split_layout(present, cx, cy, fw, fh, np.ones((2, n)), np.zeros(n, dtype=int), [], FPS_A, 1920, 1080,
                                n / FPS_A)
        self.assertLessEqual(lay.ch, 0.58 * 1080 + 1)

    def test_windows_stay_inside_frame(self):
        n = 160
        present, cx, cy, fw, fh = arrays(n, [60.0, 1880.0], y=1050.0)     # wajah di tepi frame
        lay = plan_split_layout(present, cx, cy, fw, fh, np.ones((2, n)), np.zeros(n, dtype=int), [], FPS_A, 1920, 1080,
                                n / FPS_A)
        for kf in (lay.top_x, lay.bot_x):
            self.assertTrue(all(0 <= v <= 1920 - lay.cw + 1 for _, v in kf))
        for kf in (lay.top_y, lay.bot_y):
            self.assertTrue(all(0 <= v <= 1080 - lay.ch + 1 for _, v in kf))


# ------------------------------------------------------------------------------------------ render nyata
W, H, FPS, DUR = 1280, 720, 25, 12
A_POS, B_POS = (200, 230, 130, 170), (950, 230, 130, 170)         # x, y, w, h
A_COL, B_COL, BG = (40, 200, 40), (30, 130, 255), (90, 90, 90)       # BGR
LAYOUT = RoiLayout(mouth=(0.22, 0.78, 0.62, 0.92), upper=(0.15, 0.85, 0.18, 0.50))


def speaking(person, t):
    return (t < 6.0) if person == 0 else (6.0 <= t < 12.0)


class FakeDetector:
    name = "palsu"
    layout = LAYOUT

    def detect(self, bgr):
        s = bgr.shape[1] / float(W)
        out = []
        for pos, col in ((A_POS, A_COL), (B_POS, B_COL)):
            x, y, w, h = pos
            probe = bgr[int((y + 4) * s), int((x + 4) * s)]
            if np.abs(probe.astype(int) - np.array(col)).sum() < 60:
                out.append(Face(x * s, y * s, w * s, h * s, 0.99))
        return out


def make_video(path: Path, cut_at=None):
    """cut_at: detik saat shot berganti ke shot yang hanya berisi orang A (B hilang, latar berbeda)."""
    rng = np.random.default_rng(5)
    sr = 16000
    t = np.arange(int(sr * DUR)) / sr
    audio = np.zeros_like(t)
    for p in (0, 1):
        on = np.array([speaking(p, x) for x in t[::160]]).repeat(160)[: len(t)]
        audio += on * (0.3 + 0.3 * np.abs(np.sin(2 * np.pi * 3.0 * t + p))) * np.sin(2 * np.pi * (200 + 80 * p) * t)
    wav = path.with_suffix(".wav")
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(sr)
        w.writeframes((np.clip(audio, -1, 1) * 30000).astype(np.int16).tobytes())
    cmd = [get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s",
           f"{W}x{H}", "-r", str(FPS), "-i", "-", "-i", str(wav), "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    for f in range(FPS * DUR):
        ts = f / FPS
        second_shot = cut_at is not None and ts >= cut_at
        frame = np.full((H, W, 3), (60, 60, 120) if second_shot else BG, dtype=np.uint8)
        people = [(0, A_POS, A_COL, "A")] + ([] if second_shot else [(1, B_POS, B_COL, "B")])
        for p, (x, y, w, h), col, label in people:
            frame[y:y + h, x:x + w] = col
            cv2.putText(frame, label, (x + 30, y + 120), cv2.FONT_HERSHEY_SIMPLEX, 3, (255, 255, 255), 6)
            if speaking(p, ts):
                my0, my1, mx0, mx1 = y + int(0.62 * h), y + int(0.92 * h), x + int(0.22 * w), x + int(0.78 * w)
                frame[my0:my1, mx0:mx1] = rng.integers(40, 230, size=(my1 - my0, mx1 - mx0, 1), dtype=np.uint8)
        proc.stdin.write(frame.tobytes())
    proc.stdin.close()
    err = proc.stderr.read().decode()
    proc.stderr.close()
    if proc.wait() != 0:
        raise RuntimeError(err[-400:])


def color_fraction(img, col, tol=45):
    return float((np.abs(img.astype(int) - np.array(col)).sum(axis=2) < tol).mean())


def grab(path, t, out_png):
    subprocess.run([get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-ss", str(t), "-i", str(path),
                    "-frames:v", "1", str(out_png)], check=True)
    return cv2.imread(str(out_png))


class SplitRenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="split_e2e_"))
        cls.full = cls.tmp / "two.mp4"
        make_video(cls.full)
        cls.mixed = cls.tmp / "mixed.mp4"
        make_video(cls.mixed, cut_at=6.0)
        cls._orig = st.get_detector
        st.get_detector = lambda *a, **k: FakeDetector()

    @classmethod
    def tearDownClass(cls):
        st.get_detector = cls._orig
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _plan(self, video):
        return st.analyze_clip(str(video), 0.0, float(DUR), None, {"crop_mode": "split"}, keep_debug=True)

    def _render(self, video, plan, name, trim=0):
        out = self.tmp / name
        flt = plan.video_filter()
        if trim:
            flt = FFmpegEngine.add_bottom_trim(flt, trim)
        FFmpegEngine.cut_video(str(video), str(out), 0.0, float(DUR), vertical_crop=True, burn_subtitle=False,
                               encoder_mode="cpu", crop_filter=flt)
        return out

    def test_two_people_stacked_left_on_top(self):
        plan = self._plan(self.full)
        self.assertIsNotNone(plan.split, plan.summary())
        self.assertTrue(plan.split.full)
        out = self._render(self.full, plan, "split_full.mp4")
        img = grab(out, 3.0, self.tmp / "f3.png")
        self.assertEqual(img.shape[:2], (1920, 1080))
        top, bot = img[:960], img[960:]
        self.assertGreater(color_fraction(top, A_COL), 0.04, "orang A (kiri) harus di atas")
        self.assertLess(color_fraction(top, B_COL), 0.005)
        self.assertGreater(color_fraction(bot, B_COL), 0.04, "orang B (kanan) harus di bawah")
        self.assertLess(color_fraction(bot, A_COL), 0.005)

    def test_split_survives_source_subtitle_trim(self):
        plan = self._plan(self.full)
        out = self._render(self.full, plan, "split_trim.mp4", trim=16)
        img = grab(out, 3.0, self.tmp / "t3.png")
        self.assertEqual(img.shape[:2], (1920, 1080))
        self.assertGreater(color_fraction(img[:960], A_COL), 0.03)
        self.assertGreater(color_fraction(img[960:], B_COL), 0.03)

    def test_mixed_shots_switch_layout_with_overlay(self):
        plan = self._plan(self.mixed)
        self.assertIsNotNone(plan.split, plan.summary())
        self.assertFalse(plan.split.full)
        self.assertEqual(len(plan.split.intervals), 1)
        self.assertTrue(5.5 <= plan.split.intervals[0][1] <= 8.0, plan.split.intervals)   # B pergi ~detik 6
        self.assertTrue(plan.video_filter().startswith("split=3"))
        out = self._render(self.mixed, plan, "split_mixed.mp4")
        a = grab(out, 3.0, self.tmp / "m3.png")          # shot split
        b = grab(out, 9.0, self.tmp / "m9.png")          # shot satu orang: layar penuh satu crop 9:16
        self.assertGreater(color_fraction(a[960:], B_COL), 0.03, "shot 1: B di bawah")
        self.assertLess(color_fraction(b, B_COL), 0.005, "shot 2 tidak punya B")
        top_b, bot_b = b[:960], b[960:]
        self.assertGreater(color_fraction(top_b, (60, 60, 120)) + color_fraction(bot_b, (60, 60, 120)), 0.3,
                           "shot 2 harus memakai layer tunggal (latar shot ke-2)")

    def test_still_filter_renders_one_frame_for_thumbnail(self):
        plan = self._plan(self.full)
        out = self.tmp / "still.png"
        res = subprocess.run([get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(self.full), "-vf",
                              plan.still_filter() + ",scale=1080:1920,setsar=1", "-frames:v", "1", str(out)],
                             capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr[-300:])
        self.assertEqual(cv2.imread(str(out)).shape[:2], (1920, 1080))

    def test_without_split_mode_nothing_changes(self):
        plan = st.analyze_clip(str(self.full), 0.0, float(DUR), None, {"crop_mode": "speaker"})
        self.assertIsNone(plan.split)
        self.assertNotIn("split=", plan.video_filter())


if __name__ == "__main__":
    unittest.main(verbosity=2)
