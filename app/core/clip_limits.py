"""Batas durasi klip Short + pemotongan/pembagian rentang waktu (murni, tanpa Qt).

SHORT_MAX_SECONDS = 155.4 detik: durasi klip terpanjang yang masih dianggap video Short. Rentang yang lebih panjang
bisa dibagi otomatis menjadi beberapa bagian (Part 1, Part 2, ...) yang masing-masing <= batas, dipotong di batas kalimat
(jeda/akhir segmen transkrip) bila ada transkrip.
"""
import json
import math
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SHORT_MAX_SECONDS = 155.4
MIN_CLIP_SECONDS = 5.0
SENTENCE_END = (".", "?", "!", "…")


def clamp_duration_range(min_d, max_d) -> Tuple[float, float]:
    """Rapikan pengaturan durasi: max dalam [10, 155.4], min dalam [5, max-5]."""
    try:
        mx = float(max_d)
    except (TypeError, ValueError):
        mx = 60.0
    try:
        mn = float(min_d)
    except (TypeError, ValueError):
        mn = 25.0
    mx = max(10.0, min(SHORT_MAX_SECONDS, mx))
    mn = max(MIN_CLIP_SECONDS, min(mn, mx - 5.0))
    return round(mn, 1), round(mx, 1)


def parse_time(text: str) -> Optional[float]:
    """'90', '90.5', '1:30', '01:30.5', '1:02:03' -> detik. None bila tidak valid."""
    text = (text or "").strip().lower().replace(",", ".").rstrip("s").strip()
    if not text:
        return None
    parts = text.split(":")
    if len(parts) > 3 or not all(re.fullmatch(r"\d+(\.\d+)?", p) for p in parts):
        return None
    total = 0.0
    for p in parts:
        total = total * 60 + float(p)
    return total


def format_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    m, s = divmod(seconds, 60)
    h, m = divmod(int(m), 60)
    return f"{h}:{m:02d}:{s:04.1f}" if h else f"{m}:{s:04.1f}"


def load_units(transcript_json_path: Optional[str]) -> List[Dict]:
    """Segmen transkrip [{start,end,text}] (kosong bila tidak ada transkrip)."""
    if not transcript_json_path or not Path(transcript_json_path).exists():
        return []
    try:
        data = json.loads(Path(transcript_json_path).read_text(encoding="utf-8"))
    except Exception:
        return []
    units = []
    for seg in data.get("segments", []):
        text = re.sub(r"\s+", " ", (seg.get("text") or "")).strip()
        if text:
            units.append({"start": float(seg["start"]), "end": float(seg["end"]), "text": text})
    return units


def excerpt_for_range(units: List[Dict], start: float, end: float, limit: int = 120) -> str:
    words = " ".join(u["text"] for u in units if u["end"] > start and u["start"] < end).strip()
    return words if len(words) <= limit else words[:limit].rstrip() + "..."


def _boundaries(units: List[Dict], lo: float, hi: float) -> List[Tuple[float, float]]:
    """Kandidat titik potong (waktu, bobot) pada (lo, hi): akhir segmen; kalimat selesai lebih disukai."""
    out = []
    for i, u in enumerate(units):
        t = u["end"]
        if lo < t < hi:
            nxt_gap = (units[i + 1]["start"] - t) if i + 1 < len(units) else 1.0
            quality = (2.0 if u["text"].endswith(SENTENCE_END) else 0.0) + min(1.0, max(0.0, nxt_gap))
            out.append((t, quality))
    return out


def split_range(start: float, end: float, units: Optional[List[Dict]] = None,
                max_len: float = SHORT_MAX_SECONDS, min_part: float = 20.0) -> List[Tuple[float, float]]:
    """Bagi [start, end] menjadi bagian-bagian <= max_len yang kira-kira sama panjang.
    Titik potong digeser ke akhir kalimat terdekat (maks +-25% panjang target) bila transkrip tersedia.
    Bagian terakhir tidak pernah lebih pendek dari min_part (digabung bila perlu selama tetap <= max_len)."""
    start, end = float(start), float(end)
    total = end - start
    if total <= 0:
        return []
    if total <= max_len:
        return [(round(start, 2), round(end, 2))]
    n = math.ceil(total / max_len)
    min_part = min(min_part, total / n)                 # rentang pendek: jangan paksa bagian minimum yang mustahil
    cuts: List[float] = []
    prev = start
    for k in range(1, n):
        left = n - k                                    # jumlah bagian yang masih tersisa SETELAH potongan ini
        target = (end - prev) / (left + 1)              # seimbangkan ulang dari sisa durasi (anti-drift)
        ideal = prev + target
        hard_lo = max(prev + min_part, end - left * max_len)        # sisa harus masih muat di bagian berikutnya
        hard_hi = min(prev + max_len, end - left * min_part)        # dan bagian berikutnya tidak boleh terlalu pendek
        lo, hi = max(hard_lo, ideal - target * 0.25), min(hard_hi, ideal + target * 0.25)
        t = min(max(ideal, hard_lo), hard_hi)
        if units and hi > lo:
            cands = _boundaries(units, lo, hi)
            if cands:
                t = max(cands, key=lambda c: (c[1] - abs(c[0] - ideal) / target * 2.0))[0]
        cuts.append(t)
        prev = t
    points = [start] + cuts + [end]
    parts = [(round(points[i], 2), round(points[i + 1], 2)) for i in range(len(points) - 1)]
    # bagian terakhir terlalu pendek -> gabung ke sebelumnya bila masih muat
    if len(parts) > 1 and (parts[-1][1] - parts[-1][0]) < min_part and (parts[-1][1] - parts[-2][0]) <= max_len:
        parts = parts[:-2] + [(parts[-2][0], parts[-1][1])]
    # jaring pengaman terakhir: pecah paksa bagian yang masih > max_len
    safe: List[Tuple[float, float]] = []
    for a, b in parts:
        while b - a > max_len + 1e-6:
            safe.append((a, round(a + max_len, 2)))
            a = round(a + max_len, 2)
        safe.append((a, b))
    return safe


def cap_clip(clip: Dict, max_len: float = SHORT_MAX_SECONDS) -> Tuple[Dict, bool]:
    """Pastikan satu klip tidak melebihi batas Short. Return (klip, dipotong?)."""
    if clip["end"] - clip["start"] <= max_len + 1e-6:
        return clip, False
    capped = dict(clip)
    capped["end"] = round(clip["start"] + max_len, 2)
    capped["duration"] = round(max_len, 2)
    return capped, True
