"""Orkestrator mode Review Film (tanpa Qt, jadi bisa diuji dan dipakai dari thread mana pun).

Dua tahap, supaya pengguna bisa memeriksa/mengedit naskah sebelum render yang memakan waktu:
  1. build_plan : transkrip/subtitle -> analisis film -> rencana part & beat -> naskah narasi (LLM atau offline)
  2. render     : TTS per beat -> render part -> judul/deskripsi/hashtag -> thumbnail -> catat ke database
"""
import json
import shutil
import tempfile
from pathlib import Path
from typing import Callable, Dict, List, Optional

import numpy as np

from config import DOWNLOADS_DIR, TEMP_DIR
from app.core.clip_sidecar import ClipSidecar
from app.core.project_status import transcript_path_for
from app.core.review import narration as narration_mod
from app.core.review.film_analyzer import AnalysisCancelled, analysis_cache_path, analyze_video
from app.core.review.film_title import guess_film_title
from app.core.review.review_metadata import generate_part_metadata
from app.core.review.review_planner import PART_PRESETS, plan_review
from app.core.review.review_renderer import RenderCancelled, ReviewRenderer
from app.core.review.review_thumbnail import make_thumbnail
from app.core.review.subtitle_import import import_subtitle, load_segments
from app.core.review.tts import DEFAULT_VOICE, synthesize_or_estimate, tts_available
from app.utils.logger import logger
from app.utils.output_paths import safe_folder_name, video_label
from app.utils.settings_manager import SettingsManager

ProgressCb = Optional[Callable[[float, str], None]]
CancelCb = Optional[Callable[[], bool]]


def default_options(settings: Optional[dict] = None) -> Dict:
    s = settings or SettingsManager.load_settings()
    return {
        "part_preset": s.get("review_part_preset", "sedang"),
        "n_parts": int(s.get("review_n_parts", 0)),
        "spoiler_free": bool(s.get("review_spoiler_free", True)),
        "aspect": s.get("review_aspect", "16:9"),
        "quality": s.get("review_quality", "1080p"),
        "voice": s.get("review_voice", DEFAULT_VOICE),
        "rate": int(s.get("review_voice_rate", 0)),
        "style": s.get("review_style", "santai"),
        "use_tts": bool(s.get("review_use_tts", True)),
        "use_llm": s.get("ai_metadata_mode", "heuristic") == "llm",
        "title_card": bool(s.get("review_title_card", True)),
        "scene_threshold": float(s.get("review_scene_threshold", 0.30)),
    }


def normalize_film(film: Optional[Dict], video_path: str) -> Dict:
    """Pastikan judul film terisi (ditebak dari nama file bila kosong): dipakai di narasi, kartu judul, dan kredit
    deskripsi, karena video review tidak mencantumkan link sumber, hanya judul film."""
    film = dict(film or {})
    if not (film.get("title") or "").strip():
        title, year = guess_film_title(Path(video_path).name)
        film["title"] = title
        if not str(film.get("year") or "").strip():
            film["year"] = year
    film["year"] = str(film.get("year") or "").strip()
    film.setdefault("notes", "")
    return film


def part_seconds_for(options: Dict) -> float:
    return PART_PRESETS.get(options.get("part_preset", "sedang"), PART_PRESETS["sedang"])


def ensure_transcript(video_path: str, subtitle_path: str = "") -> str:
    """Path transkrip JSON untuk film ini: impor subtitle bila diberikan, jika tidak pakai transkrip yang sudah ada.
    Return \"\" bila belum ada transkrip sama sekali."""
    target = transcript_path_for(video_path)
    if subtitle_path:
        return import_subtitle(subtitle_path, target)
    return target if Path(target).exists() else ""


