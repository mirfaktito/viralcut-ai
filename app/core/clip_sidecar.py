"""File pendamping untuk setiap klip: metadata (.meta.json), caption siap salin (.txt), thumbnail (_thumb.jpg)."""
import json
from pathlib import Path
from typing import Optional

from app.core.source_credit import credit_line


class ClipSidecar:
    @staticmethod
    def meta_path(video_path) -> Path:
        v = Path(video_path)
        return v.parent / f"{v.stem}.meta.json"

    @staticmethod
    def txt_path(video_path) -> Path:
        v = Path(video_path)
        return v.parent / f"{v.stem}.txt"

    @staticmethod
    def thumb_path(video_path) -> Path:
        v = Path(video_path)
        return v.parent / f"{v.stem}_thumb.jpg"

    @staticmethod
    def base_path(video_path) -> Path:
        """Frame dasar thumbnail TANPA teks/subtitle; disimpan agar thumbnail bisa dibuat ulang tanpa video mentah."""
        v = Path(video_path)
        return v.parent / "_assets" / f"{v.stem}_base.jpg"

    @staticmethod
    def render_txt(meta: dict) -> str:
        hashtags = " ".join(meta.get("hashtags", []))
        credit = credit_line(meta.get("source_url", ""), meta.get("source_title", ""), meta.get("source_channel", ""))
        source_block = f"SUMBER VIDEO (tempel di deskripsi):\n{credit}\n\n" if credit else ""
        return (
            f"JUDUL:\n{meta.get('title', '')}\n\n"
            f"DESKRIPSI:\n{meta.get('description', '')}\n\n"
            f"{source_block}"
            f"HASHTAG:\n{hashtags}\n\n"
            f"TEKS THUMBNAIL:\n{meta.get('thumbnail_text', '')}\n"
        )

    @staticmethod
    def save(video_path, meta: dict) -> None:
        meta["caption"] = f"{meta.get('description', '')}\n\n{' '.join(meta.get('hashtags', []))}".strip()
        ClipSidecar.meta_path(video_path).write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        ClipSidecar.txt_path(video_path).write_text(ClipSidecar.render_txt(meta), encoding="utf-8")

    @staticmethod
    def load(video_path) -> Optional[dict]:
        p = ClipSidecar.meta_path(video_path)
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None
