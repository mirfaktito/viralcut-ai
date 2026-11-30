"""Deteksi subtitle yang sudah tertanam (hardsub) di video sumber (v1.14.1).

Memotong bagian bawah untuk menyembunyikan hardsub memperbesar gambar ~19% lagi; bila videonya TIDAK punya hardsub,
pemotongan itu hanya menurunkan ketajaman. Detektor ini mengambil ~14 frame dari rentang klip dan mencari GARIS TEKS di
pita bawah (72-98% tinggi): goresan tipis terang/gelap (top-hat/black-hat) yang membentuk baris horizontal.

Sengaja SENSITIF: salah-positif hanya berarti tetap dipotong seperti sebelumnya; salah-negatif (hardsub lolos) lebih
merugikan, jadi cukup 2 dari ~14 frame yang berteks untuk dianggap "ada subtitle". Return None bila tidak bisa memutuskan
(pemanggil sebaiknya tetap memotong)."""
import subprocess
import sys
from typing import Optional

import cv2
import numpy as np

from app.utils.logger import logger
from app.utils.path_manager import get_ffmpeg

FRAME_W, FRAME_H = 640, 360
BAND = (0.72, 0.98)
STROKE_THRESHOLD = 60          # kontras minimum goresan teks terhadap sekitarnya
ROW_FRACTION = 0.035           # sekian bagian lebar harus berisi goresan agar baris dihitung "teks"
MIN_TEXT_ROWS = 5              # tinggi minimum baris teks (berturut-turut) pada skala 640x360
MIN_FLAGGED = 2


def frame_has_caption(gray: np.ndarray) -> bool:
    """True bila pita bawah frame (grayscale 360x640) berisi baris teks seperti subtitle."""
    h = gray.shape[0]
    band = gray[int(BAND[0] * h):int(BAND[1] * h), :]
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    bright = cv2.morphologyEx(band, cv2.MORPH_TOPHAT, kernel)
    dark = cv2.morphologyEx(band, cv2.MORPH_BLACKHAT, kernel)
    strong = (bright > STROKE_THRESHOLD) | (dark > STROKE_THRESHOLD)
    rows = strong.mean(axis=1) > ROW_FRACTION
    run = best = 0
    for r in rows:
        run = run + 1 if r else 0
        best = max(best, run)
    return best >= MIN_TEXT_ROWS


def detect_burned_subtitles(video_path: str, start: float, end: float, samples: int = 14) -> Optional[bool]:
    dur = max(0.5, end - start)
    cmd = [get_ffmpeg(), "-hide_banner", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(video_path),
           "-vf", f"fps={samples / dur:.5f},scale={FRAME_W}:{FRAME_H},format=gray", "-frames:v", str(samples),
           "-f", "rawvideo", "-"]
    kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120, **kwargs)
    except Exception as e:
        logger.warning(f"Deteksi subtitle bawaan gagal dijalankan: {e}")
        return None
    size = FRAME_W * FRAME_H
    n = len(res.stdout) // size
    if res.returncode != 0 or n < 3:
        return None
    flagged = 0
    for i in range(n):
        frame = np.frombuffer(res.stdout[i * size:(i + 1) * size], dtype=np.uint8).reshape(FRAME_H, FRAME_W)
        flagged += frame_has_caption(frame)
    need = min(MIN_FLAGGED, max(1, n // 3))
    logger.info(f"Deteksi subtitle bawaan: {flagged}/{n} frame berteks (butuh >= {need}).")
    return flagged >= need
