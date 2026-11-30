"""Impor subtitle film (.srt / .vtt) menjadi transkrip berformat sama dengan hasil Whisper.

Subtitle film biasanya jauh lebih akurat dan jauh lebih cepat daripada transkripsi Whisper pada film 2 jam,
jadi inilah sumber dialog yang disarankan untuk mode Review Film. Murni logika (tanpa Qt).
"""
import json
import re
from pathlib import Path
from typing import Dict, List, Optional

_TIME = re.compile(
    r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})\s*-->\s*(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")
_TAGS = re.compile(r"<[^>]+>|\{\\[^}]*\}")
_SPEAKER_DASH = re.compile(r"^\s*[-–—]\s*")
_SOUND_CUE = re.compile(r"^[\[\(\u266a].*[\]\)\u266a]$")      # [musik], (tertawa), ♪ ... ♪


def _secs(h, m, s, ms) -> float:
    ms = (ms or "0").ljust(3, "0")[:3]
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def read_text_any_encoding(path: str) -> str:
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, UnicodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def parse_subtitle_text(text: str) -> List[Dict]:
    """Isi .srt/.vtt -> [{id,start,end,text,words:[]}] berurutan waktu."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    segments: List[Dict] = []
    for block in re.split(r"\n\s*\n", text):
        lines = [ln for ln in block.split("\n") if ln.strip()]
        time_idx = next((i for i, ln in enumerate(lines) if _TIME.search(ln)), None)
        if time_idx is None:
            continue
        g = _TIME.search(lines[time_idx]).groups()
        start, end = _secs(*g[0:4]), _secs(*g[4:8])
        if end <= start:
            continue
        parts = []
        for ln in lines[time_idx + 1:]:
            ln = _SPEAKER_DASH.sub("", _TAGS.sub("", ln)).strip()
            if ln and not _SOUND_CUE.match(ln):
                parts.append(ln)
        content = re.sub(r"\s+", " ", " ".join(parts)).strip()
        if content:
            segments.append({"start": round(start, 3), "end": round(end, 3), "text": content, "words": []})
    segments.sort(key=lambda s: s["start"])
    for i, seg in enumerate(segments):
        seg["id"] = i
    return segments


def import_subtitle(subtitle_path: str, output_json_path: str, language: str = "auto") -> str:
    """Baca .srt/.vtt dan simpan sebagai transkrip JSON (tanpa waktu per kata; renderer memperkirakannya)."""
    segments = parse_subtitle_text(read_text_any_encoding(subtitle_path))
    if not segments:
        raise ValueError("File subtitle tidak berisi baris dialog yang bisa dibaca (.srt/.vtt).")
    data = {"language": language, "word_timestamps": False, "source": "subtitle", "segments": segments}
    out = Path(output_json_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(out)


def load_segments(transcript_json_path: Optional[str]) -> List[Dict]:
    """Segmen transkrip [{start,end,text}] dari JSON Whisper/subtitle (kosong bila tidak ada)."""
    if not transcript_json_path or not Path(transcript_json_path).exists():
        return []
    try:
        data = json.loads(Path(transcript_json_path).read_text(encoding="utf-8"))
    except Exception:
        return []
    out = []
    for seg in data.get("segments", []):
        t = re.sub(r"\s+", " ", (seg.get("text") or "")).strip()
        if t:
            out.append({"start": float(seg["start"]), "end": float(seg["end"]), "text": t})
    return out
