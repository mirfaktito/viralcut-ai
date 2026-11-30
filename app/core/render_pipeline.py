"""Pipeline render berantai di thread terpisah (UI tetap responsif):

  untuk tiap klip:  render 9:16 + subtitle dinamis  ->  judul/deskripsi/hashtag AI  ->  thumbnail
  setelah semua klip: auto-cleanup video mentah hasil unduhan (jika diaktifkan di Settings)
"""
import threading
import zlib
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from app.core.clip_limits import SHORT_MAX_SECONDS, cap_clip
from app.core.clip_sidecar import ClipSidecar
from app.database.repository import ClipRepository, VideoRepository
from app.core.ffmpeg_engine import FFmpegEngine
from app.core.hardsub_detector import detect_burned_subtitles
from app.core.source_quality import quality_report
from app.core.video_inspector import VideoInspector
from app.core.metadata_generator import MetadataGenerator, extract_keywords
from app.core.thumbnail_ai_assets import generate_in_background, should_auto_generate
from app.core import broll as broll_mod, hook_overlay, motion_plan
from app.core.subtitle_renderer import HOOK_SECONDS, HOOK_Y_PERCENT, SubtitleStyle
from app.core.thumbnail_generator import ThumbnailGenerator
from app.utils.logger import logger
from app.utils.settings_manager import SettingsManager
from app.utils.storage_manager import StorageManager


