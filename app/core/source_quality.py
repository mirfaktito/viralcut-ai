"""Perkiraan kualitas hasil crop 9:16 dari resolusi video sumber (v1.14.1). Murni hitung, tanpa I/O.

Crop 9:16 dari video 16:9 hanya memakai sebagian lebar frame lalu DIPERBESAR (upscale) ke 1080x1920:
  1080p -> jendela 607 px  -> diperbesar 1,78x   (baik)
  720p  -> jendela 405 px  -> diperbesar 2,67x   (agak lunak)
  480p  -> jendela 270 px  -> diperbesar 4,00x   (buram)
  360p  -> jendela 202 px  -> diperbesar 5,34x   (buram & berblok)
Memotong subtitle bawaan (trim) menambah perbesaran lagi (1/(1-trim)). Resolusi sumber adalah faktor terbesar kualitas;
encoder (CRF 19 / NVENC cq 21) tidak bisa mengembalikan detail yang tidak ada di sumber.
"""
from typing import Dict

OUT_W = 1080
SOFT_FROM = 2.2        # di atas ini mulai terasa lunak
BAD_FROM = 3.6         # di atas ini buram jelas


def upscale_factor(width: int, height: int, trim_percent: float = 0.0) -> float:
    """Berapa kali gambar sumber diperbesar untuk crop 9:16 pembicara (lebar jendela -> 1080 px)."""
    if width <= 0 or height <= 0:
        return 0.0
    crop_w = min(float(width), height * 9.0 / 16.0)
    k = 1.0 - max(0.0, min(40.0, float(trim_percent))) / 100.0
    return OUT_W / (crop_w * k)


def quality_report(width: int, height: int, trim_percent: float = 0.0) -> Dict:
    f = upscale_factor(width, height, trim_percent)
    if f <= 0:
        return {"upscale": 0.0, "level": "unknown", "message": ""}
    base = f"Resolusi sumber {width}x{height}: crop 9:16 diperbesar ±{f:.1f}×"
    if f <= SOFT_FROM:
        return {"upscale": f, "level": "ok", "message": f"{base} → kualitas baik."}
    if f <= BAD_FROM:
        return {"upscale": f, "level": "soft",
                "message": f"{base} → hasil agak lunak. Unduh/gunakan sumber 1080p dan matikan potong subtitle bila "
                           "video tidak punya subtitle bawaan."}
    return {"upscale": f, "level": "bad",
            "message": f"{base} → hasil akan BURAM dan berblok. Sumber beresolusi rendah; unduh ulang dalam 1080p "
                       "(Settings → Kualitas Unduhan; pasang Deno/Node bila YouTube hanya memberi 360p)."}