def build_plan(video_path: str, transcript_path: str, film: Dict, options: Dict, settings: Optional[dict] = None,
               progress_cb: ProgressCb = None, cancel_cb: CancelCb = None) -> Dict:
    """Analisis + rencana + naskah. Return plan (dict yang bisa disimpan sebagai JSON)."""
    settings = settings or SettingsManager.load_settings()
    prog = progress_cb or (lambda f, m: None)
    film = normalize_film(film, video_path)
    segments = load_segments(transcript_path)
    warnings: List[str] = []
    if not segments:
        warnings.append("Tidak ada transkrip/subtitle: pemilihan adegan hanya memakai audio & gambar, "
                        "dan narasi AI tidak punya dialog sebagai acuan.")

    if not segments and not (film.get("notes") or "").strip():
        warnings.append("Suara film dibuang, jadi narasi harus bercerita sendiri. Tanpa subtitle/transkrip dan tanpa "
                        "catatan sinopsis, narasi tidak bisa menceritakan film dengan akurat: muat file subtitle "
                        "(.srt/.vtt) atau isi catatan sinopsis & nama tokoh.")
    prog(0.0, "Menganalisis film...")
    analysis = analyze_video(video_path, segments, options.get("scene_threshold", 0.30),
                             lambda f, m: prog(f * 0.6, m), cancel_cb)
    energy = np.array(analysis["energy"], dtype=np.float32)

    prog(0.62, "Menyusun rencana part...")
    parts = plan_review(analysis["scenes"], energy, analysis["duration"], segments,
                        part_seconds=part_seconds_for(options), n_parts=options.get("n_parts", 0),
                        spoiler_free=options.get("spoiler_free", True), hop=analysis["hop"])

    summary = ""
    for i, part in enumerate(parts):
        if cancel_cb and cancel_cb():
            raise AnalysisCancelled("Dibatalkan.")
        prog(0.65 + 0.33 * i / len(parts), f"Menulis naskah narasi part {part['index']}/{len(parts)}...")
        info = narration_mod.write_part(part, film, settings, options.get("style", "santai"),
                                        options.get("spoiler_free", True), options.get("use_llm", False), summary)
        if info["warning"]:
            warnings.append(info["warning"])
        summary = part.get("summary", "") or summary

    prog(1.0, "Rencana siap. Periksa & edit naskah, lalu render.")
    return {"source": str(Path(video_path).resolve()), "transcript": transcript_path, "duration": analysis["duration"],
            "film": film, "options": options, "parts": parts, "warnings": warnings,
            "scene_count": len(analysis["scenes"])}


def is_in_downloads(video_path: str, downloads_dir: Optional[Path] = None) -> bool:
    """True bila file berada di folder unduhan aplikasi (bukan file milik pengguna di tempat lain)."""
    try:
        Path(video_path).resolve().relative_to(Path(downloads_dir or DOWNLOADS_DIR).resolve())
        return True
    except (ValueError, OSError):
        return False


def cleanup_downloaded_source(video_path: str, downloads_dir: Optional[Path] = None) -> Dict:
    """Hapus film hasil unduhan dari link (dan cache analisisnya) setelah review selesai dirender, agar hemat storage.

    PENGAMAN: hanya menghapus file yang berada di dalam folder unduhan aplikasi. File yang dipilih pengguna dari
    komputernya sendiri tidak pernah disentuh. Transkrip (kecil) dipertahankan. Return {deleted, freed_bytes, error}."""
    p = Path(video_path)
    if not is_in_downloads(video_path, downloads_dir):
        return {"deleted": False, "freed_bytes": 0, "error": "File bukan hasil unduhan aplikasi; tidak dihapus."}
    freed, error = 0, ""
    try:
        if p.exists():
            freed += p.stat().st_size
            p.unlink()
        for extra in (analysis_cache_path(video_path), *p.parent.glob(p.stem + ".part"), *p.parent.glob(p.stem + ".ytdl")):
            try:
                if extra.exists():
                    freed += extra.stat().st_size
                    extra.unlink()
            except OSError:
                pass
    except OSError as e:
        error = f"Gagal menghapus film unduhan: {e}"
        logger.warning(error)
    return {"deleted": not p.exists() and not error, "freed_bytes": freed, "error": error}


def output_dir_for(video_path: str, base_dir: Optional[str] = None) -> Path:
    base = Path(base_dir or SettingsManager.get_output_dir())
    return base / f"{video_label(video_path)} - review"