class RenderWorkerThread(QThread):
    progress_signal = Signal(int, int, str)      # selesai, total, pesan
    clip_done_signal = Signal(int, dict)         # id klip, info ringkas (judul, thumbnail, ...)
    finished_signal = Signal(bool, dict)         # sukses penuh?, ringkasan

    def __init__(self, video_path: str, transcript_json_path: str, clips: list, out_dir: str,
                 use_face_track: bool = True, burn_subtitle: bool = True,
                 make_metadata: bool = True, make_thumbnail: bool = True,
                 hide_source_subtitle: bool = True):
        super().__init__()
        self.hide_source_subtitle = hide_source_subtitle
        self.video_path = video_path
        self.transcript_json_path = transcript_json_path
        self.clips = clips
        self.out_dir = Path(out_dir)
        self.use_face_track = use_face_track
        self.burn_subtitle = burn_subtitle
        self.make_metadata = make_metadata
        self.make_thumbnail = make_thumbnail
        self._cancel = False

    def request_cancel(self):
        self._cancel = True

    def run(self):
        settings = SettingsManager.load_settings()
        style = SubtitleStyle.from_settings(settings)
        has_transcript = bool(self.transcript_json_path and Path(self.transcript_json_path).exists())
        try:
            source = VideoRepository.resolve_source(self.video_path)   # {} hanya bila benar-benar tidak ada link (video milik sendiri)
        except Exception as e:
            logger.warning(f"Gagal membaca link sumber video: {e}")
            source = {}
        total = len(self.clips)
        success, failed, warnings = 0, [], []
        quality_warned = False
        self.out_dir.mkdir(parents=True, exist_ok=True)

        # Asset thumbnail AI: dibuat di thread latar (klip tidak menunggu). Bila kuota habis / offline / dimatikan,
        # thumbnail otomatis memakai asset yang sudah ada di folder asset + bentuk bawaan.
        self._asset_stop = threading.Event()
        if self.make_thumbnail and settings.get("thumbnail_enabled", True):
            ok_ai, why = should_auto_generate(settings)
            if ok_ai:
                topic = source.get("title") or Path(self.video_path).stem.replace("_", " ")
                try:
                    generate_in_background(settings, extract_keywords(topic, "id") or [topic[:30]],
                                           int(settings.get("thumbnail_ai_per_project", 4)), self._asset_stop)
                    logger.info("Asset thumbnail AI dibuat di latar belakang selama render.")
                except Exception as e:
                    logger.warning(f"Gagal memulai pembuatan asset AI: {e}")
            elif why:
                logger.info(f"Asset AI dilewati: {why}")
        video_seed = zlib.crc32(Path(self.video_path).stem.encode("utf-8")) & 0x7FFFFFFF

        for index, clip in enumerate(self.clips):
            if self._cancel:
                break
            clip, was_capped = cap_clip(clip)            # jaring pengaman: tidak pernah melebihi batas Short
            if was_capped:
                warnings.append(f"Klip {clip['id']} dipotong ke {SHORT_MAX_SECONDS:.1f} detik (batas Short).")
            # Pangkas hening/kata pengisi di awal + siapkan teks hook (kalimat pembuka) untuk detik-detik pertama
            hook = None
            want_hook = bool(settings.get("hook_overlay_enabled", True))
            want_trim = bool(settings.get("trim_leading_filler", True))
            if has_transcript and (want_hook or want_trim):
                prep = hook_overlay.prepare(self.transcript_json_path, clip["start"], clip["end"],
                                            trim=want_trim, want_hook=want_hook)
                if prep["start"] != clip["start"]:
                    logger.info(f"Klip {clip['id']}: awal klip dimajukan {prep['trimmed']:.2f} dtk (hening/kata pengisi dibuang).")
                    clip = {**clip, "start": prep["start"], "duration": round(clip["end"] - prep["start"], 2)}
                if want_hook and prep["hook_text"]:
                    hook = {"text": prep["hook_text"],
                            "seconds": min(float(settings.get("hook_overlay_seconds", HOOK_SECONDS)), max(1.0, clip["end"] - clip["start"] - 1.0)),
                            "y_percent": float(settings.get("hook_overlay_y_percent", HOOK_Y_PERCENT))}
            stem = f"viral_clip_916_{clip['id']}_{int(clip['start'])}s"
            out_file = self.out_dir / f"{stem}.mp4"
            self.progress_signal.emit(index, total, f"Klip {index + 1}/{total}: render 9:16 + subtitle dinamis...")

            try:
                prefix = f"Klip {index + 1}/{total}: "
                if self.use_face_track and settings.get("crop_mode", "speaker") in ("speaker", "split", "auto"):
                    self.progress_signal.emit(index, total, prefix + "menganalisis siapa yang berbicara...")
                plan = FFmpegEngine.compute_crop_plan(
                    self.video_path, clip["start"], clip["end"], self.use_face_track,
                    transcript_json_path=self.transcript_json_path if has_transcript else None, settings=settings,
                    progress=lambda msg, i=index: self.progress_signal.emit(i, total, prefix + msg),
                    cancel=lambda: self._cancel)
                if self._cancel:
                    break
                self.progress_signal.emit(index, total, prefix + "render 9:16 + subtitle dinamis...")
                crop_filter = plan.video_filter          # bisa bergerak mengikuti pembicara
                still_crop = plan.still_filter           # crop statis untuk thumbnail
                trim = 0
                if self.hide_source_subtitle:
                    # Dipakai juga untuk thumbnail agar subtitle bawaan tidak muncul di sana
                    trim = settings.get("source_subtitle_trim_percent", 16)
                    if settings.get("source_subtitle_autodetect", True):
                        # Tanpa hardsub, memotong bagian bawah hanya memperbesar gambar ~19% lagi (lebih buram)
                        if detect_burned_subtitles(self.video_path, clip["start"], clip["end"]) is False:
                            logger.info(f"Klip {clip['id']}: tidak ada subtitle bawaan terdeteksi; bagian bawah TIDAK dipotong.")
                            trim = 0
                    if trim > 0:
                        crop_filter = plan.apply_trim(crop_filter, trim, still=False)
                        still_crop = plan.apply_trim(still_crop, trim, still=True)
                if not quality_warned:
                    quality_warned = True
                    try:
                        vi = VideoInspector.inspect(self.video_path)
                        rep = quality_report(vi.get("width", 0), vi.get("height", 0), trim)
                        if rep["level"] in ("soft", "bad"):
                            logger.warning(rep["message"])
                            warnings.append("⚠️ " + rep["message"])
                    except Exception as e:
                        logger.warning(f"Tidak bisa memeriksa resolusi sumber: {e}")
                motion_filter = None
                broll_items = []
                mwords = []
                if has_transcript and (settings.get("motion_enabled", True) or settings.get("broll_enabled", False)):
                    mwords = hook_overlay.load_words(self.transcript_json_path, clip["start"], clip["end"])
                if mwords and settings.get("broll_enabled", False) and broll_mod.provider_ready(settings):
                    ask = None
                    if settings.get("ai_metadata_mode") == "llm":      # AI lokal (Ollama dll.) untuk kata kunci; gagal -> kamus
                        ask = lambda msgs: MetadataGenerator._chat(settings, msgs, max_tokens=200, timeout=60, temperature=0.2)
                    broll_items = broll_mod.prepare(mwords, clip["start"], clip["end"], settings, ask=ask,
                                                    progress=lambda msg, i=index: self.progress_signal.emit(i, total, prefix + msg),
                                                    cancel=lambda: self._cancel)
                    if self._cancel:
                        break
                    if broll_items:
                        logger.info(f"Klip {clip['id']}: {len(broll_items)} B-roll ({', '.join(b['query'] for b in broll_items)})")
                if has_transcript and settings.get("motion_enabled", True) and "split=" not in crop_filter:
                    try:                                       # layout split-screen tidak di-zoom (dua orang bertumpuk)
                        mplan = motion_plan.plan(mwords, clip["start"], clip["end"], settings.get("motion_style", "normal"),
                                                 angles_on=bool(settings.get("motion_angles", True)),
                                                 punch_on=bool(settings.get("motion_punch", True)))
                        spans = [(b["start"], b["start"] + b["duration"]) for b in broll_items]
                        if spans:                              # tidak ada zoom di bawah B-roll
                            mplan["angles"] = broll_mod.drop_overlapping(mplan["angles"], spans)
                            mplan["punches"] = broll_mod.drop_overlapping(mplan["punches"], spans)
                        motion_filter = motion_plan.build_filter(mplan) or None
                        if motion_filter:
                            logger.info(f"Klip {clip['id']}: gerak otomatis - {motion_plan.summarize(mplan)}")
                    except Exception as e:                    # pemanis: jangan gagalkan render
                        logger.warning(f"Gerak otomatis dilewati: {e}")
                        motion_filter = None
                FFmpegEngine.cut_video(
                    input_path=self.video_path, output_path=str(out_file),
                    start_time=clip["start"], end_time=clip["end"],
                    vertical_crop=self.use_face_track,
                    transcript_json_path=self.transcript_json_path,
                    burn_subtitle=self.burn_subtitle, subtitle_style=style,
                    crop_filter=crop_filter, hook=hook, motion_filter=motion_filter, broll=broll_items,
                )
                if plan.mode in ("speaker", "static", "split", "auto"):
                    logger.info(f"Klip {clip['id']}: crop {plan.mode} - {plan.detail}")
            except Exception as e:
                if self._cancel:                         # dibatalkan saat analisis pembicara: bukan kegagalan
                    break
                logger.error(f"Gagal render klip {clip['id']}: {e}")
                failed.append(clip["id"])
                continue

            success += 1
            info = {"file": str(out_file), "title": "", "thumbnail": ""}

            if self.make_metadata or self.make_thumbnail:
                self.progress_signal.emit(index, total, f"Klip {index + 1}/{total}: membuat judul, deskripsi & hashtag AI...")
                try:
                    if has_transcript:
                        meta = MetadataGenerator.generate_for_clip(
                            self.transcript_json_path, clip["start"], clip["end"], settings)
                    else:
                        meta = MetadataGenerator.generate(clip.get("summary", ""), "id", settings)
                    meta["video"] = out_file.name
                    if hook:
                        meta["hook_text"] = hook["text"]
                    if broll_items:
                        meta["broll"] = [{"query": b["query"], "author": b["author"], "page": b["page"]} for b in broll_items]
                    if source.get("url"):
                        meta["source_url"] = source["url"]
                        meta["source_title"] = source.get("title", "")
                        meta["source_channel"] = source.get("channel", "")
                    if clip.get("score") is not None:
                        meta["viral_score"] = clip["score"]
                        meta["viral_reasons"] = clip.get("reasons", [])
                    info["title"] = meta.get("title", "")
                except Exception as e:
                    logger.error(f"Metadata klip {clip['id']} gagal: {e}")
                    warnings.append(f"Klip {clip['id']}: metadata AI gagal ({e})")
                    meta = None

                if meta is not None and self.make_thumbnail and settings.get("thumbnail_enabled", True):
                    self.progress_signal.emit(index, total, f"Klip {index + 1}/{total}: membuat thumbnail...")
                    try:
                        thumb_file = ClipSidecar.thumb_path(out_file)
                        # Frame diambil dari video SUMBER (tanpa subtitle) dengan crop yang sama dengan klip
                        seed = video_seed + int(clip["id"])          # klip berurutan -> gaya berbeda
                        result = ThumbnailGenerator.generate(
                            str(out_file), str(thumb_file), meta.get("thumbnail_text") or meta.get("title", ""),
                            keywords=meta.get("keywords", []), settings=settings,
                            source={"path": self.video_path, "offset": clip["start"], "crop": still_crop},
                            base_path=str(ClipSidecar.base_path(out_file)),
                            layout=settings.get("thumbnail_layout", "auto"), seed=seed)
                        meta["thumbnail"] = thumb_file.name
                        meta["thumbnail_frame_time"] = result["frame_time"]
                        meta["thumbnail_layout"] = result["layout"]
                        meta["thumbnail_layout_pref"] = settings.get("thumbnail_layout", "auto")
                        meta["thumbnail_palette"] = result["palette"]
                        meta["thumbnail_seed"] = seed
                        info["thumbnail"] = str(thumb_file)
                    except Exception as e:
                        logger.error(f"Thumbnail klip {clip['id']} gagal: {e}")
                        warnings.append(f"Klip {clip['id']}: thumbnail gagal ({e})")

                if meta is not None:
                    try:
                        ClipSidecar.save(out_file, meta)
                    except Exception as e:
                        warnings.append(f"Klip {clip['id']}: gagal menyimpan metadata ({e})")

            try:
                ClipRepository.add_clip(self.video_path, str(out_file), clip["start"], clip["end"],
                                        clip.get("score"), info.get("title", ""))
            except Exception as e:
                logger.warning(f"Gagal mencatat klip {clip['id']} ke database: {e}")
            self.clip_done_signal.emit(clip["id"], info)
            self.progress_signal.emit(index + 1, total, f"Klip {index + 1}/{total} selesai.")

        self._asset_stop.set()           # hentikan sisa pembuatan asset AI (yang sudah jadi tetap tersimpan)
        cancelled = self._cancel
        cleanup = {"deleted": False, "freed": 0, "reason": ""}
        if cancelled:
            cleanup["reason"] = "Render dibatalkan; video mentah dipertahankan."
        elif failed:
            cleanup["reason"] = "Ada klip yang gagal, video mentah dipertahankan agar bisa dirender ulang."
        elif success == 0:
            cleanup["reason"] = "Tidak ada klip yang dirender."
        elif settings.get("auto_cleanup_raw", True):
            self.progress_signal.emit(total, total, "Membersihkan video mentah (hemat penyimpanan)...")
            cleanup = StorageManager.safe_delete_raw(self.video_path, bool(settings.get("cleanup_transcripts", False)))
        else:
            cleanup["reason"] = "Auto-cleanup dimatikan di Settings."

        summary = {
            "success": success, "failed": failed, "total": total, "cancelled": cancelled,
            "out_dir": str(self.out_dir), "cleanup": cleanup, "warnings": warnings,
        }
        self.finished_signal.emit(not failed and not cancelled and success > 0, summary)
