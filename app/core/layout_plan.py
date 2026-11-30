"""Layout otomatis 9:16 untuk SEGALA jenis video (v1.14.0). Fungsi murni (numpy), tanpa OpenCV/Qt.

Setiap SHOT (antar cut kamera) diklasifikasi dari data wajah hasil speaker_tracker, lalu dipilihkan tata letak 9:16:

  speaker : satu orang berbicara / podcast / wawancara -> bingkai mengikuti pembicara (perilaku lama, termasuk bingkai
            dua orang berdekatan dan sinkron suara)
  split   : dua orang berjauhan ditumpuk atas-bawah (hanya bila "Auto: split-screen" dinyalakan)
  stream  : konten + facecam kecil di pojok (stream game, kuliah dengan PiP, tutorial dengan kamera): konten penuh di
            ATAS (blur-fit), facecam diperbesar di BAWAH
  fit     : tidak ada wajah (rekaman layar, slide, gameplay tanpa kamera, b-roll): seluruh frame ditampilkan utuh di
            tengah dengan latar blur (tidak ada bagian yang terpotong)

Facecam dikenali dari: satu wajah kecil (5-24% tinggi frame), statis, di area pojok, ada gerak mulut/kepala alami
(ikon potret statis di HUD game tidak lolos), dan tidak ada wajah besar lain. Podcast/vlog tidak salah dikira stream
karena wajahnya besar, bergerak antar-sampel, atau jumlahnya lebih dari satu.

Layout tiap shot digabung menjadi satu filtergraph FFmpeg (`split` + `overlay=enable=between(t,a,b)`), jadi klip
dengan beberapa jenis shot tetap di-encode sekali.
"""
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from app.core.camera_path import even

OUT_W, OUT_H = 1080, 1920
GAME_H, CAM_H = 1160, 760                # tata letak stream: konten di atas (1160 px), facecam di bawah (760 px)
CAM_ASPECT = OUT_W / CAM_H
CAM_FACE_FRAC = 0.58                     # tinggi wajah ~58% tinggi jendela facecam (kepala + sedikit bahu)
CAM_HEAD_POS = 0.47                      # pusat wajah sedikit di atas tengah jendela

MIN_PRESENCE = 0.4                       # wajah harus ada >= 40% shot untuk dihitung
CAM_MIN_FACE, CAM_MAX_FACE = 0.05, 0.24  # tinggi wajah facecam (bagian tinggi frame)
BIG_FACE = 0.15                          # wajah sebesar ini = bukan facecam (shot talking-head biasa)
CORNER = 0.35                            # pusat wajah di <=35% atau >=65% pada KEDUA sumbu = pojok
STATIC_STD = 0.02                        # simpangan posisi (bagian lebar/tinggi) maksimum untuk wajah "diam di tempat"
LIVE_ACT = 0.05                          # ambang aktivitas mulut/kepala; ikon potret statis ~0
LIVE_FRAC = 0.15                         # minimal sekian bagian sampel dengan aktivitas
MIN_SEGMENT_SECONDS = 1.5                # segmen layout lebih pendek digabung ke tetangga (cegah kedip)

KINDS = ("speaker", "split", "stream", "fit")
LABEL = {"speaker": "ikuti pembicara", "split": "split-screen", "stream": "konten + facecam", "fit": "tampil utuh (blur)"}


@dataclass
class ShotLayout:
    kind: str
    t0: float
    t1: float
    cam: Optional[Tuple[float, float, float, float]] = None   # pusat facecam (cx, cy) + ukuran wajah (fw, fh), koordinat sumber
    reason: str = ""

    @property
    def seconds(self) -> float:
        return max(0.0, self.t1 - self.t0)


# ----------------------------------------------------------------------------------------------- klasifikasi
def _track_stats(present, cx, cy, fh, act, k, idxs, W0, H0) -> Optional[dict]:
    pres = present[k, idxs]
    if pres.mean() < MIN_PRESENCE:
        return None
    px, py, ph = cx[k, idxs][pres], cy[k, idxs][pres], fh[k, idxs][pres]
    a = act[k, idxs][pres] if act is not None else np.zeros(pres.sum())
    return {"k": k, "pf": float(pres.mean()), "x": float(np.median(px)) / W0, "y": float(np.median(py)) / H0,
            "h": float(np.median(ph)) / H0, "sx": float(np.std(px)) / W0, "sy": float(np.std(py)) / H0,
            "live": float((a > LIVE_ACT).mean()) if len(a) else 0.0,
            "raw": (float(np.median(px)), float(np.median(py)), float(np.median(fh[k, idxs][pres])))}


