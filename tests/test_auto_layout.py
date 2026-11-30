"""Uji layout otomatis (v1.14.0): klasifikasi jenis shot (data sintetis) + render nyata dengan video sintetis
(stream+facecam, tanpa wajah, campuran) dan detektor wajah palsu. python -m unittest tests.test_auto_layout -v"""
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
from app.core.layout_plan import (LayoutPlan, ShotLayout, _step_expr, classify_shot, classify_shots, plan_auto_layout,
                                  smooth_segments)
from app.utils.path_manager import get_ffmpeg

W0, H0, FPS_A = 1920, 1080, 8.0


def tracks(n, specs):
    """specs: list of dict(x, y, h, live=True, pf=1.0, jitter=0.0) -> array (present, cx, cy, fh, act)."""
    T = len(specs)
    rng = np.random.default_rng(1)
    present = np.zeros((T, n), dtype=bool)
    cx, cy = np.zeros((T, n)), np.zeros((T, n))
    fh, act = np.zeros((T, n)), np.zeros((T, n))
    for k, sp in enumerate(specs):
        cnt = int(n * sp.get("pf", 1.0))
        present[k, :cnt] = True
        cx[k] = sp["x"] * W0 + rng.normal(0, sp.get("jitter", 0.0) * W0, n)
        cy[k] = sp["y"] * H0 + rng.normal(0, sp.get("jitter", 0.0) * H0, n)
        fh[k] = sp["h"] * H0
        act[k] = (rng.uniform(0.3, 2.0, n) if sp.get("live", True) else 0.0)
    return present, cx, cy, fh, act


def kind_of(specs, n=160):
    present, cx, cy, fh, act = tracks(n, specs)
    shots = classify_shots(present, cx, cy, fh, act, np.zeros(n, dtype=int), [], W0, H0, n / FPS_A)
    return shots[0].kind


class ClassificationTests(unittest.TestCase):
    def test_small_static_live_face_in_corner_is_facecam(self):
        self.assertEqual(kind_of([dict(x=0.90, y=0.84, h=0.16)]), "stream")
        self.assertEqual(kind_of([dict(x=0.10, y=0.15, h=0.12)]), "stream")          # pojok kiri atas

    def test_static_portrait_icon_without_motion_is_not_a_person(self):
        self.assertEqual(kind_of([dict(x=0.92, y=0.10, h=0.08, live=False)]), "fit")  # ikon HUD game

    def test_big_single_face_is_speaker(self):
        self.assertEqual(kind_of([dict(x=0.5, y=0.45, h=0.40)]), "speaker")

    def test_podcast_two_faces_is_speaker(self):
        self.assertEqual(kind_of([dict(x=0.25, y=0.45, h=0.22, jitter=0.01), dict(x=0.75, y=0.45, h=0.22, jitter=0.01)]),
                         "speaker")

    def test_four_small_faces_in_a_row_is_not_a_facecam(self):
        specs = [dict(x=x, y=0.55, h=0.10, jitter=0.004) for x in (0.15, 0.38, 0.62, 0.85)]
        self.assertEqual(kind_of(specs), "speaker")

    def test_facecam_plus_big_face_is_speaker(self):
        self.assertEqual(kind_of([dict(x=0.90, y=0.84, h=0.16), dict(x=0.5, y=0.45, h=0.40, jitter=0.01)]), "speaker")

    def test_no_faces_or_fleeting_faces_is_fit(self):
        self.assertEqual(kind_of([]) if False else classify_shot([])[0], "fit")
        self.assertEqual(kind_of([dict(x=0.5, y=0.5, h=0.2, pf=0.2)]), "fit")        # wajah sekilas di game

    def test_moving_small_face_in_corner_is_not_a_facecam(self):
        self.assertEqual(kind_of([dict(x=0.88, y=0.84, h=0.14, jitter=0.06)]), "speaker")


