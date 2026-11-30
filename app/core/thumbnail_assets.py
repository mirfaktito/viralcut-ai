"""Pustaka asset thumbnail: folder asset yang bisa diatur pengguna + bentuk dekorasi bawaan (digambar lokal).

Prinsip hemat token: AI hanya (opsional) membuat FILE asset (lihat thumbnail_ai_assets.py). Semua penyusunan
thumbnail dikerjakan lokal dari asset di folder ini. Bila folder kosong, bentuk bawaan di bawah dipakai, jadi
thumbnail tetap menarik tanpa AI maupun internet.

Struktur folder asset (dibuat otomatis, pengguna bebas menambah file sendiri):
    backgrounds/  gambar latar (JPG/PNG)                     -> dipakai sebagai latar tata letak berbingkai
    overlays/     stiker/dekorasi PNG transparan             -> panah, ledakan, ikon, dll.
    badges/       label PNG transparan (teks ditaruh di atasnya)
    frames/       bingkai PNG transparan seukuran thumbnail  -> ditarik penuh ke 1080x1920
File hasil AI diberi awalan `ai_` agar mudah dikenali dan dihapus.
"""
import random
import shutil
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from config import ASSETS_DIR
from app.utils.logger import logger

IMG_EXT = (".png", ".jpg", ".jpeg", ".webp")
CATEGORIES: Dict[str, str] = {
    "backgrounds": "Latar belakang (JPG/PNG)",
    "overlays": "Stiker / dekorasi (PNG transparan)",
    "badges": "Badge / label (PNG transparan)",
    "frames": "Bingkai (PNG transparan)",
}
README_TEXT = (
    "Folder asset thumbnail ViralCut AI\n"
    "==================================\n"
    "Taruh gambar Anda sendiri di subfolder yang sesuai (atau pakai tombol 'Tambah asset' di Settings):\n"
    "  backgrounds/  latar belakang (JPG/PNG, bebas ukuran; rasio 9:16 paling bagus)\n"
    "  overlays/     stiker/dekorasi PNG TRANSPARAN (panah, ledakan, ikon, ...)\n"
    "  badges/       label PNG transparan; teks pendek ditaruh di tengahnya\n"
    "  frames/       bingkai PNG transparan (ditarik penuh ke 1080x1920)\n"
    "File berawalan 'ai_' dibuat oleh AI; hapus saja bila tidak suka.\n"
    "Tanpa asset sama sekali pun thumbnail tetap dibuat memakai bentuk bawaan aplikasi.\n"
)

# ------------------------------------------------------------------------------------------------
# Palet warna. head = warna teks utama, hl = sorotan kata kunci, accent = pita/bingkai/badge.
# ------------------------------------------------------------------------------------------------
PALETTES: Dict[str, dict] = {
    "kuning": {"bg1": "#FFC400", "bg2": "#FF9500", "accent": "#111111", "head": "#111111", "hl": "#D90429", "outline": "#FFFFFF", "dark_text": True},
    "merah":  {"bg1": "#C1121F", "bg2": "#5C0011", "accent": "#FFD400", "head": "#FFFFFF", "hl": "#FFD400", "outline": "#000000"},
    "biru":   {"bg1": "#0B4FD1", "bg2": "#061A4D", "accent": "#00E5FF", "head": "#FFFFFF", "hl": "#FFE600", "outline": "#000000"},
    "hijau":  {"bg1": "#0A8F4A", "bg2": "#03351B", "accent": "#B6FF00", "head": "#FFFFFF", "hl": "#B6FF00", "outline": "#000000"},
    "ungu":   {"bg1": "#7B2CBF", "bg2": "#240046", "accent": "#FF4FD8", "head": "#FFFFFF", "hl": "#FFE600", "outline": "#000000"},
    "oranye": {"bg1": "#FF7A00", "bg2": "#B83200", "accent": "#FFFFFF", "head": "#FFFFFF", "hl": "#FFE600", "outline": "#000000"},
    "gelap":  {"bg1": "#23232B", "bg2": "#08080A", "accent": "#00E5FF", "head": "#FFFFFF", "hl": "#FF2D55", "outline": "#000000"},
    "pink":   {"bg1": "#FF2D87", "bg2": "#8A0046", "accent": "#FFE600", "head": "#FFFFFF", "hl": "#FFE600", "outline": "#000000"},
}
PALETTE_KEYS = list(PALETTES.keys())