def is_facecam(st: dict) -> bool:
    in_corner = (st["x"] <= CORNER or st["x"] >= 1 - CORNER) and (st["y"] <= CORNER or st["y"] >= 1 - CORNER)
    return (CAM_MIN_FACE <= st["h"] <= CAM_MAX_FACE and in_corner and st["sx"] <= STATIC_STD
            and st["sy"] <= STATIC_STD and st["live"] >= LIVE_FRAC)


def is_static_icon(st: dict) -> bool:
    """Wajah kecil, statis, di pojok, TANPA gerak sama sekali = ikon potret/avatar di HUD game atau logo, bukan orang."""
    in_corner = (st["x"] <= CORNER or st["x"] >= 1 - CORNER) and (st["y"] <= CORNER or st["y"] >= 1 - CORNER)
    return (st["h"] <= CAM_MAX_FACE and in_corner and st["sx"] <= STATIC_STD and st["sy"] <= STATIC_STD
            and st["live"] < LIVE_FRAC)


def classify_shot(stats: List[dict]) -> Tuple[str, Optional[dict], str]:
    """(jenis, statistik facecam atau None, alasan) untuk satu shot."""
    stats = [s for s in stats if not is_static_icon(s)]
    if not stats:
        return "fit", None, "tidak ada wajah"
    cams = [s for s in stats if is_facecam(s)]
    others_big = [s for s in stats if s not in cams and s["h"] >= BIG_FACE]     # wajah besar lain = shot talking-head
    if len(cams) == 1 and not others_big:
        return "stream", cams[0], "satu wajah kecil statis di pojok = facecam"
    return "speaker", None, f"{len(stats)} wajah"


def classify_shots(present: np.ndarray, cx: np.ndarray, cy: Optional[np.ndarray], fh: np.ndarray, act: Optional[np.ndarray],
                   shot_of: np.ndarray, cuts: Sequence[float], W0: int, H0: int, dur: float) -> List[ShotLayout]:
    T, n = present.shape
    if cy is None:
        cy = np.full((T, n), H0 * 0.5)
    n_shots = int(shot_of.max()) + 1 if n else 0
    starts = [0.0] + [float(c) for c in cuts]
    ends = [float(c) for c in cuts] + [float(dur)]
    out: List[ShotLayout] = []
    for sh in range(n_shots):
        idxs = np.where(shot_of == sh)[0]
        if len(idxs) == 0 or sh >= len(starts):
            continue
        stats = [s for s in (_track_stats(present, cx, cy, fh, act, k, idxs, W0, H0) for k in range(T)) if s]
        kind, cam, why = classify_shot(stats)
        out.append(ShotLayout(kind, starts[sh], ends[sh], cam["raw"] if cam else None, why))
    return out


def smooth_segments(shots: List[ShotLayout], min_seconds: float = MIN_SEGMENT_SECONDS) -> List[ShotLayout]:
    """Gabungkan shot bersebelahan sejenis; segmen terlalu pendek mengikuti tetangga terpanjang (cegah layout berkedip)."""
    segs = [ShotLayout(s.kind, s.t0, s.t1, s.cam, s.reason) for s in shots]
    changed = True
    while changed and len(segs) > 1:
        changed = False
        for i, s in enumerate(segs):
            if s.seconds >= min_seconds:
                continue
            nb = [j for j in (i - 1, i + 1) if 0 <= j < len(segs)]
            j = max(nb, key=lambda t: segs[t].seconds)
            tgt = segs[j]
            tgt.t0, tgt.t1 = min(tgt.t0, s.t0), max(tgt.t1, s.t1)
            if tgt.cam is None and s.kind == tgt.kind:
                tgt.cam = s.cam
            segs.pop(i)
            changed = True
            break
    merged: List[ShotLayout] = []
    for s in segs:
        if merged and merged[-1].kind == s.kind and abs(merged[-1].t1 - s.t0) < 0.05 and (
                s.kind != "stream" or merged[-1].cam == s.cam):
            merged[-1].t1 = s.t1
        else:
            merged.append(s)
    return merged


# ----------------------------------------------------------------------------------------------- filter
def _step_expr(times_values: Sequence[Tuple[float, float]]) -> str:
    """Ekspresi FFmpeg konstan-bertahap: nilai berganti pada waktu t tertentu. [(mulai_detik, nilai)] terurut."""
    pts = list(times_values)
    if len({round(v) for _, v in pts}) == 1:
        return str(int(round(pts[0][1])))
    expr = str(int(round(pts[-1][1])))
    for i in range(len(pts) - 2, -1, -1):
        expr = f"if(lt(t,{pts[i + 1][0]:.3f}),{int(round(pts[i][1]))},{expr})"
    return expr


def _quote(expr: str) -> str:
    return expr if expr.lstrip("-").isdigit() else f"'{expr}'"


