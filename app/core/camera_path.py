"""Jalur kamera crop 9:16 (fungsi murni, tanpa OpenCV/Qt supaya mudah diuji).

Jalur kamera = daftar keyframe (waktu_detik, x_piksel). Keyframe diubah menjadi SATU ekspresi filter `crop` FFmpeg yang
dievaluasi per frame lewat variabel `t`, sehingga bingkai 9:16 bisa bergeser mengikuti pembicara tanpa render ganda.
"""
import math
from typing import List, Sequence, Tuple

Keyframe = Tuple[float, float]

# Lompatan pada pergantian kamera (cut) dijatuhkan sedikit SEBELUM frame pertama shot baru, supaya frame itu
# pasti memakai posisi baru walau ada pembulatan waktu.
CUT_OLD_END = 0.014
CUT_NEW_START = 0.010
MIN_SHOT_SECONDS = 0.25


def even(value: float) -> int:
    value = int(value)
    return value - (value % 2)


def spring_smooth(targets: Sequence[float], dt: float, smooth_time: float, max_speed: float,
                  snap_indexes=()) -> List[float]:
    """Penghalus kritis-teredam (gaya 'SmoothDamp'): gerak mulus, tanpa overshoot. `snap_indexes` = indeks yang langsung
    melompat ke target (awal shot baru / potongan keras)."""
    snaps = set(snap_indexes)
    smooth_time = max(1e-3, smooth_time)
    omega = 2.0 / smooth_time
    x = omega * dt
    damp = 1.0 / (1.0 + x + 0.48 * x * x + 0.235 * x * x * x)
    out: List[float] = []
    cur, vel = (targets[0] if targets else 0.0), 0.0
    for i, target in enumerate(targets):
        if i == 0 or i in snaps:
            cur, vel = target, 0.0
            out.append(cur)
            continue
        change = cur - target
        max_change = max_speed * smooth_time
        change = max(-max_change, min(max_change, change))
        reach = cur - change
        temp = (vel + omega * change) * dt
        vel = (vel - omega * temp) * damp
        new = reach + (change + temp) * damp
        if (target - cur > 0.0) == (new > target):      # jangan melewati target
            new, vel = target, 0.0
        cur = new
        out.append(cur)
    return out


def rdp(points: Sequence[Keyframe], eps: float) -> List[Keyframe]:
    """Penyederhanaan Ramer-Douglas-Peucker (jarak vertikal pada sumbu x) secara iteratif."""
    n = len(points)
    if n <= 2:
        return list(points)
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        ta, xa = points[a]
        tb, xb = points[b]
        span = (tb - ta) or 1e-9
        worst, worst_i = -1.0, -1
        for i in range(a + 1, b):
            ti, xi = points[i]
            line = xa + (xb - xa) * (ti - ta) / span
            err = abs(xi - line)
            if err > worst:
                worst, worst_i = err, i
        if worst > eps:
            keep[worst_i] = True
            stack.append((a, worst_i))
            stack.append((worst_i, b))
    return [p for p, k in zip(points, keep) if k]


def build_keyframes(times: Sequence[float], xs: Sequence[float], shot_ranges: Sequence[Tuple[int, int]],
                    cut_times: Sequence[float], eps: float = 4.0, max_keyframes: int = 220) -> List[Keyframe]:
    """Padatkan jalur rapat (times, xs) menjadi keyframe jarang. `shot_ranges` = (indeks_awal, indeks_akhir) per shot;
    `cut_times[k]` = waktu cut yang membuka shot ke k+1. Antar shot dibuat lompatan (bukan geseran)."""
    for attempt in range(10):
        kfs: List[Keyframe] = []
        for si, (a, b) in enumerate(shot_ranges):
            pts = [(float(times[k]), float(xs[k])) for k in range(a, b + 1)]
            simp = rdp(pts, eps)
            if si > 0:
                simp[0] = (cut_times[si - 1] - CUT_NEW_START, simp[0][1])
            if si < len(shot_ranges) - 1:
                simp[-1] = (cut_times[si] - CUT_OLD_END, simp[-1][1])
            kfs.extend(simp)
        # waktu harus naik ketat
        cleaned: List[Keyframe] = []
        for t, x in kfs:
            if cleaned and t <= cleaned[-1][0] + 1e-4:
                continue
            cleaned.append((t, x))
        if len(cleaned) <= max_keyframes:
            return cleaned
        eps *= 1.7
    return cleaned


def merge_close_cuts(cuts: Sequence[float], duration: float) -> List[float]:
    """Buang cut di sangat awal/akhir klip atau yang terlalu rapat satu sama lain."""
    out: List[float] = []
    last = 0.0
    for c in sorted(cuts):
        if c <= MIN_SHOT_SECONDS or c >= duration - MIN_SHOT_SECONDS:
            continue
        if c - last < MIN_SHOT_SECONDS:
            continue
        out.append(float(c))
        last = c
    return out


def _num(v: float) -> str:
    text = f"{v:.1f}"
    return text[:-2] if text.endswith(".0") else text


def build_x_expression(keyframes: Sequence[Keyframe]) -> str:
    """Ekspresi FFmpeg x(t) linear-sepotong-sepotong dari keyframe.

    Disusun sebagai pohon biner seimbang (if(lt(t,T), kiri, kanan)), bukan if bersarang berantai: parser ekspresi FFmpeg
    hanya mengizinkan ±100 tingkat bersarang, sedangkan pohon seimbang cukup ±8 tingkat untuk ratusan keyframe."""
    kfs = list(keyframes)
    if not kfs:
        return "0"
    if all(abs(x - kfs[0][1]) < 0.75 for _, x in kfs):
        return str(int(round(kfs[0][1])))
    segs = []          # (waktu_mulai, ekspresi)
    for i in range(len(kfs) - 1):
        t0, x0 = kfs[i]
        t1, x1 = kfs[i + 1]
        if abs(x1 - x0) < 0.75:
            seg = str(int(round(x0)))
        else:
            slope = (x1 - x0) / max(1e-6, t1 - t0)
            seg = f"{_num(x0)}{slope:+.2f}*(t-{t0:.3f})"
        segs.append((t0, seg))
    segs.append((kfs[-1][0], str(int(round(kfs[-1][1])))))

    def build(lo: int, hi: int) -> str:
        if hi - lo == 1:
            return segs[lo][1]
        mid = (lo + hi) // 2
        return f"if(lt(t,{segs[mid][0]:.3f}),{build(lo, mid)},{build(mid, hi)})"

    return build(0, len(segs))


def build_crop_filter(crop_w: int, crop_h: int, keyframes: Sequence[Keyframe]) -> str:
    """Filter crop. Jalur statis -> crop biasa; jalur bergerak -> x diekspresikan terhadap waktu."""
    expr = build_x_expression(keyframes)
    if expr.lstrip("-").isdigit():
        return f"crop={crop_w}:{crop_h}:{expr}:0"
    return f"crop=w={crop_w}:h={crop_h}:x='{expr}':y=0"


def static_crop_filter(crop_w: int, crop_h: int, x: float) -> str:
    return f"crop={crop_w}:{crop_h}:{int(round(x))}:0"