def hex_to_bgr(hex_color: str) -> Tuple[int, int, int]:
    h = hex_color.lstrip("#")
    if len(h) != 6:
        h = "FFFFFF"
    return int(h[4:6], 16), int(h[2:4], 16), int(h[0:2], 16)


def read_image(path, unchanged: bool = False):
    """Baca gambar aman untuk path Unicode di Windows. unchanged=True mempertahankan kanal alpha."""
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
        if data.size == 0:
            return None
        return cv2.imdecode(data, cv2.IMREAD_UNCHANGED if unchanged else cv2.IMREAD_COLOR)
    except Exception:
        return None


def to_bgra(img):
    """Pastikan gambar 4 kanal (BGRA)."""
    if img is None:
        return None
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    if img.shape[2] == 4:
        return img
    return cv2.cvtColor(img, cv2.COLOR_BGR2BGRA)


# ------------------------------------------------------------------------------------------------
# Perpustakaan asset di disk
# ------------------------------------------------------------------------------------------------
def default_assets_dir() -> Path:
    return ASSETS_DIR / "thumbnails"


def resolve_assets_dir(settings: Optional[dict]) -> Path:
    """Folder asset sesuai Settings; bila tidak bisa dibuat/ditulis, kembali ke folder bawaan aplikasi."""
    custom = ((settings or {}).get("thumbnail_assets_dir") or "").strip()
    for candidate in ([Path(custom)] if custom else []) + [default_assets_dir()]:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            for sub in CATEGORIES:
                (candidate / sub).mkdir(exist_ok=True)
            readme = candidate / "README.txt"
            if not readme.exists():
                readme.write_text(README_TEXT, encoding="utf-8")
            return candidate
        except OSError as e:
            logger.warning(f"Folder asset thumbnail '{candidate}' tidak bisa dipakai: {e}")
    return default_assets_dir()


class AssetLibrary:
    def __init__(self, settings: Optional[dict] = None):
        self.root = resolve_assets_dir(settings)

    def list(self, category: str) -> List[Path]:
        folder = self.root / category
        try:
            return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in IMG_EXT)
        except OSError:
            return []

    def counts(self) -> Dict[str, int]:
        return {cat: len(self.list(cat)) for cat in CATEGORIES}

    def total(self) -> int:
        return sum(self.counts().values())

    def ai_count(self) -> int:
        return sum(1 for cat in CATEGORIES for p in self.list(cat) if p.name.startswith("ai_"))

    def pick(self, category: str, rng: random.Random, exclude: Sequence[str] = ()) -> Optional[Path]:
        files = [p for p in self.list(category) if p.name not in exclude] or self.list(category)
        return rng.choice(files) if files else None

    def add_files(self, paths: Sequence[str], category: str) -> Tuple[int, int]:
        """Salin file pilihan pengguna ke subfolder kategori. Return (disalin, dilewati)."""
        if category not in CATEGORIES:
            raise ValueError(f"Kategori asset tidak dikenal: {category}")
        dest = self.root / category
        dest.mkdir(parents=True, exist_ok=True)
        copied = skipped = 0
        for src in paths:
            src_p = Path(src)
            if src_p.suffix.lower() not in IMG_EXT or not src_p.is_file():
                skipped += 1
                continue
            target = dest / src_p.name
            n = 1
            while target.exists():
                target = dest / f"{src_p.stem}_{n}{src_p.suffix}"
                n += 1
            try:
                shutil.copy2(src_p, target)
                copied += 1
            except OSError as e:
                logger.warning(f"Gagal menyalin asset {src_p}: {e}")
                skipped += 1
        return copied, skipped

    @staticmethod
    def load(path: Path, rgba: bool = False):
        img = read_image(path, unchanged=rgba)
        return to_bgra(img) if rgba else img


