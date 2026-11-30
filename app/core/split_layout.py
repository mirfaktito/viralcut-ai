"""Mode split-screen 9:16: dua orang ditumpuk atas-bawah (v1.13.0). Fungsi murni (numpy), tanpa OpenCV/Qt.

Tiap setengah layar 1080x960 (rasio 9:8) menampilkan satu orang. Per SHOT (antar cut kamera) dipilih dua orang:
  - kandidat = wajah yang hadir >= 40% shot; dipilih 2 dengan skor bicara tertinggi (skor dari speaker_tracker:
    gerak mulut x korelasi suara), yang tidak saling tumpang-tindih; orang yang tidak bicara tetap tampil bila ia salah satu
    dari dua teratas (inilah gunanya split-screen: lawan bicara terlihat).
  - urutan: yang berada di KIRI frame sumber tampil di ATAS, yang di KANAN di BAWAH (stabil, tidak tertukar-tukar).
Ukuran jendela crop SAMA untuk seluruh klip (ffmpeg `crop` mengevaluasi w/h sekali), diambil dari median tinggi wajah;
posisi x,y tiap jendela mengikuti wajahnya (dihaluskan + zona mati) dan dikodekan sebagai ekspresi `t` FFmpeg.
Shot yang tidak punya dua orang (mis. close-up satu orang) memakai crop 9:16 tunggal biasa; peralihan layout memakai
`overlay=enable=...` sehingga tetap satu filtergraph (satu kali encode).
"""
import math
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

import numpy as np

from app.core.camera_path import Keyframe, build_keyframes, build_x_expression, even

OUT_W = 1080
HALF_H = 960
ASPECT = OUT_W / HALF_H            # 1.125 (9:8)
FACE_FRAC = 0.34                   # tinggi wajah ~ 34% tinggi jendela
HEAD_POS = 0.42                    # pusat wajah di 42% dari atas jendela (ruang kepala)
MAX_H_FRAC = 0.58                  # tinggi jendela maksimum (bagian tinggi sumber); aman bila ada trim subtitle 40%
MIN_H_FRAC = 0.28
MIN_PRESENCE = 0.4                 # wajah harus ada >= 40% durasi shot
MIN_SHOT_SECONDS = 2.0             # shot lebih pendek dari ini tidak dijadikan split
MIN_SEPARATION = 0.9               # jarak pusat >= 0.9 x rata-rata lebar kedua wajah (cegah satu orang terhitung dua)
DEADZONE_FRAC = 0.05
SMOOTH_SECONDS = 0.8
KF_EPS = 6.0
GAP_CLOSE_SECONDS = 1.0            # celah hilang-sekejap (mis. wajah tertutup) yang masih dianggap "keduanya ada"


@dataclass
class SplitLayout:
    cw: int
    ch: int
    top_x: List[Keyframe]
    top_y: List[Keyframe]
    bot_x: List[Keyframe]
    bot_y: List[Keyframe]
    intervals: List[Tuple[float, float]]           # detik saat split aktif
    full: bool                                     # True = split sepanjang klip (tanpa layer tunggal)
    still: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)    # tx, ty, bx, by awal (untuk thumbnail)
    pairs: List[dict] = field(default_factory=list)                    # debug: pasangan per shot

    def static(self) -> "SplitLayout":
        tx, ty, bx, by = self.still
        return SplitLayout(self.cw, self.ch, [(0.0, tx)], [(0.0, ty)], [(0.0, bx)], [(0.0, by)],
                           [(0.0, 1e6)], True, self.still, self.pairs)

    @property
    def coverage(self) -> float:
        return sum(b - a for a, b in self.intervals)


# ----------------------------------------------------------------------------------------------- perencanaan
def _fill(values: np.ndarray, valid: np.ndarray) -> np.ndarray:
    idx = np.where(valid)[0]
    if len(idx) == 0:
        return values
    return np.interp(np.arange(len(values)), idx, values[idx])


def _smooth(values: np.ndarray, win: int) -> np.ndarray:
    if win <= 1 or len(values) < 3:
        return values
    pad = win // 2
    padded = np.concatenate([np.full(pad, values[0]), values, np.full(win - pad - 1, values[-1])])
    return np.convolve(padded, np.ones(win) / win, mode="valid")[: len(values)]


def _hold(values: np.ndarray, dz: float) -> np.ndarray:
    """Zona mati: abaikan gerak kecil; bila melampaui zona, ikuti dengan tertinggal sejauh `dz`."""
    out = np.empty_like(values)
    cur = values[0]
    for i, v in enumerate(values):
        if v - cur > dz:
            cur = v - dz
        elif cur - v > dz:
            cur = v + dz
        out[i] = cur
    return out


