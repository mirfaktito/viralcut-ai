"""Analisis film untuk mode Review: potongan adegan, energi audio, dan skor \"seberapa penting/menarik\" tiap adegan.

Semua dihitung LOKAL (FFmpeg + numpy + transkrip), tanpa token AI:
  1. Deteksi pergantian adegan  : filter `scene` FFmpeg pada video yang diperkecil (cepat).
  2. Kurva energi audio         : RMS per detik dari audio mono 8 kHz (ledakan, musik tegang, teriakan = energi tinggi).
  3. Adegan                     : potongan digabung/dipecah menjadi adegan 4-40 detik, lalu dihitung dialog,
                                  kata emosional, kerapatan potongan gambar, dan skor 0-100.

Hasil mahal (potongan + energi) disimpan di cache JSON agar analisis ulang instan.
Skor adalah ESTIMASI berbasis sinyal audio/gambar/teks; ia tidak \"mengerti\" cerita film.
"""
import json
import math
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable, Dict, List, Optional

import numpy as np

from app.core.hook_detector import RE_CURIOSITY, RE_EMOTION, RE_POWER, RE_TOKEN
from app.core.video_inspector import VideoInspector
from app.utils.logger import logger
from app.utils.path_manager import get_ffmpeg

HOP = 1.0                    # detik per sampel kurva energi
MIN_SCENE = 4.0
MAX_SCENE = 40.0
CACHE_VERSION = 1

ProgressCb = Optional[Callable[[float, str], None]]       # (0..1, pesan)
CancelCb = Optional[Callable[[], bool]]


class AnalysisCancelled(RuntimeError):
    pass


def _popen_kwargs() -> dict:
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}


# ----------------------------------------------------------------------------- potongan adegan
_PTS = re.compile(r"pts_time:([0-9]+(?:\.[0-9]+)?)")


