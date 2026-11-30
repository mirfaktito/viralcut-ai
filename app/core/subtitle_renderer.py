"""Subtitle dinamis per kata (gaya Alex Hormozi) berbasis format ASS + libass (FFmpeg).

Alur:
  transkrip JSON (word-level timestamps) -> kata relatif terhadap klip -> dikelompokkan
  2-3 kata per layar -> satu event ASS per kata yang sedang diucapkan -> FFmpeg filter `ass`.

Visual: teks tebal + outline hitam tebal, kata aktif berwarna cerah dengan animasi pop-up.
Posisi bisa diatur manual (tinggi vertikal & geser horizontal) pada video 1080x1920.
Gaya tersedia: hormozi, single, kotak, progresif, neon, bersih (lihat PRESETS).
"""
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

PLAY_W = 1080
PLAY_H = 1920
SIDE_MARGIN = 60

COLOR_PRESETS = {
    "kuning": "#FFE600",
    "hijau": "#39FF14",
    "cyan": "#00E5FF",
    "oranye": "#FF9F1C",
    "pink": "#FF3D9A",
    "putih": "#FFFFFF",
    "merah": "#FF3B30",
    "ungu": "#B26BFF",
}

# Konfigurasi tiap gaya. size/outline = pengali terhadap ukuran font & ketebalan outline pengguna.
#   progressive : kata muncul satu-satu seiring ucapan (posisi teks tetap, tidak bergeser)
#   pop         : animasi membesar-mengecil pada kata aktif (dimatikan di gaya kotak agar kotaknya rata)
#   box         : teks di atas kotak gelap semi-transparan
#   glow        : outline berwarna + blur (efek neon)
PRESETS = {
    "hormozi":   dict(label="Hormozi - 2-3 kata, kata aktif berwarna + pop-up", max_words=3, progressive=False, pop=True,  box=False, glow=False, size=1.00, outline=1.0),
    "single":    dict(label="Satu kata besar per layar (pop-up)",              max_words=1, progressive=False, pop=True,  box=False, glow=False, size=1.00, outline=1.0),
    "kotak":     dict(label="Kotak - teks putih di kotak gelap, kata aktif berwarna", max_words=3, progressive=False, pop=False, box=True,  glow=False, size=0.90, outline=1.0),
    "progresif": dict(label="Progresif - kata muncul satu per satu",           max_words=4, progressive=True,  pop=True,  box=False, glow=False, size=0.95, outline=1.0),
    "neon":      dict(label="Neon - teks putih dengan cahaya berwarna",        max_words=3, progressive=False, pop=True,  box=False, glow=True,  size=1.00, outline=0.6),
    "bersih":    dict(label="Bersih - kecil & rapi, 4-5 kata, tanpa animasi",  max_words=5, progressive=False, pop=False, box=False, glow=False, size=0.72, outline=0.6),
}
HOOK_FONT_SIZE = 68               # ukuran teks hook (kotak berwarna di bagian atas layar)
HOOK_BOX_PAD = 14                 # jarak kotak dari teks
HOOK_Y_PERCENT = 22.0             # tinggi pusat teks hook; di bawah area UI atas Shorts, di atas subtitle
HOOK_SECONDS = 2.8
Y_MIN, Y_MAX = 5.0, 95.0          # batas tinggi vertikal (persen tinggi layar)
X_MIN, X_MAX = -40.0, 40.0        # batas geser horizontal (persen lebar layar)

_PUNCT_STRIP = " \t\r\n\"'`“”‘’()[]{}<>,.;:-–—…"
_SENTENCE_END = (".", "?", "!", "…")


# ----------------------------------------------------------------------------------------
# Helper warna & waktu ASS
# ----------------------------------------------------------------------------------------
def resolve_color(value: str, fallback: str = "#FFE600") -> str:
    """Terima nama preset ('kuning') atau hex '#RRGGBB'; kembalikan hex valid."""
    if not value:
        return fallback
    value = value.strip()
    if value.lower() in COLOR_PRESETS:
        return COLOR_PRESETS[value.lower()]
    if re.fullmatch(r"#?[0-9a-fA-F]{6}", value):
        return "#" + value.lstrip("#").upper()
    return fallback


