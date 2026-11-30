"""Suara narator.

Memakai `edge-tts` (suara neural Microsoft Edge, gratis, butuh internet). Bila paket belum terpasang atau jaringan
gagal, narasi tetap tampil sebagai teks di layar (durasi diperkirakan dari jumlah kata) dan review tetap bisa dirender.
"""
import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Optional, Tuple

from app.utils.logger import logger
from app.utils.path_manager import get_ffprobe

VOICES = {
    "Indonesia - Ardi (pria)": "id-ID-ArdiNeural",
    "Indonesia - Gadis (wanita)": "id-ID-GadisNeural",
    "English US - Guy (pria)": "en-US-GuyNeural",
    "English US - Aria (wanita)": "en-US-AriaNeural",
}
DEFAULT_VOICE = "id-ID-ArdiNeural"
WORDS_PER_SECOND = 2.5            # perkiraan kecepatan bicara untuk mode tanpa suara


class TTSUnavailable(RuntimeError):
    pass


def tts_available() -> bool:
    try:
        import edge_tts  # noqa: F401
        return True
    except ImportError:
        return False


def estimate_seconds(text: str, rate_percent: int = 0) -> float:
    words = max(1, len(text.split()))
    return words / (WORDS_PER_SECOND * (1.0 + rate_percent / 100.0)) + 0.3


def audio_duration(path: str) -> float:
    kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
    res = subprocess.run([get_ffprobe(), "-v", "quiet", "-print_format", "json", "-show_format", str(path)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kwargs)
    if res.returncode != 0:
        raise RuntimeError("ffprobe gagal membaca durasi audio narasi.")
    return float(json.loads(res.stdout).get("format", {}).get("duration", 0.0))


def _rate_arg(rate_percent: int) -> str:
    rate_percent = int(max(-50, min(50, rate_percent)))
    return f"{rate_percent:+d}%"


async def _save(text: str, voice: str, rate: str, out_path: str) -> None:
    import edge_tts
    await edge_tts.Communicate(text, voice, rate=rate).save(out_path)


def synthesize(text: str, out_path: str, voice: str = DEFAULT_VOICE, rate_percent: int = 0,
               retries: int = 2) -> float:
    """Buat file audio narasi (mp3). Return durasi detik. Raise TTSUnavailable bila tidak bisa."""
    if not tts_available():
        raise TTSUnavailable("Paket edge-tts belum terpasang (jalankan: python -m pip install edge-tts).")
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    last: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            asyncio.run(_save(text, voice or DEFAULT_VOICE, _rate_arg(rate_percent), str(out)))
            if out.exists() and out.stat().st_size > 800:
                return audio_duration(str(out))
            last = RuntimeError("file audio kosong")
        except Exception as e:                       # jaringan, suara tidak dikenal, dll.
            last = e
            logger.warning(f"edge-tts percobaan {attempt + 1} gagal: {e}")
    raise TTSUnavailable(f"Gagal membuat suara narasi: {last}")


def synthesize_or_estimate(text: str, out_path: str, voice: str, rate_percent: int) -> Tuple[Optional[str], float, str]:
    """Return (path_audio_atau_None, durasi, peringatan). Tidak pernah raise: gagal -> teks saja."""
    try:
        dur = synthesize(text, out_path, voice, rate_percent)
        return out_path, dur, ""
    except TTSUnavailable as e:
        return None, estimate_seconds(text, rate_percent), str(e)
