import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from config import FONTS_DIR, TEMP_DIR
from app.core.face_tracker import FaceTracker, DEFAULT_CENTER_CROP
from app.core.subtitle_renderer import SubtitleRenderer, SubtitleStyle
from app.core.video_inspector import VideoInspector
from app.utils.logger import logger
from app.utils.path_manager import get_ffmpeg
from app.utils.settings_manager import SettingsManager

OUT_W, OUT_H = 1080, 1920


def run_process(cmd, cwd=None, timeout=None) -> subprocess.CompletedProcess:
    """subprocess.run yang aman untuk Windows: output UTF-8 + tanpa jendela konsol."""
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        encoding="utf-8", errors="replace", cwd=cwd, timeout=timeout, **kwargs
    )


def escape_filter_path(path: Path) -> str:
    """Escape path untuk opsi filter FFmpeg (aman untuk drive Windows seperti D:/...)."""
    return path.resolve().as_posix().replace(":", "\\:")


def fontsdir_option() -> str:
    """Opsi `:fontsdir=...` untuk filter ass jika pengguna menaruh font kustom di assets/fonts."""
    try:
        has_fonts = any(p.suffix.lower() in (".ttf", ".otf") for p in FONTS_DIR.glob("*"))
    except OSError:
        has_fonts = False
    if has_fonts and "'" not in str(FONTS_DIR):
        return f":fontsdir='{escape_filter_path(FONTS_DIR)}'"
    return ""


