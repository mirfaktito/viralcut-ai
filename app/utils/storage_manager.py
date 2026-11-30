"""Smart Storage: hitung pemakaian, hapus file mentah dengan aman, bersihkan sisa/sementara.

Aturan keselamatan utama: aplikasi HANYA boleh menghapus file yang berada di dalam
folder unduhan miliknya sendiri (Projects/downloads). Video lokal milik pengguna
(mis. dari D:/Videos atau C:/Users/.../Videos) TIDAK PERNAH dihapus.
"""
import re
import shutil
from pathlib import Path

from config import DOWNLOADS_DIR, TEMP_DIR
from app.utils.logger import logger

_LEFTOVER_PATTERNS = (
    re.compile(r"\.part(-Frag\d+)?$", re.IGNORECASE),
    re.compile(r"\.ytdl$", re.IGNORECASE),
    re.compile(r"\.temp$", re.IGNORECASE),
    re.compile(r"\.f\d+\.(mp4|webm|m4a|mkv)$", re.IGNORECASE),   # potongan format yt-dlp yang belum digabung
)


class StorageManager:
    @staticmethod
    def format_size(num_bytes: float) -> str:
        size = float(num_bytes)
        for unit in ("B", "KB", "MB", "GB"):
            if size < 1024 or unit == "GB":
                return f"{size:.0f} {unit}" if unit == "B" else f"{size:.2f} {unit}"
            size /= 1024
        return f"{size:.2f} GB"

    @staticmethod
    def dir_stats(path: Path) -> tuple:
        """Return (total_bytes, jumlah_file) untuk satu folder (rekursif)."""
        total, count = 0, 0
        path = Path(path)
        if not path.exists():
            return 0, 0
        for p in path.rglob("*"):
            try:
                if p.is_file():
                    total += p.stat().st_size
                    count += 1
            except OSError:
                continue
        return total, count

    @staticmethod
    def is_app_downloaded(file_path) -> bool:
        """True jika file ada di dalam folder unduhan aplikasi (bukan file lokal pengguna)."""
        try:
            target = Path(file_path).resolve()
            root = DOWNLOADS_DIR.resolve()
            return root == target or root in target.parents
        except Exception:
            return False

    @staticmethod
    def safe_delete_raw(video_path, delete_transcripts: bool = False) -> dict:
        """Hapus video mentah hasil unduhan. Mengembalikan ringkasan hasil."""
        result = {"deleted": False, "freed": 0, "reason": ""}
        video = Path(video_path)

        if not StorageManager.is_app_downloaded(video):
            result["reason"] = "Video lokal milik Anda tidak dihapus (hanya video hasil unduhan yang dibersihkan)."
            return result
        if not video.exists():
            result["reason"] = "File video mentah sudah tidak ada."
            return result

        try:
            size = video.stat().st_size
            video.unlink()
            result.update(deleted=True, freed=size, reason="Video mentah dihapus.")
            logger.info(f"Auto-cleanup: menghapus video mentah {video.name} ({StorageManager.format_size(size)})")
        except Exception as e:
            result["reason"] = f"Gagal menghapus video mentah: {e}"
            logger.error(result["reason"])
            return result

        if delete_transcripts:
            transcript = video.parent / "transcripts" / f"{video.stem}_transcript.json"
            try:
                if transcript.exists():
                    result["freed"] += transcript.stat().st_size
                    transcript.unlink()
            except Exception as e:
                logger.warning(f"Gagal menghapus transkrip {transcript.name}: {e}")
        return result

    @staticmethod
    def clear_temp() -> int:
        """Kosongkan folder sementara render. Mengembalikan jumlah byte yang dibebaskan."""
        freed, _ = StorageManager.dir_stats(TEMP_DIR)
        if TEMP_DIR.exists():
            for child in TEMP_DIR.iterdir():
                try:
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink()
                except OSError:
                    continue
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        return freed

    @staticmethod
    def clean_leftovers() -> int:
        """Hapus sisa unduhan gagal (.part/.ytdl/potongan format) + folder sementara."""
        freed = 0
        if DOWNLOADS_DIR.exists():
            for p in DOWNLOADS_DIR.iterdir():
                if p.is_file() and any(rx.search(p.name) for rx in _LEFTOVER_PATTERNS):
                    try:
                        freed += p.stat().st_size
                        p.unlink()
                    except OSError:
                        continue
        freed += StorageManager.clear_temp()
        return freed

    @staticmethod
    def delete_all_downloads() -> tuple:
        """Hapus SEMUA video unduhan mentah (+ transkripnya). Return (byte_dibebaskan, jumlah_file)."""
        freed, count = 0, 0
        if DOWNLOADS_DIR.exists():
            for p in DOWNLOADS_DIR.rglob("*"):
                try:
                    if p.is_file():
                        freed += p.stat().st_size
                        count += 1
                        p.unlink()
                except OSError:
                    continue
            for sub in sorted([d for d in DOWNLOADS_DIR.rglob("*") if d.is_dir()], reverse=True):
                try:
                    sub.rmdir()
                except OSError:
                    pass
        DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
        freed += StorageManager.clear_temp()
        return freed, count