class CompositionTests(unittest.TestCase):
    def test_short_segment_is_absorbed_and_same_kinds_merge(self):
        segs = smooth_segments([ShotLayout("speaker", 0, 10), ShotLayout("fit", 10, 10.6), ShotLayout("speaker", 10.6, 20)])
        self.assertEqual([(s.kind, s.t0, s.t1) for s in segs], [("speaker", 0, 20)])

    def test_step_expression(self):
        self.assertEqual(_step_expr([(0.0, 100.0)]), "100")
        self.assertEqual(_step_expr([(0.0, 100.0), (6.0, 220.0)]), "if(lt(t,6.000),100,220)")
        self.assertEqual(_step_expr([(0, 1), (2, 2), (4, 3)]), "if(lt(t,2.000),1,if(lt(t,4.000),2,3))")

    def test_fit_only_graph(self):
        g = LayoutPlan.fit_only(1920, 1080, 10).build()
        self.assertTrue(g.startswith("null[in0];[in0]split=2"))
        self.assertTrue(g.endswith("[out0]null"))

    def test_mixed_layers_use_overlay_with_enable_windows(self):
        n = 240
        present, cx, cy, fh, act = tracks(n, [dict(x=0.90, y=0.84, h=0.16), dict(x=0.5, y=0.45, h=0.40, jitter=0.01)])
        present[1, :80] = False                                       # shot 1 (0-10 dtk): hanya facecam
        present[0, 80:] = False                                       # shot 2: hanya wajah besar
        shot = np.zeros(n, dtype=int)
        shot[80:] = 1
        lay = plan_auto_layout(present, cx, cy, np.full((2, n), 150.0), fh, act, shot, [10.0], FPS_A, W0, H0, 30.0,
                               "crop=608:1080:100:0")
        self.assertEqual([s.kind for s in lay.segments], ["stream", "speaker"])
        g = lay.build()
        self.assertTrue(g.startswith("split=2[in0][in1]"))
        self.assertIn("overlay=enable='between(t,0.000,10.000)'", g)
        self.assertIn("vstack=inputs=2[out", g)
        self.assertEqual(lay.dominant(), "speaker")
        self.assertIn("konten + facecam", lay.summary())

    def test_trim_only_affects_speaker_layer(self):
        n = 240
        present, cx, cy, fh, act = tracks(n, [dict(x=0.90, y=0.84, h=0.16), dict(x=0.5, y=0.45, h=0.40, jitter=0.01)])
        present[1, :80] = False
        present[0, 80:] = False
        shot = np.zeros(n, dtype=int)
        shot[80:] = 1
        lay = plan_auto_layout(present, cx, cy, np.full((2, n), 150.0), fh, act, shot, [10.0], FPS_A, W0, H0, 30.0,
                               "crop=608:1080:100:0")
        with_trim = lay.build(16.0)
        self.assertEqual(with_trim.count("trunc(ih*0.8400/2)*2"), 1, "pemotongan hanya pada layer speaker")
        self.assertNotIn("trunc", lay.build(0.0))


# ------------------------------------------------------------------------------------------ render nyata
W, H, FPS, DUR = 1280, 720, 25, 12
CAM_RECT = (900, 420, 340, 285)                    # x, y, w, h  (pojok kanan bawah)
FACE_BOX = (1010, 495, 120, 150)
BIG_FACE = (480, 150, 320, 420)
ORANGE, CAM_BG, WHITE = (30, 130, 255), (30, 30, 30), (255, 255, 255)
LAYOUT = RoiLayout(mouth=(0.22, 0.78, 0.62, 0.92), upper=(0.15, 0.85, 0.18, 0.50))


class FakeDetector:
    name = "palsu"
    layout = LAYOUT

    def detect(self, bgr):
        s = bgr.shape[1] / float(W)
        out = []
        for box in (FACE_BOX, BIG_FACE):
            x, y, w, h = box
            if np.abs(bgr[int((y + 6) * s), int((x + 6) * s)].astype(int) - np.array(ORANGE)).sum() < 70:
                out.append(Face(x * s, y * s, w * s, h * s, 0.99))
        return out