class EncoderDetector:
    _nvenc_cache = None

    @staticmethod
    def has_nvenc() -> bool:
        """Uji nyata (bukan sekadar daftar encoder) apakah h264_nvenc bisa dipakai di PC ini."""
        if EncoderDetector._nvenc_cache is not None:
            return EncoderDetector._nvenc_cache
        ok = False
        try:
            cmd = [get_ffmpeg(), "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                   "-i", "color=c=black:s=320x240:d=0.2", "-frames:v", "2",
                   "-c:v", "h264_nvenc", "-f", "null", "-"]
            ok = run_process(cmd, timeout=20).returncode == 0
        except Exception:
            ok = False
        EncoderDetector._nvenc_cache = ok
        logger.info(f"Encoder GPU NVENC {'tersedia' if ok else 'tidak tersedia'}; "
                    f"render memakai {'NVENC' if ok else 'CPU (libx264)'} pada mode otomatis.")
        return ok

    @staticmethod
    def video_args(mode: str) -> tuple:
        """Return (nama_encoder, argumen_ffmpeg)."""
        if mode != "cpu" and EncoderDetector.has_nvenc():
            return "h264_nvenc", ["-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq",
                                  "-rc", "vbr", "-cq", "21", "-b:v", "0", "-pix_fmt", "yuv420p"]
        return "libx264", ["-c:v", "libx264", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p"]


@dataclass
class CropPlan:
    """Hasil perencanaan crop 9:16 untuk satu klip."""
    video_filter: str            # filter crop untuk render video (bisa bergerak mengikuti pembicara)
    still_filter: str            # crop statis untuk thumbnail (posisi pembicara di awal klip)
    mode: str                    # auto | split | speaker | static | face | center
    detail: str = ""             # ringkasan untuk log / pesan UI
    builder: Optional[Callable[[float, bool], str]] = None   # (trim %, still) -> filter; dipakai layout otomatis

    def apply_trim(self, flt: str, percent: float, still: bool = False) -> str:
        """Terapkan pemotongan subtitle tertanam. Layout otomatis memotong hanya layer yang cocok (speaker/split);
        konten layar/game dan facecam tidak dipotong."""
        if self.builder is not None:
            return self.builder(percent, still)
        return FFmpegEngine.add_bottom_trim(flt, percent)


class FFmpegEngine:
    @staticmethod
    def get_ffmpeg():
        return get_ffmpeg()

    @staticmethod
    def compute_crop_plan(input_path: str, start_time: float, end_time: float, vertical_crop: bool = True,
                          transcript_json_path: Optional[str] = None, settings: Optional[dict] = None,
                          progress: Optional[Callable[[str], None]] = None,
                          cancel: Optional[Callable[[], bool]] = None) -> CropPlan:
        """Rencana crop 9:16. Mode (Settings -> Crop & Pembicara):
          auto    : layout OTOMATIS per shot sesuai jenis video: pembicara / stream+facecam / tampil utuh (blur)
          speaker : bingkai mengikuti ORANG YANG SEDANG BERBICARA (default)
          split   : dua orang ditumpuk atas-bawah (split-screen); shot tanpa dua orang memakai crop pembicara biasa
          face    : satu wajah terbesar, posisi tetap (perilaku v1.10)
          center  : selalu tengah
        Bila pelacak pembicara gagal/tidak tersedia, otomatis turun ke `face`, lalu `center`."""
        settings = settings if settings is not None else SettingsManager.load_settings()
        mode = str(settings.get("crop_mode", "speaker")).lower()
        if not vertical_crop or mode == "center":
            return CropPlan(DEFAULT_CENTER_CROP, DEFAULT_CENTER_CROP, "center", "crop tengah")

        if mode in ("speaker", "split", "auto"):
            try:
                from app.core.speaker_tracker import analyze_clip
                plan = analyze_clip(input_path, start_time, end_time, transcript_json_path, settings,
                                    progress=progress, cancel=cancel)
                if plan.layout is not None:           # mode auto
                    logger.info(f"Layout otomatis [{start_time:.1f}-{end_time:.1f}s]: {plan.summary()}")
                    lay = plan.layout
                    return CropPlan(lay.build(0.0), lay.build(0.0, still=True), "auto", plan.summary(),
                                    lambda trim, still, _l=lay: _l.build(trim, still))
                label = {"speaker": "ikuti pembicara", "static": "satu posisi (tanpa pergantian)", "center": "tengah"}[plan.mode]
                logger.info(f"Speaker tracking [{start_time:.1f}-{end_time:.1f}s]: {label}; {plan.summary()}")
                if plan.mode == "center" and plan.note != "video sudah vertikal":
                    raise RuntimeError(plan.note or "tidak ada wajah")     # coba face tracking lama sebelum menyerah
                if mode == "split" and plan.split is None:
                    logger.info(f"Split-screen tidak dipakai pada klip ini: {plan.note or 'tidak ada dua orang'}")
                return CropPlan(plan.video_filter(), plan.still_filter(), "split" if plan.split is not None else plan.mode,
                                plan.summary())
            except Exception as e:
                if e.__class__.__name__ == "AnalysisCancelled":
                    raise
                if mode == "auto":                    # tanpa pelacak wajah: tampil utuh (aman, tidak ada yang terpotong)
                    from app.core.layout_plan import LayoutPlan
                    logger.warning(f"Layout otomatis: pelacak wajah tidak tersedia ({e}); memakai tampilan utuh (blur).")
                    lay = LayoutPlan.fit_only(0, 0, max(0.5, end_time - start_time))
                    return CropPlan(lay.build(0.0), lay.build(0.0, still=True), "auto", "tampil utuh (blur), tanpa pelacak wajah",
                                    lambda trim, still, _l=lay: _l.build(trim, still))
                logger.warning(f"Speaker tracking gagal/tidak tersedia ({e}); memakai face tracking biasa.")

        try:
            flt = FaceTracker.calculate_smart_crop_filter(input_path, start_time=start_time, end_time=end_time)
        except Exception as e:
            logger.error(f"Gagal menghitung face tracking crop: {e}. Menggunakan center crop.")
            flt = DEFAULT_CENTER_CROP
        return CropPlan(flt, flt, "face" if flt != DEFAULT_CENTER_CROP else "center", "satu wajah / tengah")

    @staticmethod
    def compute_crop_filter(input_path: str, start_time: float, end_time: float, vertical_crop: bool = True,
                            transcript_json_path: Optional[str] = None) -> str:
        """Filter crop video saja (kompatibel dengan versi lama)."""
        return FFmpegEngine.compute_crop_plan(input_path, start_time, end_time, vertical_crop,
                                              transcript_json_path).video_filter

    @staticmethod
    def add_bottom_trim(crop_filter: str, percent: float) -> str:
        """Buang `percent`% bagian bawah frame (zoom ringan, rasio 9:16 tetap) untuk menyembunyikan
        subtitle yang sudah tertanam (hardsub) di video sumber. Dipasang setelah crop 9:16."""
        percent = max(0.0, min(40.0, float(percent)))
        if percent <= 0:
            return crop_filter
        k = 1.0 - percent / 100.0
        if crop_filter.startswith("split="):
            # Layout split-screen: potong bagian bawah SUMBER sebelum dipecah (jendela crop sudah dibatasi <= 58% tinggi).
            return f"crop=iw:trunc(ih*{k:.4f}/2)*2:0:0,{crop_filter}"
        trim = (f"crop=trunc(iw*{k:.4f}/2)*2:trunc(ih*{k:.4f}/2)*2:"
                f"trunc((iw-iw*{k:.4f})/4)*2:0")
        return f"{crop_filter},{trim}"

    @staticmethod
    def cut_video(input_path: str, output_path: str, start_time: float, end_time: float,
                  vertical_crop: bool = True, transcript_json_path: str = None,
                  burn_subtitle: bool = True, subtitle_style: SubtitleStyle = None,
                  encoder_mode: str = None, crop_filter: str = None,
                  hide_source_subtitle: bool = False, hook: dict = None,
                  motion_filter: str = None, broll: list = None) -> str:
        """Potong klip -> crop 9:16 (face tracking) -> 1080x1920 -> subtitle dinamis per kata (+ teks hook) -> encode.

        broll (opsional) = [{path, start, duration}]: cuplikan video stok penuh layar (waktu relatif klip).
        hook (opsional) = {"text": str, "seconds": float, "y_percent": float}: teks besar di detik-detik pertama."""
        ffmpeg = FFmpegEngine.get_ffmpeg()
        duration = max(0.5, end_time - start_time)
        settings = SettingsManager.load_settings()
        encoder_mode = encoder_mode or settings.get("encoder", "auto")
        subtitle_style = subtitle_style or SubtitleStyle.from_settings(settings)

        if crop_filter is None:
            crop_filter = FFmpegEngine.compute_crop_filter(input_path, start_time, end_time, vertical_crop,
                                                           transcript_json_path)

        if hide_source_subtitle:
            crop_filter = FFmpegEngine.add_bottom_trim(crop_filter, settings.get("source_subtitle_trim_percent", 16))
        filters = [crop_filter, f"scale={OUT_W}:{OUT_H}:flags=lanczos", "setsar=1"]
        if motion_filter:                       # zoom punch-in / pergantian sudut (setelah 1080x1920, sebelum subtitle)
            filters.append(motion_filter)

        tmp_dir = Path(tempfile.mkdtemp(prefix="render_", dir=str(TEMP_DIR)))
        try:
            subtitles_burned = False
            has_transcript = bool(transcript_json_path and Path(transcript_json_path).exists())
            if (burn_subtitle and has_transcript) or (hook and hook.get("text")):
                ass_path = SubtitleRenderer.generate_ass_for_clip(
                    transcript_json_path if (burn_subtitle and has_transcript) else None, start_time, end_time,
                    str(tmp_dir / "subs.ass"), subtitle_style, hook=hook)
                if ass_path:
                    # File .ass dirujuk lewat nama relatif (cwd = tmp_dir) -> bebas masalah path Windows
                    filters.append("ass=subs.ass" + fontsdir_option())
                    subtitles_burned = True
                else:
                    logger.warning("Tidak ada kata/transkrip pada rentang klip ini; subtitle dilewati.")

            ass_filters = [f for f in filters if f.startswith("ass=")]
            pre_filters = [f for f in filters if not f.startswith("ass=")]
            vf = ",".join(filters)
            enc_name, enc_args = EncoderDetector.video_args(encoder_mode)

            def build_cmd(video_args, with_broll=True):
                items = [b for b in (broll or []) if Path(b["path"]).exists()] if with_broll else []
                if items:
                    from app.core import broll as broll_mod
                    graph, extra, label = broll_mod.build_graph(",".join(pre_filters), items, ",".join(ass_filters),
                                                                OUT_W, OUT_H)
                    inputs = ["-ss", f"{start_time:.3f}", "-i", str(Path(input_path).resolve()), *extra]
                    maps = ["-filter_complex", graph, "-map", label, "-map", "0:a:0?"]
                else:
                    inputs = ["-ss", f"{start_time:.3f}", "-i", str(Path(input_path).resolve())]
                    maps = ["-map", "0:v:0", "-map", "0:a:0?", "-vf", vf]
                return [
                    ffmpeg, "-y", "-hide_banner",
                    *inputs,
                    "-t", f"{duration:.3f}",
                    *maps,
                    *video_args,
                    "-c:a", "aac", "-b:a", "160k",
                    "-movflags", "+faststart",
                    str(Path(output_path).resolve()),
                ]

            logger.info(f"FFmpeg render ({enc_name}) {Path(output_path).name}: crop 9:16 + "
                        f"{'subtitle dinamis' if subtitles_burned else 'tanpa subtitle'}")
            result = run_process(build_cmd(enc_args), cwd=str(tmp_dir))

            if result.returncode != 0 and enc_name != "libx264":
                logger.warning(f"Encoder {enc_name} gagal, mengulang dengan CPU (libx264). "
                               f"Detail: {result.stderr.strip()[-300:]}")
                _, cpu_args = EncoderDetector.video_args("cpu")
                result = run_process(build_cmd(cpu_args), cwd=str(tmp_dir))

            if result.returncode != 0 and broll:
                logger.warning(f"Render dengan B-roll gagal, mengulang tanpa B-roll. Detail: {result.stderr.strip()[-300:]}")
                result = run_process(build_cmd(enc_args, with_broll=False), cwd=str(tmp_dir))
                if result.returncode != 0 and enc_name != "libx264":
                    _, cpu_args = EncoderDetector.video_args("cpu")
                    result = run_process(build_cmd(cpu_args, with_broll=False), cwd=str(tmp_dir))

            if result.returncode != 0:
                logger.error(f"FFmpeg Error: {result.stderr}")
                raise RuntimeError(f"Gagal merender klip video via FFmpeg:\n{result.stderr[-1500:]}")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

        FFmpegEngine._validate_output(output_path, duration)
        logger.info(f"Berhasil merender klip vertikal: {output_path}")
        return output_path

    @staticmethod
    def _validate_output(output_path: str, expected_duration: float) -> None:
        """Pastikan hasil render benar-benar utuh. FFmpeg bisa 'sukses' dengan file kosong jika rentang waktu
        berada di luar durasi video; klip semacam itu tidak boleh dianggap berhasil (video mentah tidak akan dihapus)."""
        out = Path(output_path)
        problem = None
        if not out.exists() or out.stat().st_size < 20_000:
            problem = "file hasil render kosong/terlalu kecil"
        else:
            try:
                got = float(VideoInspector.inspect(str(out)).get("duration") or 0.0)
                if got < min(expected_duration * 0.5, max(0.5, expected_duration - 3.0)):
                    problem = f"durasi hasil render {got:.1f}s jauh di bawah yang diharapkan ({expected_duration:.1f}s)"
            except Exception as e:
                problem = f"hasil render tidak bisa dibaca ({e})"
        if problem:
            try:
                if out.exists():
                    out.unlink()
            except OSError:
                pass
            raise RuntimeError(f"Render tidak valid: {problem}. Periksa apakah rentang waktu klip berada di dalam durasi video.")

    @staticmethod
    def render_subtitle_preview(output_png: str, style: SubtitleStyle, sample_text: str = "Ini cara membuat uang") -> str:
        """Render satu frame contoh (latar gradasi gelap 1080x1920) untuk pratinjau gaya subtitle di Settings."""
        ffmpeg = FFmpegEngine.get_ffmpeg()
        tmp_dir = Path(tempfile.mkdtemp(prefix="preview_", dir=str(TEMP_DIR)))
        try:
            SubtitleRenderer.generate_preview_ass(str(tmp_dir / "preview.ass"), style, sample_text)
            sub_filter = "ass=preview.ass" + fontsdir_option()
            graph = (f"color=c=black:s={OUT_W}x{OUT_H}:r=10:d=2,format=rgb24,"
                     "geq=r='34+46*Y/H':g='30+36*Y/H':b='52+70*Y/H'," + sub_filter)
            cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", graph,
                   "-ss", "0.9", "-frames:v", "1", str(Path(output_png).resolve())]
            res = run_process(cmd, cwd=str(tmp_dir), timeout=60)
            if res.returncode != 0 or not Path(output_png).exists():
                raise RuntimeError(res.stderr.strip()[-600:] or "FFmpeg gagal membuat pratinjau.")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        return output_png