def _runs(mask: np.ndarray) -> List[Tuple[int, int]]:
    """Rentang (awal, akhir_inklusif) dari True berurutan."""
    out, start = [], None
    for i, v in enumerate(mask):
        if v and start is None:
            start = i
        elif not v and start is not None:
            out.append((start, i - 1))
            start = None
    if start is not None:
        out.append((start, len(mask) - 1))
    return out


def both_present_runs(present: np.ndarray, a: int, b: int, idxs: np.ndarray, fps: float,
                      min_seconds: float = MIN_SHOT_SECONDS) -> List[Tuple[int, int]]:
    """Rentang sampel (indeks global) saat KEDUA orang terlihat: celah <= 1 dtk ditutup, rentang < 2 dtk dibuang.
    Bila salah satu pergi/keluar frame di tengah shot, layout kembali ke crop tunggal."""
    both = (present[a, idxs] & present[b, idxs]).astype(bool)
    gap = max(1, int(round(GAP_CLOSE_SECONDS * fps)))
    runs = _runs(both)
    merged: List[List[int]] = []
    for r0, r1 in runs:
        if merged and r0 - merged[-1][1] - 1 <= gap:
            merged[-1][1] = r1
        else:
            merged.append([r0, r1])
    need = int(math.ceil(min_seconds * fps))
    return [(int(idxs[r0]), int(idxs[r1])) for r0, r1 in merged if r1 - r0 + 1 >= need]


def choose_pair(present: np.ndarray, cx: np.ndarray, fw: np.ndarray, score: np.ndarray,
                idxs: np.ndarray) -> Optional[Tuple[int, int]]:
    """Dua track untuk satu shot (kiri, kanan) atau None bila tidak ada dua orang yang layak."""
    T = present.shape[0]
    n_s = len(idxs)
    cands = []
    for k in range(T):
        pres = present[k, idxs]
        if pres.mean() < MIN_PRESENCE:
            continue
        weight = float(np.nansum(np.where(pres, score[k, idxs], 0.0))) + 0.05 * float(pres.sum())
        cands.append((weight, k, float(np.nanmedian(cx[k, idxs][pres])), float(np.nanmedian(fw[k, idxs][pres]))))
    if len(cands) < 2:
        return None
    cands.sort(reverse=True)
    w1, k1, x1, f1 = cands[0]
    for _, k2, x2, f2 in cands[1:]:
        if abs(x1 - x2) >= MIN_SEPARATION * (f1 + f2) / 2.0:
            return (k1, k2) if x1 <= x2 else (k2, k1)
    return None


