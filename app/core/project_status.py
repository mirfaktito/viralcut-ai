"""Status project untuk halaman "My Projects" (murni logika, tanpa Qt)."""
from pathlib import Path

from app.database.repository import ClipRepository, VideoRepository
from app.utils.storage_manager import StorageManager

# kode status -> (label, bisa dilanjutkan?)
LABELS = {
    "no_video":        "⚠️ Video tidak ditemukan",
    "cleaned":         "🧹 Selesai - video mentah sudah dibersihkan",
    "cleaned_noclips": "⚠️ Video mentah sudah terhapus (belum ada klip)",
    "need_transcript": "⏳ Belum ditranskripsi",
    "ready":           "🎯 Siap deteksi & render",
    "done":            "✅ Selesai",
}


def transcript_path_for(video_path: str) -> str:
    v = Path(video_path)
    return str(v.parent / "transcripts" / f"{v.stem}_transcript.json")


def describe_project(project: dict) -> dict:
    """Ringkasan satu project: video, transkrip, klip, status, dan apakah bisa dilanjutkan."""
    pid = project["id"]
    videos = VideoRepository.get_videos_by_project(pid)
    video_path = videos[0]["file_path"] if videos else ""
    video_exists = bool(video_path) and Path(video_path).exists()
    transcript = transcript_path_for(video_path) if video_path else ""
    transcript_exists = bool(transcript) and Path(transcript).exists()

    clips = [c for c in ClipRepository.get_clips(pid) if Path(c["file_path"]).exists()]
    n_clips = len(clips)

    if not video_exists:
        if video_path and StorageManager.is_app_downloaded(video_path):
            status = "cleaned" if n_clips else "cleaned_noclips"
        else:
            status = "cleaned" if n_clips else "no_video"
    elif not transcript_exists:
        status = "need_transcript"
    elif n_clips == 0:
        status = "ready"
    else:
        status = "done"

    label = LABELS[status]
    if n_clips and status in ("done", "cleaned"):
        label += f" - {n_clips} klip"
    return {
        "id": pid, "name": project.get("name", ""), "created_at": project.get("created_at", ""),
        "video_path": video_path, "video_name": Path(video_path).name if video_path else "-",
        "video_exists": video_exists, "transcript_exists": transcript_exists,
        "clip_count": n_clips, "status": status, "label": label,
        "can_resume": video_exists,
    }
