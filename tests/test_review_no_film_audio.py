"""Hak cipta: suara asli film tidak boleh ada di hasil review; hanya narasi TTS kita."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from app.core.review import narration
from app.core.review.review_renderer import ReviewRenderer, audio_filter
from app.utils.path_manager import get_ffmpeg


def _mean_volume(path):
    r = subprocess.run([get_ffmpeg(), "-i", str(path), "-vn", "-af", "volumedetect", "-f", "null", "-"],
                       stderr=subprocess.PIPE, text=True)
    m = re.search(r"mean_volume: (-?[\d.]+|-inf) dB", r.stderr)
    return float("-inf") if not m or m.group(1) == "-inf" else float(m.group(1))


class NoFilmAudioTests(unittest.TestCase):
    def test_filter_never_reads_source_audio(self):
        for has_narr in (True, False):
            self.assertNotIn("[0:a]", audio_filter(10, has_narr, 1))

    def test_rendered_beat_has_no_film_sound(self):
        d = Path(tempfile.mkdtemp())
        try:
            src = d / "film.mp4"
            subprocess.run([get_ffmpeg(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:r=15:d=6",
                            "-f", "lavfi", "-i", "sine=f=800:d=6", "-shortest", "-c:v", "libx264", "-c:a", "aac", str(src)],
                           check=True)
            self.assertGreater(_mean_volume(src), -30)               # sumber memang bersuara
            r = ReviewRenderer(str(src), {"encoder": "cpu"}, "16:9", "720p")
            out = d / "beat.mp4"
            r.render_beat({"id": 1, "start": 0.0, "duration": 4.0}, None, out, d)
            self.assertLess(_mean_volume(out), -60)                  # hening: tidak ada suara film
            # dengan narasi: hanya nada narator (440 Hz) yang terdengar, bukan 800 Hz film
            nar = d / "n.wav"
            subprocess.run([get_ffmpeg(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=440:d=1.5", str(nar)], check=True)
            out2 = d / "beat2.mp4"
            r.render_beat({"id": 2, "start": 0.0, "duration": 4.0}, {"text": "narasi uji", "audio": str(nar), "duration": 1.5}, out2, d)
            self.assertGreater(_mean_volume(out2), -50)
            hi = subprocess.run([get_ffmpeg(), "-i", str(out2), "-vn", "-af", "bandpass=f=800:width_type=h:w=40,volumedetect", "-f", "null", "-"],
                                stderr=subprocess.PIPE, text=True).stderr
            m = re.search(r"mean_volume: (-?[\d.]+|-inf) dB", hi)
            self.assertTrue(m.group(1) == "-inf" or float(m.group(1)) < -50)   # tidak ada energi 800 Hz
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_offline_narration_does_not_quote_dialog(self):
        beat = {"id": 2, "role": "scene", "energy_label": "sedang", "budget_words": 30,
                "text": "Aku tidak akan pernah memaafkan dirimu karena rahasia keluarga kita selama ini."}
        out = narration.heuristic_narration(beat, {"index": 1, "total_parts": 2}, {"title": "X"})
        self.assertNotIn("memaafkan dirimu", out)
        self.assertNotIn('"', out)


if __name__ == "__main__":
    unittest.main()