def save_plan(plan: Dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / "review_plan.json"
    p.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def render_plan(plan: Dict, out_dir: str, settings: Optional[dict] = None, progress_cb: ProgressCb = None,
                cancel_cb: CancelCb = None, part_done_cb: Optional[Callable[[int, Dict], None]] = None) -> Dict:
    settings = settings or SettingsManager.load_settings()
    options, source = plan["options"], plan["source"]
    film = plan["film"] = normalize_film(plan.get("film"), plan["source"])
    prog = progress_cb or (lambda f, m: None)
    out_root = Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    parts = [p for p in plan["parts"] if any(b.get("enabled", True) for b in p["beats"])]
    if not parts:
        raise RuntimeError("Tidak ada part/beat aktif untuk dirender.")
    save_plan(plan, out_root)

    warnings: List[str] = list(plan.get("warnings", []))
    aspect = options.get("aspect", "16:9")
    renderer = ReviewRenderer(source, settings, aspect, options.get("quality", "1080p"))
    label = safe_folder_name(video_label(source), fallback="film", max_len=40)
    use_tts = bool(options.get("use_tts", True))
    if use_tts and not tts_available():
        warnings.append("edge-tts belum terpasang: narasi tampil sebagai teks tanpa suara. "
                        "Pasang dengan: python -m pip install edge-tts")
        use_tts = False
    if not use_tts:
        warnings.append("Narasi suara dimatikan: hasil render HENING (suara asli film tidak pernah dipakai).")
    try:
        from app.database.repository import ClipRepository
    except Exception as e:                     # database tidak wajib untuk render
        logger.warning(f"Database tidak tersedia untuk review: {e}")
        ClipRepository = None

    files, failed = [], []
    total = len(parts)
    for pi, part in enumerate(parts):
        if cancel_cb and cancel_cb():
            break
        base_f = pi / total
        span = 1.0 / total
        beats = [b for b in part["beats"] if b.get("enabled", True)]
        tts_dir = Path(tempfile.mkdtemp(prefix="review_tts_", dir=str(TEMP_DIR)))
        try:
            narr_map: Dict[int, Dict] = {}
            for bi, b in enumerate(beats):
                if cancel_cb and cancel_cb():
                    raise RenderCancelled("Render dibatalkan.")
                text = narration_mod.clean_narration(b.get("narration", ""))
                if not text:
                    continue
                prog(base_f + span * 0.15 * bi / max(1, len(beats)),
                     f"Part {part['index']}: membuat suara narasi {bi + 1}/{len(beats)}...")
                if use_tts:
                    audio, dur, warn = synthesize_or_estimate(text, str(tts_dir / f"n{b['id']}.mp3"),
                                                              options.get("voice", DEFAULT_VOICE), options.get("rate", 0))
                    if warn and warn not in warnings:
                        warnings.append(warn)
                else:
                    from app.core.review.tts import estimate_seconds
                    audio, dur = None, estimate_seconds(text, options.get("rate", 0))
                narr_map[b["id"]] = {"text": text, "audio": audio, "duration": dur}

            out_file = out_root / f"review_{label}_part{part['index']}.mp4"

            def cb(done, tot, msg, _b=base_f, _s=span):
                prog(_b + _s * (0.15 + 0.7 * done / max(1, tot)), msg)

            result = renderer.render_part(part, str(out_file), narr_map, film.get("title", ""),
                                          options.get("title_card", True), cb, cancel_cb)

            prog(base_f + span * 0.88, f"Part {part['index']}: judul, deskripsi & thumbnail...")
            script = " ".join(narr_map[b["id"]]["text"] for b in beats if b["id"] in narr_map)
            meta = generate_part_metadata(part, film, settings, script, options.get("use_llm", False))
            meta.update({"video": out_file.name, "kind": "review", "aspect": aspect, "part": part["index"],
                         "total_parts": part["total_parts"], "duration": result["duration"],
                         "timeline": result["timeline"], "film_title": film.get("title", ""),
                         "narration_engine": part.get("narration_engine", ""), "script": script})
            # Review film TIDAK menyimpan/mencantumkan link sumber; deskripsi memuat judul film saja.
            meta.update({"film_year": film.get("year", ""), "credit_mode": "film_title"})
            thumb_file = ClipSidecar.thumb_path(out_file)
            try:
                make_thumbnail(source, part, str(thumb_file), meta.get("thumbnail_text") or meta["title"], settings,
                               aspect, base_path=str(ClipSidecar.base_path(out_file)))
                meta["thumbnail"] = thumb_file.name
            except Exception as e:
                logger.error(f"Thumbnail review part {part['index']} gagal: {e}")
                warnings.append(f"Part {part['index']}: thumbnail gagal ({e})")
            ClipSidecar.save(out_file, meta)
            if ClipRepository is not None:
                try:
                    ClipRepository.add_clip(source, str(out_file), beats[0]["start"], beats[-1]["end"], None, meta["title"])
                except Exception as e:
                    warnings.append(f"Part {part['index']}: gagal dicatat ke database ({e})")
            files.append(str(out_file))
            info = {"file": str(out_file), "title": meta["title"], "thumbnail": str(thumb_file), "duration": result["duration"]}
            if part_done_cb:
                part_done_cb(part["index"], info)
        except RenderCancelled:
            break
        except Exception as e:
            logger.error(f"Render review part {part['index']} gagal: {e}")
            failed.append(part["index"])
            warnings.append(f"Part {part['index']} gagal: {e}")
        finally:
            shutil.rmtree(tts_dir, ignore_errors=True)

    cancelled = bool(cancel_cb and cancel_cb())
    prog(1.0, "Render dibatalkan." if cancelled else "Selesai.")
    return {"success": len(files), "failed": failed, "total": total, "cancelled": cancelled,
            "out_dir": str(out_root), "files": files, "warnings": warnings}
