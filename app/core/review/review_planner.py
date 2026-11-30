"""Perencana review: dari daftar adegan menjadi beberapa PART berurutan, masing-masing berisi \"beat\" (cuplikan pendek).

Cara kerja (lokal, tanpa AI):
  1. Tentukan bagian film yang dipakai: buang logo studio di awal & kredit di akhir. Mode tanpa spoiler hanya memakai
     ~72% pertama film, sehingga ending tidak pernah muncul.
  2. Bagi bagian itu menjadi N chapter berurutan (otomatis ~1 part per 25 menit film, atau sesuai pilihan pengguna).
  3. Tiap chapter dibagi ke beberapa \"slot\" waktu; dari tiap slot diambil adegan berskor tertinggi. Slot menjamin
     review mengikuti alur film secara kronologis, bukan hanya mengumpulkan adegan seru di satu tempat.
  4. Dalam adegan terpilih, ambil jendela 6-24 detik dengan energi audio tertinggi, lalu geser ke batas kalimat dialog.
  5. Beat pertama diberi peran \"hook\", terakhir \"outro\"; narasi ditulis kemudian (narration.py).

Durasi akhir part = durasi cuplikan + sedikit perpanjangan bila narasi lebih panjang dari cuplikan.
"""
import math
from typing import Dict, List, Optional

import numpy as np

from app.core.review.film_analyzer import energy_label

PART_PRESETS = {"pendek": 180.0, "sedang": 360.0, "panjang": 600.0}     # target detik per part
BEAT_MIN = 6.0
BEAT_MAX = 24.0
BEAT_AVG = 16.0
MIN_BEAT_FLOOR = 3.0
FILM_MINUTES_PER_PART = 25.0
SPOILER_FREE_FRACTION = 0.72


def usable_range(duration: float, spoiler_free: bool, skip_head: Optional[float] = None,
                 skip_tail: Optional[float] = None) -> tuple:
    long_film = duration > 1200
    head = skip_head if skip_head is not None else (45.0 if long_film else 0.0)
    tail = skip_tail if skip_tail is not None else (duration * 0.06 if long_film else 0.0)
    start, end = max(0.0, head), max(head + 30.0, duration - tail)
    end = min(end, duration)
    if spoiler_free:
        end = start + (end - start) * SPOILER_FREE_FRACTION
    return start, end


def auto_part_count(span: float) -> int:
    return int(max(1, min(10, round(span / 60.0 / FILM_MINUTES_PER_PART))))


def best_window(a: float, b: float, length: float, energy: np.ndarray, hop: float = 1.0) -> float:
    """Awal jendela `length` detik di dalam [a,b] dengan rata-rata energi tertinggi (seri -> yang paling awal)."""
    last = b - length
    if last <= a + 1e-6 or energy.size == 0:
        return a
    step = max(hop, 1.0)
    best_s, best_v, s = a, -1.0, a
    while s <= last + 1e-6:
        i0, i1 = int(s / hop), max(int(s / hop) + 1, int((s + length) / hop))
        seg = energy[i0:i1]
        v = float(seg.mean()) if seg.size else 0.0
        if v > best_v + 1e-6:
            best_s, best_v = s, v
        s += step
    return best_s


def _snap_window(s: float, e: float, scene_a: float, scene_b: float, segments: List[Dict]) -> tuple:
    """Geser awal ke awal kalimat & akhir ke akhir kalimat terdekat (maks 3 detik) agar dialog tidak terpotong."""
    if not segments:
        return s, e
    starts = [x["start"] for x in segments if scene_a - 1 <= x["start"] <= scene_b and abs(x["start"] - s) <= 3.0]
    ends = [x["end"] for x in segments if scene_a <= x["end"] <= scene_b + 1 and abs(x["end"] - e) <= 3.0]
    ns = min(starts, key=lambda v: abs(v - s)) if starts else s
    ne = min(ends, key=lambda v: abs(v - e)) if ends else e
    ns, ne = max(ns - 0.15, scene_a), ne + 0.2
    if ne - ns < MIN_BEAT_FLOOR or ne - ns > BEAT_MAX + 4.0:
        return s, e
    return ns, ne


