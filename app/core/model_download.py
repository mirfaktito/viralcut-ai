"""Pengunduh model Whisper sendiri (urllib murni): progres nyata, bisa dilanjutkan, batas waktu macet, dan alamat cadangan.

Mengapa tidak memakai unduhan bawaan faster-whisper/huggingface_hub: pada sebagian komputer Windows unduhannya menggantung
tanpa kabar (0 MB berjam-jam) dan tidak ada cara melihat penyebabnya. Di sini setiap berkas diunduh bertahap ke `.part`,
dilanjutkan dari byte terakhir bila terputus, dan bila tidak ada data masuk selama `stall_seconds` unduhan diulang lalu
berpindah ke alamat cadangan.
"""
import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

DEFAULT_ENDPOINTS = ["https://huggingface.co", "https://hf-mirror.com"]     # hf-mirror = cermin pihak ketiga (cadangan)
FALLBACK_FILES = ["config.json", "model.bin", "tokenizer.json", "vocabulary.txt"]
UA = "ViralCutAI/1.15 (+desktop)"
CHUNK = 256 * 1024


class DownloadError(Exception):
    pass


class Stalled(DownloadError):
    pass


class Cancelled(Exception):
    pass


def _open(url: str, headers: Optional[dict] = None, timeout: float = 20.0):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    return urllib.request.urlopen(req, timeout=timeout)


def list_files(repo: str, endpoint: str, timeout: float = 15.0) -> List[Tuple[str, int]]:
    """[(nama, ukuran_byte)] berkas model di repo (tanpa subfolder / README). Ukuran 0 bila tidak diketahui."""
    try:
        with _open(f"{endpoint}/api/models/{repo}/tree/main", timeout=timeout) as r:
            items = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        return [(n, 0) for n in FALLBACK_FILES]
    out = []
    for it in items:
        name = it.get("path", "")
        if it.get("type") != "file" or "/" in name or name.startswith(".") or name.lower().endswith(".md"):
            continue
        size = int((it.get("lfs") or {}).get("size") or it.get("size") or 0)
        out.append((name, size))
    return out or [(n, 0) for n in FALLBACK_FILES]


def _download_file(url: str, dest: Path, expected: int, tick: Callable[[int], None], cancel: Callable[[], bool],
                   stall_seconds: float) -> None:
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    headers = {"Range": f"bytes={have}-"} if have else {}
    try:
        r = _open(url, headers, timeout=min(stall_seconds, 30.0))
    except urllib.error.HTTPError as e:
        if e.code == 416 and part.exists():            # sudah lengkap
            part.replace(dest)
            return
        raise DownloadError(f"HTTP {e.code} untuk {dest.name}")
    except (urllib.error.URLError, OSError) as e:
        raise Stalled(f"tidak bisa terhubung: {e}")
    with r:
        if have and getattr(r, "status", 200) != 206:      # server menolak lanjutan: mulai ulang berkas ini
            have = 0
            part.unlink(missing_ok=True)
        with open(part, "ab" if have else "wb") as f:
            last_data = time.monotonic()
            while True:
                if cancel():
                    raise Cancelled()
                try:
                    chunk = r.read(CHUNK)
                except (OSError, urllib.error.URLError) as e:       # termasuk socket.timeout
                    raise Stalled(f"koneksi macet: {e}")
                if not chunk:
                    break
                f.write(chunk)
                tick(len(chunk))
                last_data = time.monotonic()
    size = part.stat().st_size
    if expected and size != expected:
        raise Stalled(f"ukuran {dest.name} tidak cocok ({size} dari {expected}); akan dilanjutkan")
    part.replace(dest)


def download_repo(repo: str, dest_dir: Path, progress: Callable[[Dict], None] = None, cancel: Callable[[], bool] = None,
                  endpoints: Optional[List[str]] = None, stall_seconds: float = 25.0, retries: int = 3) -> Path:
    """Unduh semua berkas model ke dest_dir. progress({got, need, speed, endpoint, file, note}). Return dest_dir.

    Melempar DownloadError bila semua alamat gagal."""
    cancel = cancel or (lambda: False)
    progress = progress or (lambda d: None)
    dest_dir.mkdir(parents=True, exist_ok=True)
    endpoints = endpoints or DEFAULT_ENDPOINTS
    errors: List[str] = []
    state = {"speed": 0.0}
    for ep in endpoints:
        progress({"got": 0, "need": 0, "speed": 0.0, "endpoint": ep, "file": "", "note": f"Menghubungi {ep}..."})
        files = list_files(repo, ep)
        need = sum(s for _, s in files)
        done_bytes = [0]
        cur = {"file": ""}
        for attempt in range(1, retries + 1):
            try:
                done_bytes = [sum((dest_dir / n).stat().st_size for n, _ in files if (dest_dir / n).exists())
                              + sum((dest_dir / (n + ".part")).stat().st_size for n, _ in files if (dest_dir / (n + ".part")).exists())]
                t_last, b_last = [time.monotonic()], [done_bytes[0]]

                def tick(n: int):
                    done_bytes[0] += n
                    now = time.monotonic()
                    if now - t_last[0] >= 1.0:
                        state["speed"] = (done_bytes[0] - b_last[0]) / (now - t_last[0])
                        t_last[0], b_last[0] = now, done_bytes[0]
                    progress({"got": done_bytes[0], "need": need, "speed": state["speed"], "endpoint": ep,
                              "file": cur["file"], "note": ""})
                for name, size in files:
                    cur["file"] = name
                    target = dest_dir / name
                    if target.exists() and (not size or target.stat().st_size == size):
                        continue
                    _download_file(f"{ep}/{repo}/resolve/main/{name}", target, size, tick, cancel, stall_seconds)
                if not (dest_dir / "model.bin").exists():
                    raise DownloadError("model.bin tidak ada di repo ini")
                return dest_dir
            except Cancelled:
                raise
            except DownloadError as e:
                msg = f"{ep}: {e} (percobaan {attempt}/{retries})"
                errors.append(msg)
                progress({"got": done_bytes[0], "need": need, "speed": 0.0, "endpoint": ep,
                          "file": cur["file"], "note": f"⚠️ {msg}. Mencoba lagi dari byte terakhir..."})
                time.sleep(min(2.0 * attempt, 5.0))
        errors.append(f"{ep}: menyerah setelah {retries} percobaan")
    raise DownloadError("Semua alamat gagal:\n" + "\n".join(errors[-6:]))