def plan_split_layout(present: np.ndarray, cx: np.ndarray, cy: Optional[np.ndarray], fw: np.ndarray, fh: np.ndarray,
                      score: np.ndarray, shot_of: np.ndarray, cuts: Sequence[float], fps: float, W0: int, H0: int,
                      dur: float, ids: Optional[Sequence[int]] = None) -> Optional[SplitLayout]:
    T, n = present.shape
    if T < 2 or n < 4:
        return None
    if cy is None:
        cy = np.full((T, n), H0 * 0.40)
    n_shots = int(shot_of.max()) + 1
    starts = [0.0] + [float(c) for c in cuts]
    ends = [float(c) for c in cuts] + [float(dur)]

    chosen = []                                       # (idxs, (top_track, bottom_track), t0, t1)
    intervals: List[Tuple[float, float]] = []
    for sh in range(n_shots):
        idxs = np.where(shot_of == sh)[0]
        if len(idxs) == 0 or sh >= len(starts):
            continue
        t0, t1 = starts[sh], ends[sh]
        if t1 - t0 < MIN_SHOT_SECONDS:
            continue
        pair = choose_pair(present, cx, fw, score, idxs)
        if not pair:
            continue
        runs = both_present_runs(present, pair[0], pair[1], idxs, fps)
        if not runs:
            continue
        chosen.append((idxs, pair, t0, t1))
        for r0, r1 in runs:                           # sampel -> detik; tepi shot memakai waktu cut yang tepat
            a_t = t0 if r0 == int(idxs[0]) else r0 / fps
            b_t = t1 if r1 == int(idxs[-1]) else (r1 + 1) / fps
            if intervals and abs(intervals[-1][1] - a_t) < 0.05:
                intervals[-1] = (intervals[-1][0], b_t)
            else:
                intervals.append((a_t, b_t))
    if not chosen:
        return None

    # ukuran jendela global dari median tinggi wajah pada shot split
    heights = []
    for idxs, (a, b), _, _ in chosen:
        for k in (a, b):
            pres = present[k, idxs]
            heights.append(float(np.nanmedian(fh[k, idxs][pres])))
    ch = float(np.clip(float(np.median(heights)) / FACE_FRAC, MIN_H_FRAC * H0, MAX_H_FRAC * H0))
    cw = ch * ASPECT
    if cw > W0:
        cw, ch = float(W0), W0 / ASPECT
    cw, ch = even(cw), even(ch)
    ch = min(ch, even(MAX_H_FRAC * H0))
    cw = min(W0, even(ch * ASPECT))

    # jalur rapat per slot (atas/bawah) di semua sampel; shot non-split menahan nilai terakhir
    win = max(3, int(round(SMOOTH_SECONDS * fps)))
    paths = {s: {"x": np.full(n, np.nan), "y": np.full(n, np.nan)} for s in ("top", "bot")}
    pairs_dbg = []
    for idxs, (a, b), t0, t1 in chosen:
        for slot, k in (("top", a), ("bot", b)):
            pres = present[k, idxs]
            px = _smooth(_fill(cx[k, idxs].copy(), pres), win)
            py = _smooth(_fill(cy[k, idxs].copy(), pres), win)
            px = _hold(px, DEADZONE_FRAC * cw)
            py = _hold(py, DEADZONE_FRAC * ch)
            paths[slot]["x"][idxs] = np.clip(px - cw / 2.0, 0, W0 - cw)
            paths[slot]["y"][idxs] = np.clip(py - HEAD_POS * ch, 0, H0 - ch)
        pairs_dbg.append({"t0": t0, "t1": t1, "top": int(ids[a]) if ids is not None else a,
                          "bottom": int(ids[b]) if ids is not None else b})
    for s in paths.values():
        for key in ("x", "y"):
            arr = s[key]
            valid = ~np.isnan(arr)
            s[key] = _fill(np.where(valid, arr, 0.0), valid)

    # keyframe per slot (lompat di tiap cut, bukan geseran)
    ranges = []
    for sh in range(n_shots):
        idxs = np.where(shot_of == sh)[0]
        if len(idxs):
            ranges.append((int(idxs[0]), int(idxs[-1])))
    times = np.arange(n) / fps
    cut_t = [float(c) for c in cuts][: max(0, len(ranges) - 1)]

    def kfs(arr):
        return build_keyframes(times, arr, ranges, cut_t, eps=KF_EPS)

    first = int(np.where(shot_of == int(shot_of[chosen[0][0][0]]))[0][0])
    still = (float(paths["top"]["x"][first]), float(paths["top"]["y"][first]),
             float(paths["bot"]["x"][first]), float(paths["bot"]["y"][first]))
    full = len(intervals) == 1 and intervals[0][0] <= 0.05 and intervals[0][1] >= dur - 0.05
    return SplitLayout(cw=int(cw), ch=int(ch), top_x=kfs(paths["top"]["x"]), top_y=kfs(paths["top"]["y"]),
                       bot_x=kfs(paths["bot"]["x"]), bot_y=kfs(paths["bot"]["y"]), intervals=intervals, full=full,
                       still=still, pairs=pairs_dbg)


# ----------------------------------------------------------------------------------------------- filter FFmpeg
def _coord(kfs: Sequence[Keyframe]) -> str:
    expr = build_x_expression(kfs)
    return expr if expr.lstrip("-").isdigit() else f"'{expr}'"


def _window(cw: int, ch: int, xk, yk) -> str:
    return (f"crop=w={cw}:h={ch}:x={_coord(xk)}:y={_coord(yk)},"
            f"scale={OUT_W}:{HALF_H}:flags=lanczos,setsar=1")


def build_split_filter(layout: SplitLayout, single_filter: Optional[str] = None) -> str:
    """Filtergraph `-vf` (satu input, satu output) 1080x1920. `single_filter` = crop 9:16 tunggal untuk shot yang
    bukan split (dipakai bila split tidak sepanjang klip)."""
    top = _window(layout.cw, layout.ch, layout.top_x, layout.top_y)
    bot = _window(layout.cw, layout.ch, layout.bot_x, layout.bot_y)
    if layout.full or not single_filter:
        return f"split=2[sa][sb];[sa]{top}[st];[sb]{bot}[sbm];[st][sbm]vstack=inputs=2"
    enable = "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in layout.intervals)
    single = f"{single_filter},scale={OUT_W}:{HALF_H * 2}:flags=lanczos,setsar=1"
    return (f"split=3[s0][s1][s2];[s0]{single}[sg];[s1]{top}[st];[s2]{bot}[sbm];"
            f"[st][sbm]vstack=inputs=2[sp];[sg][sp]overlay=enable='{enable}'")