# ------------------------------------------------------------------------------------------------
# Bentuk bawaan (RGBA, digambar dengan supersampling agar tepinya halus)
# ------------------------------------------------------------------------------------------------
_SS = 3


def _canvas(w: int, h: int):
    return np.zeros((h * _SS, w * _SS, 4), dtype=np.uint8)


def _finish(img, w: int, h: int):
    return cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA)


def _pts(points, w, h):
    return (np.array(points, dtype=np.float32) * np.array([w * _SS, h * _SS], dtype=np.float32)).astype(np.int32)


def shape_arrow(color: str, w: int = 420, h: int = 300, outline: str = "#000000"):
    """Panah tebal menunjuk ke kanan (putar bila perlu)."""
    img = _canvas(w, h)
    body = [(0.04, 0.34), (0.58, 0.34), (0.58, 0.08), (0.97, 0.5), (0.58, 0.92), (0.58, 0.66), (0.04, 0.66)]
    p = _pts(body, w, h)
    cv2.fillPoly(img, [p], (*hex_to_bgr(outline), 255), lineType=cv2.LINE_AA)
    cv2.polylines(img, [p], True, (*hex_to_bgr(outline), 255), thickness=14 * _SS // 2, lineType=cv2.LINE_AA)
    inner = _pts([(0.08, 0.38), (0.62, 0.38), (0.62, 0.17), (0.90, 0.5), (0.62, 0.83), (0.62, 0.62), (0.08, 0.62)], w, h)
    cv2.fillPoly(img, [inner], (*hex_to_bgr(color), 255), lineType=cv2.LINE_AA)
    return _finish(img, w, h)


def shape_burst(color: str, size: int = 420, spikes: int = 16, outline: str = "#000000", inner_ratio: float = 0.78):
    """Bintang ledakan bergerigi (latar untuk badge angka/kata)."""
    img = _canvas(size, size)
    c = size * _SS / 2.0
    pts = []
    for i in range(spikes * 2):
        r = (0.5 if i % 2 == 0 else 0.5 * inner_ratio) * size * _SS * 0.97
        a = np.pi * i / spikes - np.pi / 2
        pts.append((c + r * np.cos(a), c + r * np.sin(a)))
    poly = np.array(pts, dtype=np.int32)
    cv2.fillPoly(img, [poly], (*hex_to_bgr(outline), 255), lineType=cv2.LINE_AA)
    shrink = (poly.astype(np.float32) - c) * 0.9 + c
    cv2.fillPoly(img, [shrink.astype(np.int32)], (*hex_to_bgr(color), 255), lineType=cv2.LINE_AA)
    return _finish(img, size, size)


def shape_sparkle(color: str, size: int = 200):
    """Kilau bintang empat sudut."""
    img = _canvas(size, size)
    pts = [(0.5, 0.0), (0.58, 0.42), (1.0, 0.5), (0.58, 0.58), (0.5, 1.0), (0.42, 0.58), (0.0, 0.5), (0.42, 0.42)]
    cv2.fillPoly(img, [_pts(pts, size, size)], (*hex_to_bgr(color), 255), lineType=cv2.LINE_AA)
    return _finish(img, size, size)


def shape_play(color: str, size: int = 240, outline: str = "#000000"):
    """Lingkaran dengan segitiga play."""
    img = _canvas(size, size)
    c = int(size * _SS / 2)
    cv2.circle(img, (c, c), int(size * _SS * 0.48), (*hex_to_bgr(outline), 255), -1, cv2.LINE_AA)
    cv2.circle(img, (c, c), int(size * _SS * 0.42), (*hex_to_bgr(color), 255), -1, cv2.LINE_AA)
    tri = _pts([(0.40, 0.30), (0.40, 0.70), (0.72, 0.5)], size, size)
    cv2.fillPoly(img, [tri], (255, 255, 255, 255), lineType=cv2.LINE_AA)
    return _finish(img, size, size)


def shape_pill(color: str, w: int = 520, h: int = 150, outline: str = "#000000"):
    """Label kapsul (teks ditaruh di tengahnya)."""
    img = _canvas(w, h)
    r = h * _SS // 2
    for col, inset in (((*hex_to_bgr(outline), 255), 0), ((*hex_to_bgr(color), 255), 9 * _SS)):
        x0, y0, x1, y1 = inset, inset, w * _SS - inset, h * _SS - inset
        rr = (y1 - y0) // 2
        cv2.rectangle(img, (x0 + rr, y0), (x1 - rr, y1), col, -1, cv2.LINE_AA)
        cv2.circle(img, (x0 + rr, (y0 + y1) // 2), rr, col, -1, cv2.LINE_AA)
        cv2.circle(img, (x1 - rr, (y0 + y1) // 2), rr, col, -1, cv2.LINE_AA)
    return _finish(img, w, h)


def gradient_background(w: int, h: int, c1: str, c2: str, rng: random.Random):
    """Latar gradasi diagonal + pola (garis diagonal atau titik halftone) + vignette halus. BGR."""
    b1, b2 = np.array(hex_to_bgr(c1), np.float32), np.array(hex_to_bgr(c2), np.float32)
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    t = np.clip((xs / w * 0.35 + ys / h * 0.65), 0, 1)[:, :, None]
    img = b1 * (1 - t) + b2 * t
    pattern = rng.choice(["stripes", "dots", "rays"])
    layer = np.zeros((h, w), np.uint8)
    if pattern == "stripes":
        step = rng.choice([70, 90, 120])
        for x in range(-h, w, step):
            cv2.line(layer, (x, h), (x + h, 0), 255, step // 3, cv2.LINE_AA)
    elif pattern == "dots":
        step = rng.choice([46, 60])
        for y in range(0, h, step):
            for x in range((y // step % 2) * (step // 2), w, step):
                cv2.circle(layer, (x, y), step // 5, 255, -1, cv2.LINE_AA)
    else:
        cx, cy, n = w // 2, int(h * 0.42), 22
        for i in range(n):
            a0, a1 = 2 * np.pi * i / n, 2 * np.pi * (i + 0.5) / n
            tri = np.array([(cx, cy), (cx + 2600 * np.cos(a0), cy + 2600 * np.sin(a0)),
                            (cx + 2600 * np.cos(a1), cy + 2600 * np.sin(a1))], np.int32)
            cv2.fillPoly(layer, [tri], 255, lineType=cv2.LINE_AA)
    img = img + (layer.astype(np.float32) / 255.0)[:, :, None] * 22.0
    vig = 1.0 - 0.38 * (((xs - w / 2) / (w / 2)) ** 2 + ((ys - h / 2) / (h / 2)) ** 2) / 2.0
    img = img * np.clip(vig, 0.55, 1.0)[:, :, None]
    return np.clip(img, 0, 255).astype(np.uint8)


def cover_resize(img, w: int, h: int, focus: Tuple[float, float] = (0.5, 0.5)):
    """Resize + crop agar gambar memenuhi w x h (seperti CSS object-fit: cover)."""
    ih, iw = img.shape[:2]
    scale = max(w / iw, h / ih)
    nw, nh = max(w, int(round(iw * scale))), max(h, int(round(ih * scale)))
    resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
    x0 = int(np.clip(focus[0] * nw - w / 2, 0, nw - w))
    y0 = int(np.clip(focus[1] * nh - h / 2, 0, nh - h))
    return resized[y0:y0 + h, x0:x0 + w]


def chroma_key_green(img_bgr) -> Optional[np.ndarray]:
    """Ubah latar hijau murni (#00FF00) jadi transparan -> BGRA. None bila hasil tidak masuk akal."""
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (40, 90, 70), (85, 255, 255))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    frac = float(mask.mean()) / 255.0
    if frac < 0.08 or frac > 0.88:
        return None
    alpha = cv2.GaussianBlur(255 - mask, (5, 5), 0)
    out = to_bgra(img_bgr.copy())
    # buang pantulan hijau di tepi objek
    edge = (alpha > 0) & (alpha < 255)
    out[edge, 1] = np.minimum(out[edge, 1], np.maximum(out[edge, 0], out[edge, 2]))
    out[:, :, 3] = alpha
    ys, xs = np.where(alpha > 20)
    if len(xs) == 0:
        return None
    return out[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