def make_video(path: Path, mode: str):
    """mode: stream (seluruh klip), nofaces (batang warna), mixed (stream 6 dtk lalu wajah besar di latar putih)."""
    rng = np.random.default_rng(9)
    sr = 16000
    wav = path.with_suffix(".wav")
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(sr)
        w.writeframes((np.sin(2 * np.pi * 220 * np.arange(sr * DUR) / sr) * 6000).astype(np.int16).tobytes())
    cmd = [get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s",
           f"{W}x{H}", "-r", str(FPS), "-i", "-", "-i", str(wav), "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    bars = np.zeros((H, W, 3), dtype=np.uint8)
    for i, col in enumerate([(0, 0, 255), (0, 255, 0), (255, 0, 0), (0, 255, 255), (255, 0, 255), (255, 255, 0)]):
        bars[:, i * (W // 6):(i + 1) * (W // 6)] = col
    for f in range(FPS * DUR):
        ts = f / FPS
        if mode == "nofaces":
            frame = bars.copy()
        elif mode == "mixed" and ts >= 6.0:
            frame = np.full((H, W, 3), WHITE, dtype=np.uint8)
            x, y, w, h = BIG_FACE
            frame[y:y + h, x:x + w] = ORANGE
            my0, my1, mx0, mx1 = y + int(0.62 * h), y + int(0.92 * h), x + int(0.22 * w), x + int(0.78 * w)
            frame[my0:my1, mx0:mx1] = rng.integers(40, 230, size=(my1 - my0, mx1 - mx0, 1), dtype=np.uint8)
        else:
            frame = np.full((H, W, 3), (60, 40, 20), dtype=np.uint8)
            gx = (f * 9) % (W - 400)
            frame[80:200, gx:gx + 150] = (200, 0, 200)          # kotak "game" magenta bergerak
            frame[300:380, (W - 300 - gx) % (W - 400):(W - 300 - gx) % (W - 400) + 150] = (0, 220, 220)
            cx_, cy_, cw_, ch_ = CAM_RECT
            frame[cy_:cy_ + ch_, cx_:cx_ + cw_] = CAM_BG
            x, y, w, h = FACE_BOX
            frame[y:y + h, x:x + w] = ORANGE
            my0, my1, mx0, mx1 = y + int(0.62 * h), y + int(0.92 * h), x + int(0.22 * w), x + int(0.78 * w)
            frame[my0:my1, mx0:mx1] = rng.integers(40, 230, size=(my1 - my0, mx1 - mx0, 1), dtype=np.uint8)
        proc.stdin.write(frame.tobytes())
    proc.stdin.close()
    err = proc.stderr.read().decode()
    proc.stderr.close()
    if proc.wait() != 0:
        raise RuntimeError(err[-400:])


def frac(img, col, tol=60):
    return float((np.abs(img.astype(int) - np.array(col)).sum(axis=2) < tol).mean())


def grab(path, t, png):
    subprocess.run([get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-ss", str(t), "-i", str(path),
                    "-frames:v", "1", str(png)], check=True)
    return cv2.imread(str(png))


class AutoLayoutRenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="auto_layout_"))
        cls.videos = {}
        for m in ("stream", "nofaces", "mixed"):
            cls.videos[m] = cls.tmp / f"{m}.mp4"
            make_video(cls.videos[m], m)
        cls._orig = st.get_detector
        st.get_detector = lambda *a, **k: FakeDetector()

    @classmethod
    def tearDownClass(cls):
        st.get_detector = cls._orig
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _plan(self, mode):
        return FFmpegEngine.compute_crop_plan(str(self.videos[mode]), 0.0, float(DUR), True, None, {"crop_mode": "auto"})

    def _render(self, mode, plan, name, trim=0):
        out = self.tmp / name
        flt = plan.apply_trim(plan.video_filter, trim, False) if trim else plan.video_filter
        FFmpegEngine.cut_video(str(self.videos[mode]), str(out), 0.0, float(DUR), vertical_crop=True,
                               burn_subtitle=False, encoder_mode="cpu", crop_filter=flt)
        return out

    def test_stream_with_facecam_game_on_top_facecam_enlarged_below(self):
        plan = self._plan("stream")
        self.assertEqual(plan.mode, "auto")
        self.assertIn("konten + facecam 100%", plan.detail)
        out = self._render("stream", plan, "stream_out.mp4", trim=16)       # trim default tidak boleh memotong facecam
        img = grab(out, 3.0, self.tmp / "s3.png")
        self.assertEqual(img.shape[:2], (1920, 1080))
        top, bottom = img[:1160], img[1160:]
        self.assertGreater(frac(top, (200, 0, 200)) + frac(top, (0, 220, 220)), 0.01, "konten game tampil di atas")
        self.assertGreater(frac(bottom, ORANGE), 0.12, "wajah facecam diperbesar di bawah")
        self.assertLess(frac(bottom, (200, 0, 200)) + frac(bottom, (0, 220, 220)), 0.01, "tanpa konten game di blok facecam")

    def test_no_faces_shows_whole_frame_with_blur_instead_of_cropping(self):
        plan = self._plan("nofaces")
        self.assertIn("tampil utuh", plan.detail)
        out = self._render("nofaces", plan, "fit_out.mp4", trim=16)
        img = grab(out, 3.0, self.tmp / "f3.png")
        row = img[960]                                   # tengah vertikal: frame sumber utuh, 6 batang warna
        for i, col in enumerate([(0, 0, 255), (0, 255, 0), (255, 0, 0), (0, 255, 255), (255, 0, 255), (255, 255, 0)]):
            px = row[int((i + 0.5) * 1080 / 6)]
            self.assertLess(int(np.abs(px.astype(int) - np.array(col)).sum()), 90, f"batang {i} harus terlihat utuh")
        self.assertGreater(float(img[60].mean()), 20, "area atas berisi latar blur, bukan hitam")

    def test_mixed_stream_then_closeup_uses_both_layouts(self):
        plan = self._plan("mixed")
        self.assertIn("konten + facecam", plan.detail)
        self.assertIn("ikuti pembicara", plan.detail)
        out = self._render("mixed", plan, "mixed_out.mp4")
        a = grab(out, 3.0, self.tmp / "m3.png")
        b = grab(out, 9.0, self.tmp / "m9.png")
        self.assertGreater(frac(a[1160:], ORANGE), 0.10, "shot 1: layout stream")
        self.assertGreater(frac(b, ORANGE), 0.08, "shot 2: wajah besar dibingkai crop 9:16")
        self.assertGreater(frac(b, WHITE), 0.3, "shot 2 memakai layer pembicara (latar putih memenuhi layar)")

    def test_still_filter_for_thumbnail_renders(self):
        plan = self._plan("stream")
        out = self.tmp / "still.png"
        r = subprocess.run([get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(self.videos["stream"]),
                            "-vf", plan.still_filter + ",scale=1080:1920,setsar=1", "-frames:v", "1", str(out)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr[-300:])
        self.assertEqual(cv2.imread(str(out)).shape[:2], (1920, 1080))

    def test_other_modes_unchanged(self):
        plan = FFmpegEngine.compute_crop_plan(str(self.videos["stream"]), 0.0, float(DUR), True, None,
                                              {"crop_mode": "speaker"})
        self.assertNotEqual(plan.mode, "auto")
        self.assertIsNone(plan.builder)


if __name__ == "__main__":
    unittest.main(verbosity=2)
