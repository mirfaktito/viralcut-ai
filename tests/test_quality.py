"""Uji diagnosis kualitas (v1.14.1): perkiraan upscale, deteksi subtitle bawaan, dan efek trim pada ketajaman.
python -m unittest tests.test_quality -v   (butuh FFmpeg & OpenCV)"""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2
import numpy as np

from app.core.ffmpeg_engine import FFmpegEngine
from app.core.hardsub_detector import detect_burned_subtitles, frame_has_caption
from app.core.source_quality import quality_report, upscale_factor
from app.utils.path_manager import get_ffmpeg

W, H, FPS, DUR = 1280, 720, 25, 5


def natural_frame(seed=0, shirt=True):
    """Latar mirip video asli: gradasi + bercak besar + garis tipis (kalung/kabel) + bidang putih besar (baju)."""
    rng = np.random.default_rng(seed)
    base = np.tile(np.linspace(40, 140, W, dtype=np.uint8), (H, 1))
    img = cv2.cvtColor(base, cv2.COLOR_GRAY2BGR)
    for _ in range(6):
        cv2.circle(img, (int(rng.integers(100, W - 100)), int(rng.integers(100, H - 100))), int(rng.integers(40, 120)),
                   tuple(int(x) for x in rng.integers(30, 220, 3)), -1)
    if shirt:
        cv2.rectangle(img, (300, 520), (900, 700), (245, 245, 245), -1)        # baju putih besar di pita bawah
    cv2.line(img, (200, 100), (700, 600), (255, 255, 255), 2)
    return cv2.GaussianBlur(img, (5, 5), 0)


def with_caption(img, text="Ini contoh subtitle bawaan yang tertanam"):
    out = img.copy()
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 1.4, 4)
    x, y = (W - tw) // 2, H - 60
    cv2.putText(out, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (0, 0, 0), 9, cv2.LINE_AA)       # outline hitam
    cv2.putText(out, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (255, 255, 255), 3, cv2.LINE_AA)
    return out


def write_video(path: Path, caption: bool):
    cmd = [get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}",
           "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16", "-pix_fmt", "yuv420p", str(path)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    for f in range(FPS * DUR):
        img = natural_frame(f // 5)
        proc.stdin.write((with_caption(img) if caption else img).tobytes())
    proc.stdin.close()
    err = proc.stderr.read().decode()
    proc.stderr.close()
    if proc.wait() != 0:
        raise RuntimeError(err[-300:])


class QualityReportTests(unittest.TestCase):
    def test_upscale_factors(self):
        self.assertAlmostEqual(upscale_factor(1920, 1080), 1.78, places=2)
        self.assertAlmostEqual(upscale_factor(1920, 1080, 16), 2.12, places=2)
        self.assertAlmostEqual(upscale_factor(1280, 720), 2.67, places=2)
        self.assertAlmostEqual(upscale_factor(640, 360, 16), 6.35, places=2)
        self.assertAlmostEqual(upscale_factor(1080, 1920), 1.0, places=2)         # sudah vertikal

    def test_levels(self):
        self.assertEqual(quality_report(1920, 1080, 16)["level"], "ok")
        self.assertEqual(quality_report(1280, 720, 0)["level"], "soft")
        self.assertEqual(quality_report(854, 480, 0)["level"], "bad")
        self.assertEqual(quality_report(640, 360, 16)["level"], "bad")
        self.assertIn("BURAM", quality_report(640, 360, 16)["message"])
        self.assertEqual(quality_report(0, 0)["level"], "unknown")


class CaptionDetectionTests(unittest.TestCase):
    def _gray(self, img):
        return cv2.cvtColor(cv2.resize(img, (640, 360)), cv2.COLOR_BGR2GRAY)

    def test_caption_frame_detected(self):
        self.assertTrue(frame_has_caption(self._gray(with_caption(natural_frame()))))

    def test_clean_frames_not_flagged(self):
        for seed in range(6):
            self.assertFalse(frame_has_caption(self._gray(natural_frame(seed))), f"seed {seed}")

    def test_yellow_caption_also_detected(self):
        img = natural_frame(shirt=False)          # kuning di atas putih nyaris tanpa kontras: bukan kasus subtitle nyata
        cv2.putText(img, "Subtitle kuning dua baris", (300, H - 100), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (0, 0, 0), 9, cv2.LINE_AA)
        cv2.putText(img, "Subtitle kuning dua baris", (300, H - 100), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (0, 255, 255), 3, cv2.LINE_AA)
        self.assertTrue(frame_has_caption(self._gray(img)))


class VideoDetectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="quality_"))
        cls.plain, cls.subbed = cls.tmp / "plain.mp4", cls.tmp / "subbed.mp4"
        write_video(cls.plain, False)
        write_video(cls.subbed, True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_video_without_hardsub_is_false(self):
        self.assertIs(detect_burned_subtitles(str(self.plain), 0.0, float(DUR)), False)

    def test_video_with_hardsub_is_true(self):
        self.assertIs(detect_burned_subtitles(str(self.subbed), 0.0, float(DUR)), True)

    def test_unreadable_video_is_undecided_not_false(self):
        self.assertIsNone(detect_burned_subtitles(str(self.tmp / "tidak_ada.mp4"), 0.0, 5.0))

    def test_skipping_trim_gives_sharper_output(self):
        """Tanpa trim, crop 9:16 memakai area sumber lebih besar -> hasil lebih tajam (gambar detail halus)."""
        rng = np.random.default_rng(3)
        src = self.tmp / "detail.mp4"
        cmd = [get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}",
               "-r", "25", "-i", "-", "-t", "2", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12", "-pix_fmt", "yuv420p",
               str(src)]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        tex = cv2.GaussianBlur(rng.integers(0, 255, (H, W, 3), dtype=np.uint8), (0, 0), 1.2)
        for _ in range(50):
            p.stdin.write(tex.tobytes())
        p.stdin.close(), p.stderr.read(), p.wait()
        outs = {}
        for trim in (0, 16):
            flt = FFmpegEngine.add_bottom_trim("crop='min(iw,ih*9/16)':'min(ih,iw*16/9)'", trim)
            out = self.tmp / f"d{trim}.mp4"
            FFmpegEngine.cut_video(str(src), str(out), 0.0, 1.5, vertical_crop=True, burn_subtitle=False,
                                   encoder_mode="cpu", crop_filter=flt)
            png = self.tmp / f"d{trim}.png"
            subprocess.run([get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-ss", "0.5", "-i", str(out),
                            "-frames:v", "1", str(png)], check=True)
            outs[trim] = float(cv2.Laplacian(cv2.cvtColor(cv2.imread(str(png)), cv2.COLOR_BGR2GRAY), cv2.CV_64F).var())
        self.assertGreater(outs[0], outs[16] * 1.15, outs)


if __name__ == "__main__":
    unittest.main(verbosity=2)
