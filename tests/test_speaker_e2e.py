"""Uji jalur lengkap pelacak pembicara dengan video sintetis + detektor wajah palsu (tanpa model DNN):
python -m unittest tests.test_speaker_e2e -v

Video 1280x720: dua 'wajah' tetap (kiri & kanan). Area mulut berkedip hanya saat orangnya 'bicara', dan audio berisi
semburan nada di waktu yang sama. Tanpa transkrip -> deteksi suara memakai audio, korelasi suara-mulut aktif.
Butuh FFmpeg.
"""
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np

from app.core import speaker_tracker as st
from app.core.face_detect import Face, RoiLayout
from app.utils.path_manager import get_ffmpeg

W, H, FPS, DUR = 1280, 720, 25, 24
FACES = [(230, 220, 130, 170), (920, 220, 130, 170)]          # x, y, w, h (koordinat sumber)
LAYOUT = RoiLayout(mouth=(0.22, 0.78, 0.62, 0.92), upper=(0.15, 0.85, 0.18, 0.50))


def speaking(person: int, t: float) -> bool:
    if person == 0:
        return t < 11.0 or 20.0 <= t < 24.0
    return 11.0 <= t < 20.0


class FakeDetector:
    name = "palsu"
    layout = LAYOUT

    def detect(self, bgr):
        s = bgr.shape[1] / float(W)
        return [Face(x * s, y * s, w * s, h * s, 0.99) for x, y, w, h in FACES]


def make_video(path: Path):
    rng = np.random.default_rng(3)
    sr = 16000
    t = np.arange(int(sr * DUR)) / sr
    audio = np.zeros_like(t)
    for p in (0, 1):
        on = np.array([speaking(p, x) for x in t[::160]]).repeat(160)[: len(t)]
        env = on * (0.35 + 0.35 * np.abs(np.sin(2 * np.pi * 3.2 * t + p)))
        audio += env * np.sin(2 * np.pi * (180 + 90 * p) * t)
    wav = path.with_suffix(".wav")
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(audio, -1, 1) * 30000).astype(np.int16).tobytes())
    cmd = [get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
           "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-i", str(wav), "-c:v", "libx264", "-preset", "ultrafast",
           "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    base = np.full((H, W, 3), 90, dtype=np.uint8)
    for x, y, w, h in FACES:
        base[y:y + h, x:x + w] = (150, 170, 200)
    for f in range(FPS * DUR):
        frame = base.copy()
        for p, (x, y, w, h) in enumerate(FACES):
            if speaking(p, f / FPS):
                my0, my1 = y + int(0.62 * h), y + int(0.92 * h)
                mx0, mx1 = x + int(0.22 * w), x + int(0.78 * w)
                frame[my0:my1, mx0:mx1] = rng.integers(40, 230, size=(my1 - my0, mx1 - mx0, 1), dtype=np.uint8)
        proc.stdin.write(frame.tobytes())
    proc.stdin.close()
    err = proc.stderr.read().decode()
    if proc.wait() != 0:
        raise RuntimeError(err[-500:])


class SpeakerE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="spk_e2e_"))
        cls.video = cls.tmp / "talk.mp4"
        make_video(cls.video)
        cls._orig = st.get_detector
        st.get_detector = lambda *a, **k: FakeDetector()

    @classmethod
    def tearDownClass(cls):
        st.get_detector = cls._orig
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_audio_envelope_matches_speech(self):
        env = st.audio_envelope(str(self.video), 0.0, float(DUR), st.ANALYSIS_FPS)
        self.assertIsNotNone(env)
        self.assertAlmostEqual(len(env), DUR * st.ANALYSIS_FPS, delta=3)
        self.assertGreater(env[int(5 * 8)], 0.2)

    def test_follows_speaker_without_transcript(self):
        plan = st.analyze_clip(str(self.video), 0.0, float(DUR), None, {"speaker_group_frame": False}, keep_debug=True)
        self.assertEqual(plan.mode, "speaker", plan.summary())
        self.assertTrue(plan.av_sync)
        crop_w = plan.crop_w
        cx_a = FACES[0][0] + FACES[0][2] / 2
        cx_b = FACES[1][0] + FACES[1][2] / 2
        self.assertLess(abs(plan.x_at(6.0) + crop_w / 2 - cx_a), 60)
        self.assertLess(abs(plan.x_at(16.0) + crop_w / 2 - cx_b), 60)
        self.assertLess(abs(plan.x_at(22.5) + crop_w / 2 - cx_a), 60)
        self.assertGreaterEqual(plan.switches, 2)
        self.assertEqual(len(plan.debug["tracks"]), 2)
        self.assertIn("crop=", plan.video_filter())

if __name__ == "__main__":
    unittest.main(verbosity=2)
