"""Informasi & bantuan transkripsi Whisper (logika murni; tanpa Qt): perangkat, ukuran model, perkiraan waktu, kecepatan, ETA.

Tujuan: pengguna selalu tahu SEDANG APA aplikasi ini (mengunduh model / memuat / mendengarkan audio), pakai CPU atau GPU,
seberapa cepat, dan berapa lama lagi, serta diberi peringatan jujur bila model yang dipilih terlalu berat untuk komputernya.
"""
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

# Perkiraan kasar ukuran unduhan model (MB)
MODEL_MB = {"tiny": 75, "base": 145, "small": 484, "medium": 1530, "large": 3090, "large-v1": 3090, "large-v2": 3090,
            "large-v3": 3090, "turbo": 1600, "large-v3-turbo": 1600}

# Perkiraan kasar faktor waktu = (lama proses) / (lama audio). CPU modern 8 thread, int8, dengan timestamp per kata.
RTF_CPU = {"tiny": 0.06, "base": 0.10, "small": 0.30, "medium": 0.90, "large": 1.80, "turbo": 0.45}
RTF_GPU = {"tiny": 0.01, "base": 0.012, "small": 0.02, "medium": 0.04, "large": 0.07, "turbo": 0.03}
HEAVY_CPU = ("medium", "large")


def family(model: str) -> str:
    m = (model or "").lower()
    if "turbo" in m:
        return "turbo"
    for k in ("large", "medium", "small", "base", "tiny"):
        if m.startswith(k):
            return k
    return "small"


