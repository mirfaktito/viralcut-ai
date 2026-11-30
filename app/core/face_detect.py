"""Deteksi wajah lokal untuk pelacak pembicara.

Urutan pilihan:
  1. DNN OpenCV (SSD ResNet-10, Caffe) - lebih tahan sudut wajah & ukuran kecil. Model (~10 MB) ada di folder
     `models/face_detector/`; bila hilang, aplikasi mencoba mengunduhnya SEKALI per sesi (lalu tersimpan permanen).
  2. Haar cascade bawaan OpenCV 4.x - cadangan bila model DNN tidak tersedia.
Semua berjalan di CPU, tanpa API berbayar.
"""
import math
import os
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

import cv2
import numpy as np

from config import MODELS_DIR
from app.utils.cv_support import load_cascade
from app.utils.logger import logger

MODEL_DIR = MODELS_DIR / "face_detector"
PROTO_PATH = MODEL_DIR / "deploy.prototxt"
MODEL_PATH = MODEL_DIR / "res10_300x300_ssd_iter_140000.caffemodel"
PROTO_URL = "https://raw.githubusercontent.com/opencv/opencv/4.x/samples/dnn/face_detector/deploy.prototxt"
MODEL_URL = ("https://raw.githubusercontent.com/opencv/opencv_3rdparty/"
             "dnn_samples_face_detector_20170830/res10_300x300_ssd_iter_140000.caffemodel")
MODEL_MIN_BYTES = 5_000_000
PROTO_MIN_BYTES = 5_000


@dataclass
class Face:
    x: float
    y: float
    w: float
    h: float
    conf: float = 1.0

    @property
    def cx(self) -> float:
        return self.x + self.w / 2.0

    @property
    def cy(self) -> float:
        return self.y + self.h / 2.0


def iou(a, b) -> float:
    """a, b = (x, y, w, h)."""
    ax2, ay2, bx2, by2 = a[0] + a[2], a[1] + a[3], b[0] + b[2], b[1] + b[3]
    iw = max(0.0, min(ax2, bx2) - max(a[0], b[0]))
    ih = max(0.0, min(ay2, by2) - max(a[1], b[1]))
    inter = iw * ih
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def _nms(faces: List[Face], thr: float = 0.35) -> List[Face]:
    kept: List[Face] = []
    for f in sorted(faces, key=lambda f: f.conf, reverse=True):
        if all(iou((f.x, f.y, f.w, f.h), (k.x, k.y, k.w, k.h)) < thr for k in kept):
            kept.append(f)
    return kept


# Bagian wajah yang dipakai untuk mengukur gerak mulut, sebagai pecahan dari kotak wajah (tiap detektor beda sedikit).
@dataclass(frozen=True)
class RoiLayout:
    mouth: Tuple[float, float, float, float]    # x0, x1, y0, y1
    upper: Tuple[float, float, float, float]    # area mata/dahi sebagai pembanding gerak kepala


DNN_LAYOUT = RoiLayout(mouth=(0.22, 0.78, 0.62, 0.92), upper=(0.15, 0.85, 0.18, 0.50))
HAAR_LAYOUT = RoiLayout(mouth=(0.22, 0.78, 0.62, 0.95), upper=(0.12, 0.88, 0.10, 0.45))


class DnnFaceDetector:
    name = "DNN SSD ResNet-10"
    layout = DNN_LAYOUT

    def __init__(self, proto: Path, model: Path, conf: float = 0.6):
        self.net = cv2.dnn.readNetFromCaffe(str(proto), str(model))
        self.conf = conf

    def _run(self, img) -> List[Tuple[float, float, float, float, float]]:
        blob = cv2.dnn.blobFromImage(img, 1.0, (300, 300), (104.0, 177.0, 123.0), swapRB=False, crop=False)
        self.net.setInput(blob)
        out = self.net.forward()
        res = []
        for i in range(out.shape[2]):
            c = float(out[0, 0, i, 2])
            if c >= self.conf:
                x1, y1, x2, y2 = (float(v) for v in out[0, 0, i, 3:7])
                res.append((x1, y1, x2, y2, c))
        return res

    @staticmethod
    def _tiles(w: int, h: int) -> List[Tuple[int, int]]:
        """Frame lebar dipindai dengan jendela persegi yang saling menimpa (wajah kecil tidak 'gepeng')."""
        if w <= h * 1.15:
            return [(0, w)]
        n = max(2, int(math.ceil((w - h) / (0.85 * h))) + 1)
        step = (w - h) / (n - 1)
        return [(int(round(i * step)), h) for i in range(n)]

    def _scan(self, bgr, windows: List[Tuple[int, int]]) -> List[Face]:
        h, w = bgr.shape[:2]
        faces: List[Face] = []
        for x0, tw in windows:
            for x1, y1, x2, y2, c in self._run(bgr[:, x0:x0 + tw]):
                fx, fy = x0 + x1 * tw, y1 * h
                fw, fh = (x2 - x1) * tw, (y2 - y1) * h
                fx, fy = max(0.0, fx), max(0.0, fy)
                fw, fh = min(fw, w - fx), min(fh, h - fy)
                if fw <= 4 or fh <= 4 or not (0.4 <= fw / fh <= 1.3):
                    continue
                faces.append(Face(fx, fy, fw, fh, c))
        return faces

    def detect(self, bgr) -> List[Face]:
        """Satu lintasan seluruh frame (cukup untuk wajah sedang/besar). Jendela persegi tambahan hanya dipakai bila tidak
        ada wajah, atau ada wajah kecil (<20% tinggi frame) yang mungkin terlewat saat frame lebar 'digepengkan'."""
        h, w = bgr.shape[:2]
        faces = self._scan(bgr, [(0, w)])
        tiles = self._tiles(w, h)
        if len(tiles) > 1 and (not faces or min(f.h for f in faces) < 0.20 * h):
            faces = _nms(faces + self._scan(bgr, tiles))
        return _nms(faces)


