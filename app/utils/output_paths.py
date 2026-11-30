"""Penentuan folder output klip: rekomendasi per video + pencarian semua klip hasil render (murni logika, tanpa Qt)."""
import re
from pathlib import Path
from typing import List

from app.utils.settings_manager import SettingsManager

CLIP_GLOB = "viral_clip_916_*.mp4"
_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_YT_ID_SUFFIX = re.compile(r"[_-][A-Za-z0-9_-]{11}$")


def safe_folder_name(name: str, fallback: str = "klip", max_len: int = 60) -> str:
    """Nama folder aman untuk Windows/Linux/macOS."""
    text = _ILLEGAL.sub(" ", name or "")
    text = re.sub(r"[_\s]+", " ", text).strip(" .")
    text = text[:max_len].rstrip(" .")
    if text.upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        text += " klip"
    return text or fallback


def video_label(video_path: str) -> str:
    """Nama enak dibaca dari nama file video (ID YouTube di ujung nama file dibuang)."""
    stem = Path(video_path).stem
    stem = _YT_ID_SUFFIX.sub("", stem) if len(stem) > 12 else stem
    return safe_folder_name(stem.replace("_", " "))


def recommended_dir(video_path: str, base_dir: str = None) -> Path:
    """Folder rekomendasi = <folder output di Settings>/<nama video>, supaya tiap video punya folder sendiri."""
    base = Path(base_dir or SettingsManager.get_output_dir())
    return base / video_label(video_path)


def clips_in(folder) -> List[Path]:
    p = Path(folder)
    return sorted(p.glob(CLIP_GLOB)) if p.is_dir() else []


def all_clip_files() -> List[Path]:
    """Semua klip hasil render: yang tercatat di database (folder mana pun) + isi folder output (termasuk subfolder)."""
    from app.database.repository import ClipRepository   # impor lokal: hindari impor melingkar saat startup
    seen, result = set(), []

    def add(p: Path):
        key = str(p)
        if key not in seen and p.exists():
            seen.add(key)
            result.append(p)

    try:
        for c in ClipRepository.get_clips(None):
            add(Path(c["file_path"]))
    except Exception:
        pass
    base = Path(SettingsManager.get_output_dir())
    for f in base.rglob("*.mp4"):
        add(f)
    return result