@dataclass
class LayoutPlan:
    segments: List[ShotLayout]
    speaker_filter: str                     # crop 9:16 pembicara (rantai filter tunggal, bisa bergerak)
    src_w: int
    src_h: int
    cam_size: Tuple[int, int] = (0, 0)      # (cw, ch) jendela facecam (sama untuk seluruh klip)
    split: Optional[object] = None          # SplitLayout (opsional)
    dur: float = 0.0

    # ---- ringkasan
    def seconds_by_kind(self) -> Dict[str, float]:
        out: Dict[str, float] = {}
        for s in self.segments:
            out[s.kind] = out.get(s.kind, 0.0) + s.seconds
        return out

    def dominant(self) -> str:
        sec = self.seconds_by_kind()
        return max(sec, key=sec.get) if sec else "fit"

    def summary(self) -> str:
        sec = self.seconds_by_kind()
        total = sum(sec.values()) or 1.0
        return ", ".join(f"{LABEL[k]} {int(round(100 * v / total))}%" for k, v in sorted(sec.items(), key=lambda kv: -kv[1]))

    @classmethod
    def fit_only(cls, src_w: int, src_h: int, dur: float) -> "LayoutPlan":
        return cls([ShotLayout("fit", 0.0, max(0.1, dur), None, "tidak ada wajah")], "", src_w, src_h, dur=dur)

    # ---- penyusunan layer
    def _cam_window(self, cam: Tuple[float, float, float]) -> Tuple[float, float]:
        cw, ch = self.cam_size
        fx, fy, _ = cam
        x = float(np.clip(fx - cw / 2.0, 0, self.src_w - cw))
        y = float(np.clip(fy - CAM_HEAD_POS * ch, 0, self.src_h - ch))
        return x, y

    def _speaker_layer(self, i: int, trim: float) -> str:
        from app.core.ffmpeg_engine import FFmpegEngine
        single = FFmpegEngine.add_bottom_trim(self.speaker_filter, trim) if self.speaker_filter else \
            f"crop='min(iw,ih*9/16)':'min(ih,iw*16/9)'"
        return f"[in{i}]{single},scale={OUT_W}:{OUT_H}:flags=lanczos,setsar=1[out{i}]"

    def _split_layer(self, i: int, trim: float, still: bool) -> str:
        from app.core.split_layout import _window
        lay = self.split.static() if still else self.split
        pre = ""
        if trim > 0:
            k = 1.0 - max(0.0, min(40.0, trim)) / 100.0
            pre = f"crop=iw:trunc(ih*{k:.4f}/2)*2:0:0,"
        top = _window(lay.cw, lay.ch, lay.top_x, lay.top_y)
        bot = _window(lay.cw, lay.ch, lay.bot_x, lay.bot_y)
        return (f"[in{i}]{pre}split=2[sa{i}][sb{i}];[sa{i}]{top}[st{i}];[sb{i}]{bot}[sm{i}];"
                f"[st{i}][sm{i}]vstack=inputs=2[out{i}]")

    def _stream_layer(self, i: int, still: bool) -> str:
        cw, ch = self.cam_size
        segs = [s for s in self.segments if s.kind == "stream" and s.cam]
        if still:
            segs = segs[:1]
        pts_x = [(s.t0, self._cam_window(s.cam)[0]) for s in segs]
        pts_y = [(s.t0, self._cam_window(s.cam)[1]) for s in segs]
        if len(pts_x) > 1:                      # nilai pertama berlaku sejak awal klip
            pts_x[0], pts_y[0] = (0.0, pts_x[0][1]), (0.0, pts_y[0][1])
        x, y = _quote(_step_expr(pts_x)), _quote(_step_expr(pts_y))
        return (f"[in{i}]split=3[g1{i}][g2{i}][c{i}];"
                f"[g1{i}]scale={OUT_W}:{GAME_H}:force_original_aspect_ratio=increase,crop={OUT_W}:{GAME_H},"
                f"boxblur=28:2,eq=brightness=-0.12[gb{i}];"
                f"[g2{i}]scale={OUT_W}:{GAME_H}:force_original_aspect_ratio=decrease,setsar=1[gf{i}];"
                f"[gb{i}][gf{i}]overlay=(W-w)/2:(H-h)/2[game{i}];"
                f"[c{i}]crop=w={cw}:h={ch}:x={x}:y={y},scale={OUT_W}:{CAM_H}:flags=lanczos,setsar=1[cam{i}];"
                f"[game{i}][cam{i}]vstack=inputs=2[out{i}]")

    @staticmethod
    def _fit_layer(i: int) -> str:
        return (f"[in{i}]split=2[fa{i}][fb{i}];"
                f"[fa{i}]scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=increase,crop={OUT_W}:{OUT_H},"
                f"boxblur=30:2,eq=brightness=-0.12[fbg{i}];"
                f"[fb{i}]scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=decrease,setsar=1[ffg{i}];"
                f"[fbg{i}][ffg{i}]overlay=(W-w)/2:(H-h)/2[out{i}]")

    def _kind(self, seg: ShotLayout) -> str:
        return "speaker" if (seg.kind == "split" and self.split is None) else seg.kind

    def build(self, trim: float = 0.0, still: bool = False) -> str:
        """Filtergraph `-vf` (satu input, satu output) 1080x1920.
        `trim` = % bawah sumber dibuang untuk menyembunyikan subtitle tertanam; hanya dipakai di layer speaker/split
        (konten layar/game & facecam tidak dipotong). `still` = versi statis dari layout dominan (untuk thumbnail)."""
        sec: Dict[str, float] = {}
        for s in self.segments:
            sec[self._kind(s)] = sec.get(self._kind(s), 0.0) + s.seconds
        kinds = [k for k in KINDS if sec.get(k, 0) > 0] or ["fit"]
        if still:
            kinds = [max(kinds, key=lambda k: sec.get(k, 0))]
        layers = []
        for i, k in enumerate(kinds):
            if k == "speaker":
                layers.append(self._speaker_layer(i, trim))
            elif k == "split":
                layers.append(self._split_layer(i, trim, still))
            elif k == "stream":
                layers.append(self._stream_layer(i, still))
            else:
                layers.append(self._fit_layer(i))
        n = len(layers)
        if n == 1:
            return ";".join(["null[in0]", layers[0], "[out0]null"])
        parts = ["split=%d" % n + "".join(f"[in{i}]" for i in range(n))] + layers
        base = max(range(n), key=lambda i: sec.get(kinds[i], 0))
        cur = f"out{base}"
        others = [i for i in range(n) if i != base]
        for j, i in enumerate(others):
            wins = [s for s in self.segments if self._kind(s) == kinds[i]]
            enable = "+".join(f"between(t,{s.t0:.3f},{s.t1:.3f})" for s in wins) or "0"
            last = j == len(others) - 1
            parts.append(f"[{cur}][out{i}]overlay=enable='{enable}'" + ("" if last else f"[o{j}]"))
            cur = f"o{j}"
        return ";".join(parts)


