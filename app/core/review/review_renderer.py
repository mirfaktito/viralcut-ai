"""Render satu PART review menjadi satu file video.

Untuk tiap beat dibuat satu segmen (potong dari film -> skala 16:9 atau 9:16 dengan latar blur -> teks narasi dibakar;
suara film DIBUANG, hanya narasi TTS kita), semua segmen (plus kartu judul) disambung dengan
concat demuxer tanpa encode ulang. Semua parameter encode seragam agar penyambungan aman.
"""
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Dict, List, Optional

from config import TEMP_DIR
from app.core.ffmpeg_engine import EncoderDetector, FFmpegEngine, fontsdir_option, run_process
from app.core.subtitle_renderer import ass_escape, ass_style_color, ass_tag_color, ass_time, resolve_color
from app.core.video_inspector import VideoInspector
from app.utils.logger import logger
from app.utils.path_manager import get_ffmpeg, get_ffprobe

FPS = 30
LEAD = 0.35            # detik jeda sebelum narasi mulai
TAIL = 0.45            # detik sisa setelah narasi selesai
TITLE_SECONDS = 2.8
ProgressCb = Optional[Callable[[int, int, str], None]]
CancelCb = Optional[Callable[[], bool]]


class RenderCancelled(RuntimeError):
    pass


def output_size(aspect: str, quality: str = "1080p") -> tuple:
    if aspect == "9:16":
        return 1080, 1920
    return (1280, 720) if quality == "720p" else (1920, 1080)