def format_hms(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    h, r = divmod(s, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def format_mb(nbytes: float) -> str:
    mb = nbytes / (1024 * 1024)
    return f"{mb / 1024:.2f} GB" if mb >= 1024 else f"{mb:.0f} MB"


def estimate_seconds(model: str, device: str, audio_seconds: float, threads: int = 8) -> float:
    """Perkiraan KASAR lama transkripsi. CPU dengan thread sedikit lebih lambat."""
    fam = family(model)
    if device == "cuda":
        return audio_seconds * RTF_GPU.get(fam, 0.05)
    scale = 1.0 if threads >= 8 else (8.0 / max(1, threads)) ** 0.8
    return audio_seconds * RTF_CPU.get(fam, 0.5) * scale


def advice(model: str, device: str, audio_seconds: float, threads: int = 8) -> str:
    """Saran singkat bila perkiraan waktu terlalu lama ('' bila wajar)."""
    est = estimate_seconds(model, device, audio_seconds, threads)
    if device == "cuda" or est < 20 * 60:
        return ""
    fam = family(model)
    better = {"large": "small atau medium", "medium": "small", "turbo": "small", "small": "base"}.get(fam, "base")
    return (f"⚠️ Model '{model}' di CPU diperkirakan butuh sekitar {format_hms(est)} untuk audio {format_hms(audio_seconds)}. "
            f"Untuk hasil cepat, pilih model {better}. Model besar hanya masuk akal bila ada GPU NVIDIA.")


# ------------------------------------------------------------------------------------------------ perangkat
def add_nvidia_dll_dirs() -> List[str]:
    """Windows: daftarkan folder DLL CUDA dari paket pip nvidia-cublas-cu12 / nvidia-cudnn-cu12 (bila terpasang)."""
    added: List[str] = []
    if sys.platform != "win32":
        return added
    for base in map(Path, sys.path):
        nv = base / "nvidia"
        if not nv.is_dir():
            continue
        for sub in nv.iterdir():
            b = sub / "bin"
            if b.is_dir() and str(b) not in os.environ.get("PATH", ""):
                try:
                    os.add_dll_directory(str(b))
                except (OSError, AttributeError):
                    pass
                os.environ["PATH"] = str(b) + os.pathsep + os.environ.get("PATH", "")
                added.append(str(b))
    return added


def gpu_info() -> Dict:
    """{'name', 'vram_mb'} dari nvidia-smi, {} bila tidak ada."""
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=6, creationflags=flags)
        if out.returncode == 0 and out.stdout.strip():
            name, _, mem = out.stdout.strip().splitlines()[0].partition(",")
            return {"name": name.strip(), "vram_mb": int(float(mem.strip() or 0))}
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return {}


def choose_device(model: str, pref: str = "auto", cuda_count: Optional[int] = None, supported: Optional[List[str]] = None,
                  gpu: Optional[Dict] = None) -> Dict:
    """Pilih perangkat. Return {device, compute_type, label}. Dapat diuji tanpa GPU dengan mengisi parameter."""
    gpu = gpu if gpu is not None else {}
    if pref != "cpu" and cuda_count is None:
        try:
            add_nvidia_dll_dirs()
            import ctranslate2
            cuda_count = ctranslate2.get_cuda_device_count()
            supported = list(ctranslate2.get_supported_compute_types("cuda")) if cuda_count else []
            gpu = gpu_info() if cuda_count else {}
        except Exception:
            cuda_count = 0
    if pref != "cpu" and cuda_count:
        supported = supported or []
        vram = int(gpu.get("vram_mb", 0) or 0)
        if "float16" in supported and not (family(model) == "large" and 0 < vram < 5000):
            ctype = "float16"
        elif "int8_float16" in supported:
            ctype = "int8_float16"
        else:
            ctype = "float16" if "float16" in supported else "int8"
        name = gpu.get("name") or "GPU NVIDIA"
        return {"device": "cuda", "compute_type": ctype, "label": f"GPU {name} ({ctype})"}
    threads = max(4, min(os.cpu_count() or 4, 16))
    return {"device": "cpu", "compute_type": "int8", "label": f"CPU {threads} thread (int8)", "threads": threads}


# ------------------------------------------------------------------------------------------------ cache model
def hf_cache_dir() -> Path:
    env = os.environ.get("HF_HUB_CACHE")
    if env:
        return Path(env)
    home = os.environ.get("HF_HOME")
    return (Path(home) / "hub") if home else Path.home() / ".cache" / "huggingface" / "hub"


REPO_OVERRIDES = {"large": "Systran/faster-whisper-large-v3", "turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
                  "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo"}


def local_model_dir(model: str) -> Path:
    """Folder model milik aplikasi (models/whisper/<nama>): dipakai pengunduh sendiri atau unduhan manual pengguna."""
    from config import MODELS_DIR
    return Path(MODELS_DIR) / "whisper" / model


def has_local_model(model: str) -> bool:
    return (local_model_dir(model) / "model.bin").exists() and not (local_model_dir(model) / "model.bin.part").exists()


def repo_id(model: str) -> str:
    if model in REPO_OVERRIDES:
        return REPO_OVERRIDES[model]
    try:
        from faster_whisper.utils import _MODELS
        return _MODELS.get(model, f"Systran/faster-whisper-{model}")
    except Exception:
        return f"Systran/faster-whisper-{model}"


def model_dir(model: str) -> Path:
    return hf_cache_dir() / ("models--" + repo_id(model).replace("/", "--"))


def dir_bytes(path: Path) -> int:
    total = 0
    try:
        for root, _, files in os.walk(path):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
    except OSError:
        pass
    return total


def is_cached(model: str) -> bool:
    snaps = model_dir(model) / "snapshots"
    try:
        return any((s / "model.bin").exists() for s in snaps.iterdir())
    except OSError:
        return False


# ------------------------------------------------------------------------------------------------ kecepatan & ETA
class SpeedTracker:
    """Hitung kecepatan (x real-time) dan sisa waktu dari posisi audio yang sudah selesai diproses."""

    def __init__(self, audio_seconds: float, clock: Callable[[], float] = time.monotonic):
        self.total = float(audio_seconds)
        self.clock = clock
        self.t0 = clock()
        self.pos = 0.0
        self.last_progress_at = self.t0
        self.segments = 0
        self.words = 0

    def update(self, audio_pos: float, words: int = 0):
        if audio_pos > self.pos:
            self.pos = min(audio_pos, self.total)
            self.last_progress_at = self.clock()
        self.segments += 1
        self.words += words

    @property
    def elapsed(self) -> float:
        return self.clock() - self.t0

    @property
    def percent(self) -> float:
        return 100.0 * self.pos / self.total if self.total > 0 else 0.0

    @property
    def speed(self) -> float:
        """x real-time (2.0 = audio 2 menit selesai dalam 1 menit). 0 bila belum cukup data."""
        e = self.elapsed
        return self.pos / e if e > 5 and self.pos > 0 else 0.0

    def eta(self) -> Optional[float]:
        sp = self.speed
        return (self.total - self.pos) / sp if sp > 0 and self.pos >= 30 else None

    @property
    def stalled_for(self) -> float:
        return self.clock() - self.last_progress_at


def build_detail(stage: int, stage_total: int, stage_name: str, model: str, device_label: str, audio_seconds: float = 0.0,
                 tracker: Optional[SpeedTracker] = None, est_seconds: float = 0.0, note: str = "",
                 download: Optional[Dict] = None) -> str:
    """Teks beberapa baris yang ditampilkan di bawah bilah loading."""
    lines = [f"Tahap {stage}/{stage_total}: {stage_name}",
             f"Model: {model}  •  Perangkat: {device_label}"]
    if download:
        got, need = download["got"], download["need"]
        pct = min(99, int(100 * got / need)) if need else 0
        sp = f"  •  {format_mb(download['speed'])}/dtk" if download.get("speed") else ""
        lines.append(f"Mengunduh model sekali saja ({format_mb(got)} dari ±{format_mb(need)} = {pct}%){sp}")
        lines.append("Model disimpan di komputer, jadi unduhan ini tidak diulang lain kali.")
    if audio_seconds > 0:
        lines.append(f"Durasi audio video: {format_hms(audio_seconds)}")
    if tracker is not None:
        lines.append(f"Selesai didengarkan: {format_hms(tracker.pos)} dari {format_hms(tracker.total)} ({tracker.percent:.1f}%)"
                     f"  •  {tracker.segments} potongan kalimat, {tracker.words} kata")
        sp, eta = tracker.speed, tracker.eta()
        if sp > 0:
            lines.append(f"Kecepatan: {sp:.2f}x real-time  •  Berjalan: {format_hms(tracker.elapsed)}"
                         + (f"  •  Perkiraan sisa: {format_hms(eta)}" if eta is not None else "  •  Menghitung sisa waktu..."))
        else:
            lines.append(f"Berjalan: {format_hms(tracker.elapsed)}  •  Mengukur kecepatan...")
        if tracker.stalled_for > 90:
            lines.append(f"⚠️ Belum ada kalimat baru selama {format_hms(tracker.stalled_for)}. Whisper mungkin sedang "
                         "mengerjakan bagian audio yang sulit (musik/derau/banyak jeda). Masih bekerja; bila terlalu lama, "
                         "batalkan lalu coba model lebih kecil.")
    elif est_seconds > 0:
        lines.append(f"Perkiraan kasar total waktu: {format_hms(est_seconds)} (akan dihitung ulang dari kecepatan sebenarnya)")
    if note:
        lines.append(note)
    lines.append("Whisper mendengarkan audio potongan demi potongan, menuliskan teksnya, dan memberi cap waktu tiap kata "
                 "(dipakai untuk subtitle dinamis).")
    return "\n".join(lines)