# ----------------------------------------------------------------------------------------------- perencanaan
def plan_auto_layout(present: np.ndarray, cx: np.ndarray, cy: Optional[np.ndarray], fw: np.ndarray, fh: np.ndarray,
                     act: Optional[np.ndarray], shot_of: np.ndarray, cuts: Sequence[float], fps: float, W0: int, H0: int,
                     dur: float, speaker_filter: str, split=None, prefer_split: bool = False) -> LayoutPlan:
    shots = classify_shots(present, cx, cy, fh, act, shot_of, cuts, W0, H0, dur)
    if not shots:
        return LayoutPlan.fit_only(W0, H0, dur)

    # split-screen (opsional): bagian speaker yang jatuh di dalam interval split dipecah menjadi segmen split
    if prefer_split and split is not None and getattr(split, "intervals", None):
        pieces: List[ShotLayout] = []
        for s in shots:
            if s.kind != "speaker":
                pieces.append(s)
                continue
            cursor = s.t0
            for a, b in split.intervals:
                lo, hi = max(a, s.t0), min(b, s.t1)
                if hi - lo <= 0.05:
                    continue
                if lo - cursor > 0.05:
                    pieces.append(ShotLayout("speaker", cursor, lo, None, s.reason))
                pieces.append(ShotLayout("split", lo, hi, None, "dua orang"))
                cursor = hi
            if s.t1 - cursor > 0.05:
                pieces.append(ShotLayout("speaker", cursor, s.t1, None, s.reason))
        shots = pieces

    segs = smooth_segments(shots)
    cam_h = [s.cam[2] for s in segs if s.kind == "stream" and s.cam]
    cam_size = (0, 0)
    if cam_h:
        ch = float(np.clip(float(np.median(cam_h)) / CAM_FACE_FRAC, 0.12 * H0, 0.46 * H0))
        cw = ch * CAM_ASPECT
        if cw > 0.6 * W0:
            cw, ch = 0.6 * W0, 0.6 * W0 / CAM_ASPECT
        cam_size = (even(cw), even(ch))
    # segmen stream hasil penggabungan tanpa data kamera -> jadikan fit
    for s in segs:
        if s.kind == "stream" and not s.cam:
            s.kind = "fit"
    return LayoutPlan(segs, speaker_filter, W0, H0, cam_size, split if prefer_split else None, dur)