def detect_scene_cuts(video_path: str, threshold: float = 0.30, duration: float = 0.0,
                      progress_cb: ProgressCb = None, cancel_cb: CancelCb = None) -> List[float]:
    """Waktu (detik) pergantian adegan. Video diperkecil dulu ke lebar 320 px agar cepat."""
    cmd = [get_ffmpeg(), "-hide_banner", "-nostats", "-loglevel", "info", "-progress", "pipe:1",
           "-i", str(Path(video_path).resolve()), "-an", "-sn",
           "-vf", f"scale=320:-2,select='gt(scene,{threshold})',showinfo", "-f", "null", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", **_popen_kwargs())
    cuts: List[float] = []
    err_tail: List[str] = []

    def read_err():
        for line in proc.stderr:
            m = _PTS.search(line) if "showinfo" in line else None
            if m:
                cuts.append(float(m.group(1)))
            else:
                err_tail.append(line)
                del err_tail[:-12]

    t = threading.Thread(target=read_err, daemon=True)
    t.start()
    try:
        for line in proc.stdout:
            if cancel_cb and cancel_cb():
                proc.kill()
                raise AnalysisCancelled("Analisis dibatalkan.")
            if progress_cb and duration > 0 and line.startswith("out_time_ms="):
                try:
                    progress_cb(min(1.0, float(line.split("=")[1]) / 1e6 / duration), "Mendeteksi pergantian adegan...")
                except ValueError:
                    pass
        proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
        t.join(timeout=5)
        for pipe in (proc.stdout, proc.stderr):
            try:
                pipe.close()
            except Exception:
                pass
    if proc.returncode not in (0, None):
        raise RuntimeError("FFmpeg gagal mendeteksi adegan:\n" + "".join(err_tail)[-600:])
    return sorted(set(round(c, 3) for c in cuts))


# ----------------------------------------------------------------------------- energi audio
def audio_energy_curve(video_path: str, hop: float = HOP, sr: int = 8000, duration: float = 0.0,
                       progress_cb: ProgressCb = None, cancel_cb: CancelCb = None) -> np.ndarray:
    """RMS audio per `hop` detik (array float). Kosong bila video tidak punya audio."""
    cmd = [get_ffmpeg(), "-hide_banner", "-loglevel", "error", "-i", str(Path(video_path).resolve()),
           "-vn", "-sn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **_popen_kwargs())
    chunk = int(sr * hop) * 2
    vals: List[float] = []
    try:
        while True:
            if cancel_cb and cancel_cb():
                proc.kill()
                raise AnalysisCancelled("Analisis dibatalkan.")
            buf = proc.stdout.read(chunk)
            if not buf:
                break
            a = np.frombuffer(buf[: len(buf) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
            vals.append(float(np.sqrt(np.mean(a * a))) if a.size else 0.0)
            if progress_cb and duration > 0 and len(vals) % 30 == 0:
                progress_cb(min(1.0, len(vals) * hop / duration), "Menganalisis energi audio...")
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        try:
            proc.stdout.close()
        except Exception:
            pass
    return np.array(vals, dtype=np.float32)


def normalize_energy(rms: np.ndarray, smooth: int = 3) -> np.ndarray:
    """RMS -> 0..1 (persentil 5-95 dari bagian yang tidak sunyi, dihaluskan)."""
    if rms.size == 0:
        return rms
    db = 20.0 * np.log10(np.maximum(rms, 1e-5))
    if smooth > 1 and db.size >= smooth:
        db = np.convolve(db, np.ones(smooth) / smooth, mode="same")
    live = db[db > -60.0]
    if live.size < 10:
        return np.zeros_like(db)
    lo, hi = np.percentile(live, 5), np.percentile(live, 95)
    if hi - lo < 1e-3:
        return np.full_like(db, 0.5)
    return np.clip((db - lo) / (hi - lo), 0.0, 1.0)


# ----------------------------------------------------------------------------- adegan
def _snap_points(a: float, b: float, parts: int, segments: List[Dict]) -> List[float]:
    """Titik pecah untuk memotong [a,b] menjadi `parts` bagian, digeser ke akhir kalimat terdekat (+-25%)."""
    span = (b - a) / parts
    points = [a]
    for k in range(1, parts):
        target = a + span * k
        near = [s["end"] for s in segments if abs(s["end"] - target) <= span * 0.25 and points[-1] + 2 < s["end"] < b - 2]
        points.append(min(near, key=lambda e: abs(e - target)) if near else target)
    points.append(b)
    return points


def build_scenes(cuts: List[float], duration: float, segments: List[Dict], energy: np.ndarray,
                 hop: float = HOP, min_scene: float = MIN_SCENE, max_scene: float = MAX_SCENE) -> List[Dict]:
    bounds = [0.0] + sorted(c for c in cuts if 0.0 < c < duration) + [float(duration)]
    merged: List[list] = []                           # [mulai, selesai, jumlah potongan asli]
    for a, b in zip(bounds[:-1], bounds[1:]):
        if b - a <= 0.05:
            continue
        if merged and ((b - a) < min_scene or (merged[-1][1] - merged[-1][0]) < min_scene):
            merged[-1][1] = b
            merged[-1][2] += 1
        else:
            merged.append([a, b, 1])
    if len(merged) > 1 and merged[0][1] - merged[0][0] < min_scene:      # adegan pertama terlalu pendek
        merged[1][0] = merged[0][0]
        merged[1][2] += merged[0][2]
        merged.pop(0)

    ranges = []
    for a, b, n in merged:
        if b - a <= max_scene:
            ranges.append((a, b, n))
            continue
        parts = math.ceil((b - a) / max_scene)
        pts = _snap_points(a, b, parts, segments)
        for x, y in zip(pts[:-1], pts[1:]):
            ranges.append((x, y, max(1, round(n / parts))))

    scenes: List[Dict] = []
    for a, b, n in ranges:
        length = b - a
        texts = [s["text"] for s in segments if s["end"] > a and s["start"] < b]
        text = " ".join(texts).strip()
        words = len(RE_TOKEN.findall(text))
        speech = sum(max(0.0, min(s["end"], b) - max(s["start"], a)) for s in segments)
        i0, i1 = int(a / hop), max(int(a / hop) + 1, int(math.ceil(b / hop)))
        chunk = energy[i0:i1] if energy.size else np.array([])
        e_mean = float(chunk.mean()) if chunk.size else 0.0
        e_peak = float(chunk.max()) if chunk.size else 0.0
        emo_hits = len(RE_EMOTION.findall(text)) + len(RE_POWER.findall(text)) + len(RE_CURIOSITY.findall(text))
        emo_rate = emo_hits / max(1, words)
        cut_rate = n / max(1.0, length) * 10.0
        score = (35 * e_mean + 15 * e_peak + 15 * min(1.0, words / (length * 2.0))
                 + 15 * min(1.0, emo_rate / 0.08) + 15 * min(1.0, cut_rate / 3.0)) * 100.0 / 95.0
        scenes.append({
            "id": len(scenes), "start": round(a, 2), "end": round(b, 2), "duration": round(length, 2),
            "energy": round(e_mean, 3), "peak": round(e_peak, 3), "words": words,
            "speech_ratio": round(min(1.0, speech / length), 3), "cut_rate": round(cut_rate, 2),
            "emotion": round(emo_rate, 3), "text": text, "score": round(min(100.0, score), 1),
        })
    return scenes


def energy_label(energy: float) -> str:
    return "tenang" if energy < 0.35 else ("sedang" if energy < 0.65 else "intens")


# ----------------------------------------------------------------------------- cache + pintu masuk
def _fingerprint(video_path: str) -> dict:
    st = Path(video_path).stat()
    return {"size": st.st_size, "mtime": int(st.st_mtime)}


def analysis_cache_path(video_path: str) -> Path:
    v = Path(video_path)
    return v.parent / "transcripts" / f"{v.stem}_review_analysis.json"


def analyze_video(video_path: str, segments: List[Dict], threshold: float = 0.30,
                  progress_cb: ProgressCb = None, cancel_cb: CancelCb = None, use_cache: bool = True) -> Dict:
    """Analisis lengkap. Return {duration, hop, cuts, energy(list 0..1), scenes}."""
    info = VideoInspector.inspect(video_path)
    duration = float(info.get("duration") or 0.0)
    if duration <= 0:
        raise RuntimeError("Durasi video tidak terbaca.")
    cache = analysis_cache_path(video_path)
    cuts = energy = None
    if use_cache and cache.exists():
        try:
            c = json.loads(cache.read_text(encoding="utf-8"))
            if (c.get("version") == CACHE_VERSION and c.get("fingerprint") == _fingerprint(video_path)
                    and abs(float(c.get("threshold", 0)) - threshold) < 1e-6):
                cuts, energy = c["cuts"], np.array(c["energy"], dtype=np.float32)
                logger.info("Analisis film: memakai cache.")
        except Exception:
            cuts = energy = None

    if cuts is None:
        def stage(lo, hi):
            return (lambda f, m: progress_cb(lo + (hi - lo) * f, m)) if progress_cb else None
        cuts = detect_scene_cuts(video_path, threshold, duration, stage(0.0, 0.6), cancel_cb)
        rms = audio_energy_curve(video_path, HOP, duration=duration, progress_cb=stage(0.6, 0.95), cancel_cb=cancel_cb)
        energy = normalize_energy(rms)
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps({
                "version": CACHE_VERSION, "fingerprint": _fingerprint(video_path), "threshold": threshold,
                "cuts": cuts, "energy": [round(float(x), 3) for x in energy]}), encoding="utf-8")
        except OSError as e:
            logger.warning(f"Cache analisis film tidak bisa disimpan: {e}")

    if progress_cb:
        progress_cb(0.97, "Menyusun adegan...")
    scenes = build_scenes(list(cuts), duration, segments, energy)
    logger.info(f"Analisis film: {len(cuts)} pergantian gambar -> {len(scenes)} adegan ({duration / 60:.1f} menit).")
    return {"duration": duration, "hop": HOP, "cuts": list(cuts),
            "energy": [float(x) for x in energy], "scenes": scenes,
            "width": info.get("width", 0), "height": info.get("height", 0)}