def _excerpt(segments: List[Dict], a: float, b: float, limit: int = 520) -> str:
    text = " ".join(x["text"] for x in segments if x["end"] > a and x["start"] < b).strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "..."


def narration_budget_words(beat: Dict) -> int:
    """Batas jumlah kata narasi. Suara film dibuang, jadi narator-lah yang menceritakan adegan: narasi boleh mengisi
    ~80% cuplikan (TTS Indonesia ~2,5 kata/detik)."""
    factor = 2.2 if beat.get("role") == "hook" else 2.0
    return int(max(8, min(55, beat["duration"] * factor)))


def plan_review(scenes: List[Dict], energy: np.ndarray, duration: float, segments: Optional[List[Dict]] = None,
                part_seconds: float = 360.0, n_parts: int = 0, spoiler_free: bool = True,
                skip_head: Optional[float] = None, skip_tail: Optional[float] = None, hop: float = 1.0) -> List[Dict]:
    segments = segments or []
    start, end = usable_range(duration, spoiler_free, skip_head, skip_tail)
    span = end - start
    pool = [s for s in scenes if start <= (s["start"] + s["end"]) / 2 <= end and s["duration"] >= MIN_BEAT_FLOOR]
    if not pool:
        raise ValueError("Tidak ada adegan yang bisa dipakai. Coba turunkan sensitivitas adegan atau matikan mode tanpa spoiler.")

    n = int(n_parts) if n_parts and n_parts > 0 else auto_part_count(span)
    n = max(1, min(n, 20, len(pool)))
    target = min(float(part_seconds), span / n * 0.6)          # cuplikan tidak boleh lebih dari 60% chapter-nya
    target = max(target, 30.0)

    parts: List[Dict] = []
    beat_id = 0
    for i in range(n):
        a, b = start + span * i / n, start + span * (i + 1) / n
        k = int(max(3, round(target / BEAT_AVG)))
        edges = np.linspace(a, b, k + 1)
        chosen: List[Dict] = []
        for j in range(k):
            slot = [s for s in pool if edges[j] <= (s["start"] + s["end"]) / 2 < edges[j + 1] or
                    (j == k - 1 and (s["start"] + s["end"]) / 2 == edges[-1])]
            if slot:
                chosen.append(max(slot, key=lambda s: s["score"]))
        if not chosen:
            continue

        beats: List[Dict] = []
        for sc in chosen:
            length = min(sc["duration"], BEAT_MAX)
            ws = best_window(sc["start"], sc["end"], length, energy, hop)
            we = ws + length
            ws, we = _snap_window(ws, we, sc["start"], sc["end"], segments)
            we = min(we, duration)
            beats.append({
                "scene_id": sc["id"], "start": round(ws, 2), "end": round(we, 2), "duration": round(we - ws, 2),
                "score": sc["score"], "energy_label": energy_label(sc["energy"]),
                "text": _excerpt(segments, ws, we) or sc.get("text", "")[:520],
                "narration": "", "enabled": True,
            })
        # jaga total cuplikan <= target: buang beat berskor terendah (hook & penutup dipertahankan)
        while sum(x["duration"] for x in beats) > target * 1.05 and len(beats) > 3:
            idx = min(range(1, len(beats) - 1), key=lambda t: beats[t]["score"])
            beats.pop(idx)
        for pos, bt in enumerate(beats):
            beat_id += 1
            bt["id"] = beat_id
            bt["role"] = "hook" if pos == 0 else ("outro" if pos == len(beats) - 1 and len(beats) > 1 else "scene")
            bt["budget_words"] = narration_budget_words(bt)
        parts.append({"index": len(parts) + 1, "chapter_start": round(a, 1), "chapter_end": round(b, 1),
                      "footage": round(sum(x["duration"] for x in beats), 1), "beats": beats,
                      "title_hint": "", "summary": ""})
    if not parts:
        raise ValueError("Perencanaan menghasilkan 0 part.")
    for p in parts:
        p["total_parts"] = len(parts)
    return parts