class HaarFaceDetector:
    name = "Haar cascade"
    layout = HAAR_LAYOUT

    def __init__(self, cascade):
        self.cascade = cascade

    def detect(self, bgr) -> List[Face]:
        h = bgr.shape[0]
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        min_side = max(24, int(h * 0.07))
        found = self.cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(min_side, min_side))
        return _nms([Face(float(x), float(y), float(w), float(hh), 1.0) for x, y, w, hh in found])


# ---------------------------------------------------------------------------------------------- pemilihan & unduhan
_lock = threading.Lock()
_state = {"detector": None, "resolved": False, "download_failed": False}


def _download(url: str, dest: Path, min_bytes: int) -> bool:
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(url, headers={"User-Agent": "ViralCutAI/1.11"})
        with urllib.request.urlopen(req, timeout=30) as resp, open(tmp, "wb") as f:
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
        if tmp.stat().st_size < min_bytes:
            raise IOError(f"ukuran file {tmp.stat().st_size} byte terlalu kecil")
        os.replace(tmp, dest)
        return True
    except Exception as e:
        logger.warning(f"Unduh model wajah gagal ({dest.name}): {e}")
        try:
            tmp.unlink()
        except OSError:
            pass
        return False


def dnn_files_ready() -> bool:
    try:
        return PROTO_PATH.exists() and PROTO_PATH.stat().st_size >= PROTO_MIN_BYTES \
            and MODEL_PATH.exists() and MODEL_PATH.stat().st_size >= MODEL_MIN_BYTES
    except OSError:
        return False


def ensure_dnn_model(allow_download: bool = True) -> bool:
    if dnn_files_ready():
        return True
    if not allow_download or _state["download_failed"]:
        return False
    logger.info("Model deteksi wajah (DNN) belum ada; mencoba mengunduh (~10 MB, sekali saja)...")
    ok = _download(PROTO_URL, PROTO_PATH, PROTO_MIN_BYTES) and _download(MODEL_URL, MODEL_PATH, MODEL_MIN_BYTES)
    if not ok:
        _state["download_failed"] = True
    return ok and dnn_files_ready()


def get_detector(allow_download: bool = True):
    """Detektor terbaik yang tersedia (di-cache per sesi). None bila tidak ada satu pun."""
    with _lock:
        if _state["resolved"]:
            return _state["detector"]
        detector = None
        if hasattr(cv2, "dnn") and hasattr(cv2.dnn, "readNetFromCaffe") and ensure_dnn_model(allow_download):
            try:
                detector = DnnFaceDetector(PROTO_PATH, MODEL_PATH)
            except Exception as e:
                logger.warning(f"Model DNN wajah tidak bisa dimuat ({e}); memakai Haar cascade.")
        if detector is None:
            cascade = load_cascade("haarcascade_frontalface_alt2.xml") or load_cascade("haarcascade_frontalface_default.xml")
            if cascade is not None:
                detector = HaarFaceDetector(cascade)
        _state["detector"] = detector
        # Jangan 'kunci' hasil Haar bila unduhan DNN belum dicoba (mis. offline sementara) - tapi cukup sekali per sesi
        _state["resolved"] = True
        logger.info(f"Detektor wajah: {detector.name if detector else 'TIDAK ADA'}")
        return detector


def reset_detector_cache():
    with _lock:
        _state.update({"detector": None, "resolved": False, "download_failed": False})


def detector_status() -> Tuple[bool, str]:
    """Teks status untuk UI (tanpa mengunduh apa pun)."""
    if hasattr(cv2, "dnn") and hasattr(cv2.dnn, "readNetFromCaffe") and dnn_files_ready():
        return True, f"OpenCV {cv2.__version__}: deteksi wajah DNN siap (model ada di folder models)."
    if load_cascade("haarcascade_frontalface_default.xml") is not None:
        return True, (f"OpenCV {cv2.__version__}: memakai Haar cascade. Model DNN yang lebih akurat belum ada di "
                      f"folder models/face_detector (akan diunduh otomatis saat render pertama bila internet tersedia).")
    return False, (f"OpenCV {cv2.__version__} tidak mendukung detektor wajah yang dipakai (terjadi pada OpenCV 5.x), "
                   f"jadi crop memakai posisi tengah. Perbaiki: python -m pip install \"opencv-python>=4.8,<5\"")