def has_audio_stream(path: str) -> bool:
    kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
    res = subprocess.run([get_ffprobe(), "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                          "-of", "csv=p=0", str(path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kwargs)
    return res.returncode == 0 and bool(res.stdout.strip())


# ----------------------------------------------------------------------------- teks (ASS)
def wrap_lines(text: str, chars_per_line: int) -> List[str]:
    lines, cur = [], ""
    for w in text.split():
        if cur and len(cur) + 1 + len(w) > chars_per_line:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return lines


def caption_events(text: str, lead: float, narr_seconds: float, chars_per_line: int, max_lines: int = 2) -> List[tuple]:
    """[(mulai, selesai, teks)] - teks narasi dipecah per 1-2 baris, waktu sebanding jumlah karakter."""
    lines = wrap_lines(text, chars_per_line)
    chunks = ["\\N".join(ass_escape(x) for x in lines[i:i + max_lines]) for i in range(0, len(lines), max_lines)]
    sizes = [max(1, len(re.sub(r"\\N", "", c))) for c in chunks]
    total = float(sum(sizes))
    events, t = [], lead
    for c, sz in zip(chunks, sizes):
        d = max(0.9, narr_seconds * sz / total)
        events.append((t, t + d, c))
        t += d
    return events


def _ass_header(w: int, h: int, styles: List[str]) -> str:
    return ("[Script Info]\nScriptType: v4.00+\n" f"PlayResX: {w}\nPlayResY: {h}\nWrapStyle: 2\nScaledBorderAndShadow: yes\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding\n" + "\n".join(styles) +
            "\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")


def build_beat_ass(w: int, h: int, aspect: str, duration: float, narration: str, narr_seconds: float,
                   watermark: str = "", font: str = "Arial") -> str:
    vertical = aspect == "9:16"
    fs = int(w * 0.058) if vertical else int(h * 0.046)
    cpl = max(14, int(w * 0.84 / (fs * 0.56)))
    margin_v = int(h * 0.20) if vertical else int(h * 0.065)
    side = int(w * 0.08)
    cap_style = (f"Style: Cap,{font},{fs},&H00FFFFFF,&H000000FF,&H00101010,&H96000000,-1,0,0,0,100,100,0,0,1,"
                 f"{max(2, fs // 16)},1,2,{side},{side},{margin_v},1")
    mark_fs = max(18, int(fs * 0.5))
    mark_style = (f"Style: Mark,{font},{mark_fs},&H78FFFFFF,&H000000FF,&H78000000,&H00000000,-1,0,0,0,100,100,0,0,1,"
                  f"2,0,9,{int(w * 0.03)},{int(w * 0.03)},{int(h * 0.03)},1")
    out = _ass_header(w, h, [cap_style, mark_style])
    if narration.strip():
        for a, b, txt in caption_events(narration, LEAD, narr_seconds, cpl):
            out += f"Dialogue: 0,{ass_time(a)},{ass_time(min(b, duration))},Cap,,0,0,0,,{txt}\n"
    if watermark.strip():
        out += f"Dialogue: 1,{ass_time(0)},{ass_time(duration)},Mark,,0,0,0,,{ass_escape(watermark.strip())}\n"
    return out


def fit_lines(text: str, avail_px: float, max_fs: int, min_fs: int, max_lines: int, char_w: float = 0.64) -> tuple:
    """Ukuran font terbesar (max_fs..min_fs) agar `text` muat dalam <= max_lines baris selebar avail_px.
    Return (ukuran, [baris]). Bila tetap tak muat, dipangkas dengan elipsis (tidak pernah keluar layar)."""
    text = " ".join((text or "").split())
    fs = max_fs
    while fs >= min_fs:
        cpl = max(6, int(avail_px / (fs * char_w)))
        lines = wrap_lines(text, cpl)
        if len(lines) <= max_lines and all(len(x) <= cpl for x in lines):
            return fs, lines
        fs -= 2
    cpl = max(6, int(avail_px / (min_fs * char_w)))
    lines = wrap_lines(text, cpl)
    cut = lines[:max_lines]
    if len(lines) > max_lines and cut:
        cut[-1] = cut[-1][: max(1, cpl - 1)].rstrip() + "…"
    return min_fs, [x[:cpl] for x in cut]


def build_title_ass(w: int, h: int, film_title: str, part_index: int, total_parts: int, part_title: str,
                    accent: str = "#FFD400", font: str = "Arial") -> str:
    """Kartu judul. Ukuran font mengikuti sisi acuan (lebar untuk 9:16, tinggi untuk 16:9) dan semua teks DIBUNGKUS
    ke 84% lebar layar, jadi judul panjang tidak terpotong di format vertikal."""
    vertical = h > w
    base = w if vertical else h
    avail = w * 0.84
    name_fs, name_lines = fit_lines(film_title.strip() or "Review Film", avail,
                                    int(base * (0.10 if vertical else 0.075)), int(base * 0.045), 3)
    hint = " ".join((part_title or "").split())[:90]
    hint_fs, hint_lines = fit_lines(hint, avail, int(base * (0.05 if vertical else 0.038)), int(base * 0.028), 3) \
        if hint else (0, [])
    tag_fs = int(base * (0.042 if vertical else 0.032))
    part_fs = int(base * (0.055 if vertical else 0.042))
    style = (f"Style: T,{font},{part_fs},&H00FFFFFF,&H000000FF,&H00101010,&H00000000,-1,0,0,0,100,100,1,0,1,2,0,5,"
             f"{int(w * 0.08)},{int(w * 0.08)},0,1")
    a = ass_tag_color(resolve_color(accent))
    name = "\\N".join(ass_escape(x) for x in name_lines)
    text = (f"{{\\fs{tag_fs}\\c{a}\\b1}}REVIEW FILM{{\\r}}\\N{{\\fs{name_fs}\\b1}}{name}{{\\r}}\\N"
            f"{{\\fs{part_fs}\\b1}}Part {part_index}/{total_parts}{{\\r}}")
    if hint_lines:
        text += f"\\N{{\\fs{hint_fs}\\b0\\c&HDDDDDD&}}" + "\\N".join(ass_escape(x) for x in hint_lines) + "{\\r}"
    return _ass_header(w, h, [style]) + f"Dialogue: 0,{ass_time(0.2)},{ass_time(TITLE_SECONDS)},T,,0,0,0,,{text}\n"


# ----------------------------------------------------------------------------- filter FFmpeg
def video_filter(w: int, h: int, aspect: str, duration: float, ass_name: str) -> str:
    fade = f"fade=t=in:st=0:d=0.12,fade=t=out:st={max(0.0, duration - 0.12):.3f}:d=0.12"
    tail = f"setsar=1,fps={FPS},ass={ass_name}{fontsdir_option()},{fade}[v]"
    if aspect == "9:16":
        return (f"[0:v]split=2[a][b];[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                f"boxblur=24:2,eq=brightness=-0.08[bg];[b]scale={w}:{h}:force_original_aspect_ratio=decrease[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2,{tail}")
    return (f"[0:v]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black,{tail}")


def audio_filter(duration: float, has_narr: bool, narr_idx: int) -> str:
    """Rantai audio -> label [a].

    HAK CIPTA: suara asli film TIDAK PERNAH dipakai (tidak ada input [0:a] sama sekali). Satu-satunya suara di hasil
    adalah narasi TTS kita sendiri; bila narasi tidak ada, hasilnya hening (anullsrc)."""
    norm = "aresample=48000,aformat=channel_layouts=stereo"
    fade = f"afade=t=in:st=0:d=0.08,afade=t=out:st={max(0.0, duration - 0.12):.3f}:d=0.12"
    lead_ms = int(LEAD * 1000)
    if has_narr:
        return (f"[{narr_idx}:a]{norm},adelay={lead_ms}|{lead_ms},volume=2.0,apad=whole_dur={duration:.3f},"
                f"atrim=0:{duration:.3f},{fade}[a]")
    return f"[{narr_idx}:a]{norm},atrim=0:{duration:.3f},{fade}[a]"          # narr_idx = input anullsrc


# ----------------------------------------------------------------------------- renderer
class ReviewRenderer:
    def __init__(self, source: str, settings: dict, aspect: str = "16:9", quality: str = "1080p"):
        self.source = str(Path(source).resolve())
        self.settings = settings
        self.aspect = aspect if aspect in ("16:9", "9:16") else "16:9"
        self.w, self.h = output_size(self.aspect, quality)
        info = VideoInspector.inspect(self.source)
        self.source_duration = float(info.get("duration") or 0.0)
        self.enc_mode = settings.get("encoder", "auto")
        self.font = "Arial"
        self.watermark = (settings.get("thumbnail_watermark_text") or "").strip()

    # --- util
    def _run(self, build_cmd, tmp: Path):
        enc_name, enc_args = EncoderDetector.video_args(self.enc_mode)
        res = run_process(build_cmd(enc_args), cwd=str(tmp))
        if res.returncode != 0 and enc_name != "libx264":
            logger.warning(f"Encoder {enc_name} gagal pada review, mengulang dengan CPU. {res.stderr.strip()[-200:]}")
            _, cpu_args = EncoderDetector.video_args("cpu")
            res = run_process(build_cmd(cpu_args), cwd=str(tmp))
        if res.returncode != 0:
            raise RuntimeError(f"FFmpeg gagal merender segmen review:\n{res.stderr[-1500:]}")

    def _common_out(self, enc_args: List[str], duration: float) -> List[str]:
        return [*enc_args, "-r", str(FPS), "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-t", f"{duration:.3f}"]

    # --- kartu judul
    def render_title_card(self, out: Path, tmp: Path, film_title: str, part: Dict) -> float:
        (tmp / "title.ass").write_text(build_title_ass(self.w, self.h, film_title, part["index"], part["total_parts"],
                                                       part.get("title_hint", ""), font=self.font), encoding="utf-8")
        dur = TITLE_SECONDS + 0.2
        vf = (f"fade=t=in:st=0:d=0.3,ass=title.ass{fontsdir_option()},fade=t=out:st={dur - 0.3:.2f}:d=0.3,"
              f"setsar=1")

        def cmd(enc_args):
            return [get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", f"color=c=0x0E0E14:s={self.w}x{self.h}:r={FPS}:d={dur}",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                    "-vf", vf, "-map", "0:v", "-map", "1:a", *self._common_out(enc_args, dur), str(out)]
        self._run(cmd, tmp)
        return dur

    # --- satu beat
    def render_beat(self, beat: Dict, narr: Optional[Dict], out: Path, tmp: Path) -> float:
        start = float(beat["start"])
        planned = float(beat["duration"])
        narr_audio = narr.get("audio") if narr else None
        narr_sec = float(narr.get("duration", 0.0)) if narr else 0.0
        text = (narr or {}).get("text", "") or ""
        need = (LEAD + narr_sec + TAIL) if text.strip() else 0.0
        dur = max(planned, need)
        dur = min(dur, max(0.0, self.source_duration - start))
        if dur < 1.0:
            raise RuntimeError(f"Beat {beat['id']} berada di luar durasi film.")

        tag = f"b{beat['id']}"
        ass_name = f"{tag}.ass"
        (tmp / ass_name).write_text(
            build_beat_ass(self.w, self.h, self.aspect, dur, text, narr_sec, self.watermark, self.font), encoding="utf-8")

        has_narr_audio = bool(narr_audio) and Path(narr_audio).exists()
        inputs = ["-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", self.source]
        if has_narr_audio:
            inputs += ["-i", str(Path(narr_audio).resolve())]
            narr_idx = 1
        else:
            inputs += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
            narr_idx = 1
        graph = (video_filter(self.w, self.h, self.aspect, dur, ass_name) + ";" +
                 audio_filter(dur, has_narr_audio, narr_idx))

        def cmd(enc_args):
            return [get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", *inputs,
                    "-filter_complex", graph, "-map", "[v]", "-map", "[a]", *self._common_out(enc_args, dur), str(out)]
        self._run(cmd, tmp)
        return dur

    # --- satu part
    def render_part(self, part: Dict, out_file: str, narration: Dict[int, Dict], film_title: str = "",
                    title_card: bool = True, progress_cb: ProgressCb = None, cancel_cb: CancelCb = None) -> Dict:
        """`narration`: {beat_id: {text, audio(path|None), duration}}. Return {duration, timeline}."""
        beats = [b for b in part["beats"] if b.get("enabled", True)]
        if not beats:
            raise RuntimeError(f"Part {part['index']} tidak punya beat aktif.")
        out = Path(out_file)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix="review_", dir=str(TEMP_DIR)))
        total = len(beats) + (1 if title_card else 0)
        done, segments, timeline, t_cursor = 0, [], [], 0.0
        try:
            if title_card:
                seg = tmp / "seg_000.mp4"
                if progress_cb:
                    progress_cb(done, total, f"Part {part['index']}: kartu judul...")
                t_cursor += self.render_title_card(seg, tmp, film_title, part)
                segments.append(seg)
                done += 1
            for i, beat in enumerate(beats, 1):
                if cancel_cb and cancel_cb():
                    raise RenderCancelled("Render dibatalkan.")
                if progress_cb:
                    progress_cb(done, total, f"Part {part['index']}: cuplikan {i}/{len(beats)}...")
                seg = tmp / f"seg_{i:03d}.mp4"
                d = self.render_beat(beat, narration.get(beat["id"]), seg, tmp)
                segments.append(seg)
                timeline.append({"beat_id": beat["id"], "at": round(t_cursor, 2), "duration": round(d, 2),
                                 "film_start": beat["start"]})
                t_cursor += d
                done += 1
            list_file = tmp / "list.txt"
            list_file.write_text("".join(f"file '{p.name}'\n" for p in segments), encoding="utf-8")
            res = run_process([get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
                               "-i", "list.txt", "-c", "copy", "-movflags", "+faststart", str(out.resolve())], cwd=str(tmp))
            if res.returncode != 0:
                raise RuntimeError(f"Gagal menyambung segmen review:\n{res.stderr[-1200:]}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        FFmpegEngine._validate_output(str(out), t_cursor)
        if progress_cb:
            progress_cb(total, total, f"Part {part['index']} selesai.")
        return {"duration": round(t_cursor, 2), "timeline": timeline}
