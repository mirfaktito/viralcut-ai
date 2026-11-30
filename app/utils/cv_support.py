"""Pemeriksaan dukungan OpenCV untuk deteksi wajah (Haar cascade).

Catatan: OpenCV 5.x (mis. opencv-python 5.0.0.93, versi terbaru di PyPI) TIDAK menyertakan
cv2.CascadeClassifier maupun file haarcascade_*.xml, sehingga face tracking tidak bisa jalan.
Proyek ini memakai OpenCV 4.x:  python -m pip install "opencv-python>=4.8,<5"
"""
from pathlib import Path
from typing import Optional, Tuple

import cv2

from app.utils.logger import logger

FIX_COMMAND = 'python -m pip install "opencv-python>=4.8,<5"'
_warned = {"v": False}


def _cascade_dir() -> Optional[Path]:
    data = getattr(cv2, "data", None)
    base = getattr(data, "haarcascades", None)
    return Path(base) if base else None


def load_cascade(name: str):
    """Muat classifier Haar; None jika tidak tersedia di instalasi OpenCV ini."""
    if not hasattr(cv2, "CascadeClassifier"):
        return None
    base = _cascade_dir()
    if base is None or not (base / name).exists():
        return None
    classifier = cv2.CascadeClassifier(str(base / name))
    return None if classifier.empty() else classifier


def face_detection_status() -> Tuple[bool, str]:
    """(siap?, pesan). Siap bila Haar cascade ATAU model DNN wajah tersedia (lihat app/core/face_detect.py)."""
    try:
        from app.core.face_detect import detector_status
        return detector_status()
    except Exception:
        pass
    if load_cascade("haarcascade_frontalface_default.xml") is not None:
        return True, f"OpenCV {cv2.__version__}: deteksi wajah siap."
    return False, (f"OpenCV {cv2.__version__} tidak menyertakan Haar cascade (terjadi pada OpenCV 5.x), "
                   f"jadi Face Tracking & penempatan thumbnail memakai posisi tengah. "
                   f"Perbaiki dengan menjalankan: {FIX_COMMAND}")


def warn_once_if_unavailable() -> bool:
    ok, message = face_detection_status()
    if not ok and not _warned["v"]:
        _warned["v"] = True
        logger.warning(message)
    return ok