def _bgr(hex_color: str) -> str:
    h = hex_color.lstrip("#")
    return f"{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def ass_style_color(hex_color: str, alpha: int = 0) -> str:
    """Format warna untuk baris Style: &HAABBGGRR"""
    return f"&H{alpha:02X}{_bgr(hex_color)}"


def ass_tag_color(hex_color: str) -> str:
    """Format warna untuk override tag inline: &HBBGGRR&"""
    return f"&H{_bgr(hex_color)}&"


def ass_time(seconds: float) -> str:
    cs_total = max(0, int(round(seconds * 100)))
    h, rem = divmod(cs_total, 360000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def ass_escape(text: str) -> str:
    return (text.replace("\\", "/").replace("{", "(").replace("}", ")")
            .replace("\r", " ").replace("\n", " "))


def is_heavy_font(font_name: str) -> bool:
    low = font_name.lower()
    return any(k in low for k in ("black", "impact", "extrabold", "extra bold", "heavy", "ultra"))


def est_char_width(font_size: float, uppercase: bool) -> float:
    """Perkiraan lebar rata-rata satu karakter untuk font tebal; dipakai agar teks tidak keluar layar."""
    return font_size * (0.72 if uppercase else 0.58)


# ----------------------------------------------------------------------------------------
# Gaya subtitle
# ----------------------------------------------------------------------------------------
@dataclass
class SubtitleStyle:
    preset: str = "hormozi"            # salah satu kunci PRESETS
    font_name: str = "Arial Black"
    font_size: int = 100
    highlight_color: str = "#FFE600"
    text_color: str = "#FFFFFF"
    outline_color: str = "#000000"
    position: str = "center"           # center | lower (hanya dipakai bila y_percent kosong)
    uppercase: bool = True
    max_words: int = 3
    y_percent: Optional[float] = None  # tinggi pusat teks: 0 = paling atas, 100 = paling bawah
    x_offset: float = 0.0              # geser horizontal dari tengah, dalam persen lebar layar (- kiri, + kanan)

    @classmethod
    def from_settings(cls, settings: dict) -> "SubtitleStyle":
        s = settings or {}
        try:
            size = int(s.get("subtitle_font_size", 100))
        except (TypeError, ValueError):
            size = 100
        preset = s.get("subtitle_style") if s.get("subtitle_style") in PRESETS else "hormozi"
        position = s.get("subtitle_position") if s.get("subtitle_position") in ("center", "lower") else "center"
        return cls(
            preset=preset,
            font_name=(s.get("subtitle_font") or "Arial Black").strip(),
            font_size=max(40, min(160, size)),
            highlight_color=resolve_color(s.get("subtitle_color", "kuning")),
            position=position,
            uppercase=bool(s.get("subtitle_uppercase", True)),
            max_words=PRESETS[preset]["max_words"],
            y_percent=_to_float(s.get("subtitle_y_percent"), None),
            x_offset=_to_float(s.get("subtitle_x_offset"), 0.0),
        )

    @property
    def cfg(self) -> dict:
        return PRESETS.get(self.preset, PRESETS["hormozi"])

    @property
    def eff_font_size(self) -> int:
        """Ukuran font efektif setelah pengali gaya."""
        return max(30, int(round(self.font_size * self.cfg["size"])))

    @property
    def outline_size(self) -> int:
        if self.cfg["box"]:
            return max(10, round(self.eff_font_size * 0.20))       # tebal outline = jarak kotak dari teks
        return max(3, round(self.eff_font_size * 0.095 * self.cfg["outline"]))

    @property
    def y_percent_eff(self) -> float:
        if self.y_percent is None:
            return 66.0 if self.position == "lower" else 50.0
        return _clamp(self.y_percent, Y_MIN, Y_MAX)

    @property
    def y_pos(self) -> int:
        return int(PLAY_H * self.y_percent_eff / 100.0)

    @property
    def x_pos(self) -> int:
        return int(PLAY_W * (50.0 + _clamp(self.x_offset, X_MIN, X_MAX)) / 100.0)

    @property
    def max_text_width(self) -> float:
        """Lebar maksimum teks yang masih muat di layar dari titik tengah x_pos (termasuk padding kotak)."""
        room = 2 * (min(self.x_pos, PLAY_W - self.x_pos) - SIDE_MARGIN)
        if self.cfg["box"]:
            room -= 2 * self.outline_size
        return max(300.0, float(room))


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _to_float(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ----------------------------------------------------------------------------------------
# Renderer
# ----------------------------------------------------------------------------------------
class SubtitleRenderer:

    # ---------------------------- pengambilan kata ----------------------------
    @staticmethod
    def transcript_has_word_timestamps(transcript_json_path: str) -> bool:
        try:
            with open(transcript_json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return any(seg.get("words") for seg in data.get("segments", []))
        except Exception:
            return False

    @staticmethod
    def _estimate_words(seg: dict) -> List[dict]:
        """Cadangan untuk transkrip lama tanpa word timestamps: bagi durasi segmen proporsional panjang kata."""
        tokens = (seg.get("text") or "").split()
        if not tokens:
            return []
        start, end = float(seg["start"]), float(seg["end"])
        total_weight = sum(len(t) + 1 for t in tokens)
        words, cursor = [], start
        for t in tokens:
            dur = (end - start) * (len(t) + 1) / total_weight
            words.append({"word": t, "start": cursor, "end": cursor + dur})
            cursor += dur
        return words

    @staticmethod
    def _clean_token(raw: str, uppercase: bool) -> str:
        text = raw.strip().strip(_PUNCT_STRIP)
        text = ass_escape(text)
        return text.upper() if uppercase else text

    @staticmethod
    def load_clip_words(transcript_json_path: str, clip_start: float, clip_end: float,
                        uppercase: bool = True) -> List[dict]:
        """Kata-kata dalam rentang klip, waktunya relatif terhadap awal klip."""
        if not transcript_json_path or not Path(transcript_json_path).exists():
            return []
        with open(transcript_json_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        clip_len = max(0.0, clip_end - clip_start)
        words: List[dict] = []
        for seg in data.get("segments", []):
            if float(seg.get("end", 0)) <= clip_start or float(seg.get("start", 0)) >= clip_end:
                continue
            seg_words = seg.get("words") or SubtitleRenderer._estimate_words(seg)
            for w in seg_words:
                raw = (w.get("word") or "").strip()
                if not raw:
                    continue
                ws, we = float(w["start"]), float(w["end"])
                if we <= clip_start or ws >= clip_end:
                    continue
                shown = SubtitleRenderer._clean_token(raw, uppercase)
                if not shown:
                    continue
                words.append({
                    "text": shown,
                    "start": max(0.0, ws - clip_start),
                    "end": min(clip_len, we - clip_start),
                    "ends_sentence": raw.endswith(_SENTENCE_END),
                    "ends_clause": raw.endswith((",", ";", ":")),
                })

        words.sort(key=lambda w: w["start"])
        # Rapikan: durasi minimum, dan tidak saling tumpang tindih
        for i, w in enumerate(words):
            if w["end"] < w["start"] + 0.08:
                w["end"] = w["start"] + 0.08
            if i + 1 < len(words) and w["end"] > words[i + 1]["start"]:
                w["end"] = max(w["start"] + 0.04, words[i + 1]["start"])
        return words

    # ---------------------------- pengelompokan ----------------------------
    @staticmethod
    def _chunk_words(words: List[dict], style: SubtitleStyle) -> List[List[dict]]:
        if style.preset == "single":
            return [[w] for w in words]

        max_chars = max(8, int((style.max_text_width / est_char_width(style.eff_font_size, style.uppercase)) * 1.1))
        chunks: List[List[dict]] = []
        cur: List[dict] = []
        for w in words:
            if cur:
                cur_chars = sum(len(x["text"]) for x in cur) + len(cur) - 1
                gap = w["start"] - cur[-1]["end"]
                if (len(cur) >= style.max_words
                        or cur_chars + 1 + len(w["text"]) > max_chars
                        or gap > 0.55
                        or cur[-1]["ends_sentence"]
                        or (cur[-1]["ends_clause"] and len(cur) >= 2)):
                    chunks.append(cur)
                    cur = []
            cur.append(w)
        if cur:
            chunks.append(cur)
        return chunks

    # ---------------------------- pembuatan ASS ----------------------------
    @staticmethod
    def _header(style: SubtitleStyle) -> str:
        bold = 0 if is_heavy_font(style.font_name) else -1
        cfg = style.cfg
        if cfg["box"]:
            border_style, outline_col, shadow = 3, "&H00181818", 0            # kotak gelap opak (tanpa garis sambungan)
        elif cfg["glow"]:
            border_style, outline_col, shadow = 1, ass_style_color(style.highlight_color), 0
        else:
            border_style, outline_col, shadow = 1, ass_style_color(style.outline_color), 3
        return (
            "[Script Info]\n"
            "ScriptType: v4.00+\n"
            f"PlayResX: {PLAY_W}\n"
            f"PlayResY: {PLAY_H}\n"
            "WrapStyle: 2\n"
            "ScaledBorderAndShadow: yes\n"
            "\n"
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
            "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: Dynamic,{style.font_name},{style.eff_font_size},{ass_style_color(style.text_color)},"
            f"&H000000FF,{outline_col},&H96000000,{bold},0,0,0,100,100,0,0,{border_style},"
            f"{style.outline_size},{shadow},5,{SIDE_MARGIN},{SIDE_MARGIN},0,1\n"
            # Hook: teks hitam di kotak berwarna (warna kotak = warna sorot subtitle), dipakai di detik-detik pertama klip
            f"Style: Hook,{style.font_name},{HOOK_FONT_SIZE},&H00000000,&H000000FF,"
            f"{ass_style_color(style.highlight_color)},&H00000000,{bold},0,0,0,100,100,0,0,3,"
            f"{HOOK_BOX_PAD},0,5,{SIDE_MARGIN},{SIDE_MARGIN},0,1\n"
            "\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        )

    @staticmethod
    def _fit_scale(text: str, font_size: float, uppercase: bool, max_width: float) -> int:
        """Persentase skala agar satu baris muat di lebar yang tersedia."""
        max_width = max_width * 0.92   # sisakan ruang untuk animasi pop (112%)
        width = len(text) * est_char_width(font_size, uppercase)
        if width <= max_width:
            return 100
        return max(50, int(max_width / width * 100))

    @staticmethod
    def _is_emphasis(token: str) -> bool:
        return any(c.isdigit() for c in token) or len(token) >= 8

    @staticmethod
    def build_hook_event(style: SubtitleStyle, text: str, seconds: float = HOOK_SECONDS,
                         y_percent: float = HOOK_Y_PERCENT) -> Optional[str]:
        """Satu baris Dialogue untuk teks hook: muncul dari detik 0 (membesar halus), hilang memudar."""
        from app.core.hook_overlay import wrap_hook
        text = (text or "").strip()
        if not text or seconds <= 0:
            return None
        text = text.upper() if style.uppercase else text
        avail = PLAY_W - 2 * SIDE_MARGIN - 2 * HOOK_BOX_PAD
        max_chars = max(8, int(avail * 0.92 / est_char_width(HOOK_FONT_SIZE, style.uppercase)))
        lines = wrap_hook(ass_escape(text), max_chars, max_lines=4)
        if not lines:
            return None
        y = int(PLAY_H * _clamp(y_percent, Y_MIN, Y_MAX) / 100.0)
        body = "\\N".join(lines)
        tags = f"{{\\an5\\pos({PLAY_W // 2},{y})\\fad(120,300)\\fscx88\\fscy88\\t(0,180,\\fscx100\\fscy100)}}"
        return f"Dialogue: 1,{ass_time(0.0)},{ass_time(seconds)},Hook,,0,0,0,,{tags}{body}"

    @staticmethod
    def build_ass(words: List[dict], style: SubtitleStyle, hook: Optional[dict] = None) -> Optional[str]:
        """hook (opsional) = {"text": str, "seconds": float, "y_percent": float}."""
        hook_line = None
        if hook and hook.get("text"):
            hook_line = SubtitleRenderer.build_hook_event(style, hook["text"], float(hook.get("seconds", HOOK_SECONDS)),
                                                          float(hook.get("y_percent", HOOK_Y_PERCENT)))
        if not words and not hook_line:
            return None

        cfg = style.cfg
        hl = ass_tag_color(style.highlight_color)
        base_col = ass_tag_color(style.text_color)
        x, y = style.x_pos, style.y_pos
        fs = style.eff_font_size
        glow_tag = "\\blur4" if cfg["glow"] else ""
        chunks = SubtitleRenderer._chunk_words(words, style)
        lines: List[str] = []

        for ci, chunk in enumerate(chunks):
            next_chunk_start = chunks[ci + 1][0]["start"] if ci + 1 < len(chunks) else None

            if style.preset == "single":
                w = chunk[0]
                size = int(fs * 1.35)
                base = SubtitleRenderer._fit_scale(w["text"], size, style.uppercase, style.max_text_width)
                end = w["end"] + 0.12
                if next_chunk_start is not None:
                    end = min(end, next_chunk_start)
                end = max(end, w["start"] + 0.12)
                color = hl if SubtitleRenderer._is_emphasis(w["text"]) else base_col
                s0, s1 = int(base * 0.70), int(base * 1.15)
                text = (f"{{\\an5\\pos({x},{y})\\fs{size}\\1c{color}\\fscx{s0}\\fscy{s0}"
                        f"\\t(0,100,\\fscx{s1}\\fscy{s1})\\t(100,180,\\fscx{base}\\fscy{base})}}{w['text']}")
                lines.append(f"Dialogue: 0,{ass_time(w['start'])},{ass_time(end)},Dynamic,,0,0,0,,{text}")
                continue

            # --- gaya berkelompok: hormozi / kotak / progresif / neon / bersih ---
            joined = " ".join(w["text"] for w in chunk)
            base = SubtitleRenderer._fit_scale(joined, fs, style.uppercase, style.max_text_width)
            s0, s1 = int(base * 0.86), int(base * 1.12)

            for i, w in enumerate(chunk):
                start = w["start"]
                if i + 1 < len(chunk):
                    end = chunk[i + 1]["start"]
                else:
                    end = w["end"] + 0.12
                    if next_chunk_start is not None:
                        end = min(end, next_chunk_start)
                end = max(end, start + 0.06)

                parts = []
                for j, ww in enumerate(chunk):
                    if j == i and cfg["glow"]:
                        # neon: kata aktif = putih + cahaya penuh; kata lain = cahaya redup
                        pop = (f"\\fscx{s0}\\fscy{s0}\\t(0,90,\\fscx{s1}\\fscy{s1})"
                               f"\\t(90,170,\\fscx{base}\\fscy{base})") if cfg["pop"] else ""
                        parts.append(f"{{\\1c&HFFFFFF&\\3a&H00&{pop}}}{ww['text']}"
                                     f"{{\\1c{base_col}\\3a&HC0&\\fscx{base}\\fscy{base}}}")
                    elif j == i:
                        pop = (f"\\fscx{s0}\\fscy{s0}\\t(0,90,\\fscx{s1}\\fscy{s1})"
                               f"\\t(90,170,\\fscx{base}\\fscy{base})") if cfg["pop"] else ""
                        parts.append(f"{{\\1c{hl}{pop}}}{ww['text']}{{\\1c{base_col}\\fscx{base}\\fscy{base}}}")
                    elif j > i and cfg["progressive"]:
                        # belum diucapkan: tetap ikut menentukan tata letak, tapi tak terlihat (teks tidak bergeser)
                        parts.append(f"{{\\alpha&HFF&}}{ww['text']}{{\\alpha&H00&}}")
                    else:
                        parts.append(ww["text"])
                dim = "\\3a&HC0&" if cfg["glow"] else ""
                text = f"{{\\an5\\pos({x},{y}){glow_tag}{dim}\\fscx{base}\\fscy{base}}}" + " ".join(parts)
                lines.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Dynamic,,0,0,0,,{text}")

        if hook_line:
            lines.insert(0, hook_line)
        return SubtitleRenderer._header(style) + "\n".join(lines) + "\n"

    @staticmethod
    def generate_ass_for_clip(transcript_json_path: str, clip_start: float, clip_end: float,
                              output_ass_path: str, style: SubtitleStyle = None, hook: Optional[dict] = None) -> Optional[str]:
        style = style or SubtitleStyle()
        words = SubtitleRenderer.load_clip_words(transcript_json_path, clip_start, clip_end, style.uppercase)
        content = SubtitleRenderer.build_ass(words, style, hook)
        if not content:
            return None
        Path(output_ass_path).parent.mkdir(parents=True, exist_ok=True)
        with open(output_ass_path, "w", encoding="utf-8") as f:
            f.write(content)
        return output_ass_path

    @staticmethod
    def generate_preview_ass(output_ass_path: str, style: SubtitleStyle, sample_text: str = "Ini cara membuat uang") -> str:
        """ASS contoh untuk pratinjau di menu Settings. Kata ke-2 aktif pada detik ke-0.9."""
        words, t = [], 0.0
        for tok in sample_text.split():
            shown = tok.upper() if style.uppercase else tok
            words.append({"text": shown, "start": t, "end": t + 0.5,
                          "ends_sentence": False, "ends_clause": False})
            t += 0.5
        content = SubtitleRenderer.build_ass(words, style) or ""
        Path(output_ass_path).parent.mkdir(parents=True, exist_ok=True)
        with open(output_ass_path, "w", encoding="utf-8") as f:
            f.write(content)
        return output_ass_path

    # ---------------------------- SRT lama (tetap tersedia untuk ekspor) ----------------------------
    @staticmethod
    def generate_srt_for_clip(transcript_json_path: str, clip_start: float, clip_end: float,
                              output_srt_path: str) -> Optional[str]:
        if not Path(transcript_json_path).exists():
            return None

        with open(transcript_json_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        filtered_segments = []
        sub_id = 1
        for seg in data.get("segments", []):
            seg_start, seg_end = seg["start"], seg["end"]
            if seg_end >= clip_start and seg_start <= clip_end:
                rel_start = max(0.0, seg_start - clip_start)
                rel_end = min(clip_end - clip_start, seg_end - clip_start)
                if rel_end > rel_start:
                    filtered_segments.append({"id": sub_id, "start": rel_start, "end": rel_end,
                                              "text": seg["text"].strip()})
                    sub_id += 1

        if not filtered_segments:
            return None

        def format_time(seconds):
            hours = int(seconds // 3600)
            minutes = int((seconds % 3600) // 60)
            secs = int(seconds % 60)
            millis = int((seconds - int(seconds)) * 1000)
            return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"

        srt_lines = []
        for s in filtered_segments:
            srt_lines.append(str(s["id"]))
            srt_lines.append(f"{format_time(s['start'])} --> {format_time(s['end'])}")
            srt_lines.append(s["text"])
            srt_lines.append("")

        Path(output_srt_path).parent.mkdir(parents=True, exist_ok=True)
        with open(output_srt_path, "w", encoding="utf-8") as f:
            f.write("\n".join(srt_lines))
        return output_srt_path
