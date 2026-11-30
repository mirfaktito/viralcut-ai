"""Pelacak pembicara aktif untuk crop 9:16 (v1.11.0).

Alur untuk satu klip (semua lokal, tanpa API):
  1. FFmpeg membaca klip pada 8 fps (ukuran kecil) lewat pipa; di proses yang sama FFmpeg juga mencatat waktu persis
     pergantian kamera (cut) pada frame rate penuh.
  2. Wajah dideteksi (DNN OpenCV / Haar) dan dilacak antar-frame menjadi "track" per orang.
  3. Gerak MULUT tiap track diukur (selisih frame pada area mulut, dikurangi gerak area mata/dahi supaya gerak kepala
     tidak dihitung sebagai bicara). Hanya dihitung saat transkrip menandakan ada suara.
  4. Pembicara dipilih dengan histeresis (tidak bolak-balik): perlu menang jelas dan cukup lama, dan ada waktu tahan
     minimum. Karena offline, perpindahan dimulai sedikit SEBELUM orang itu mulai bicara.
  5. Jalur kamera: bingkai 9:16 bergeser halus ke pembicara (atau melompat langsung di cut kamera), lalu dipadatkan
     menjadi satu ekspresi filter `crop` FFmpeg.
Bila gagal di mana pun, pemanggil (FFmpegEngine) kembali ke face tracking lama / crop tengah.
"""
import itertools
import json
import math
import re
import subprocess
import sys
import threading
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import cv2
import numpy as np

from app.core.layout_plan import LayoutPlan, plan_auto_layout
from app.core.split_layout import SplitLayout, build_split_filter, plan_split_layout
from app.core.camera_path import (build_crop_filter, build_keyframes, even, merge_close_cuts, spring_smooth,
                                  static_crop_filter)
from app.core.face_detect import Face, get_detector, iou
from app.core.video_inspector import VideoInspector
from app.utils.logger import logger
from app.utils.path_manager import get_ffmpeg

ANALYSIS_FPS = 8.0              # frame per detik yang dianalisis
DETECT_EVERY = 3                # deteksi wajah tiap N sampel (di antaranya posisi dipegang track)
DETECT_EVERY_SOLO = 6           # bila hanya ada satu wajah yang stabil, cukup lebih jarang
ANALYSIS_WIDTH = 960
PATIENCE_SECONDS = 1.5          # track tetap dianggap ada sekian detik setelah terakhir terdeteksi
MIN_FACE_FRAC = 0.05            # abaikan wajah lebih kecil dari 5% tinggi frame (orang di latar)
SCENE_THRESHOLD = 0.30          # skor perubahan adegan FFmpeg untuk menandai cut
THUMB_CUT_MAD = 24.0            # selisih rata-rata thumbnail (0-255) antar-sampel yang dianggap cut (untuk reset track)
SMOOTH_SAMPLES = 5              # jendela penghalus aktivitas (5 sampel = 0,6 detik)
NOISE_FLOOR = 0.25              # derau selisih frame (tingkat abu-abu) yang dikurangkan
UPPER_WEIGHT = 0.3              # bobot pengurangan sisa gerak area mata/dahi (kedip, alis)
PATH_DT = 1.0 / 30.0
SPRING_TIME = 0.12              # makin kecil = geseran makin cepat
DEADZONE_FRAC = 0.05            # pembicara boleh bergoyang sejauh 5% lebar bingkai tanpa menggeser kamera
STILL_WINDOW = 6.0              # thumbnail diambil dari ±6 detik pertama klip

SENSITIVITY = {
    # thr_min  = ambang gerak mulut minimum (tingkat abu-abu), thr_rel = kelipatan derau dasar klip ini,
    # dom      = pembicara harus sekian kali lebih aktif dari wajah terdekat berikutnya,
    # ratio    = berapa kali lebih aktif dari pembicara saat ini agar kamera pindah, dwell = lama menang berturut-turut (detik)
    "rendah": {"thr_min": 1.0, "thr_rel": 2.5, "dom": 1.5, "ratio": 1.7, "dwell": 0.8},
    "normal": {"thr_min": 0.6, "thr_rel": 1.6, "dom": 1.25, "ratio": 1.4, "dwell": 0.6},
    "tinggi": {"thr_min": 0.35, "thr_rel": 1.2, "dom": 1.1, "ratio": 1.2, "dwell": 0.4},
}


class AnalysisCancelled(Exception):
    pass


class TrackerUnavailable(Exception):
    """Detektor wajah / FFmpeg tidak tersedia."""


@dataclass
class TrackerParams:
    thr_min: float = 0.6
    thr_rel: float = 1.6
    dom: float = 1.25
    ratio: float = 1.4
    dwell_s: float = 0.6
    hold_s: float = 1.6
    lead_s: float = 0.25
    style: str = "smooth"        # smooth (geser halus) | cut (lompat langsung)
    group: bool = True           # bingkai dua pembicara sekaligus bila muat (percakapan cepat bolak-balik)
    use_audio: bool = True       # korelasi suara<->mulut + deteksi suara dari audio bila tak ada transkrip
    split: bool = False          # split-screen: dua orang ditumpuk atas-bawah (crop_mode == "split")
    auto: bool = False           # layout otomatis per shot (crop_mode == "auto"): pembicara / stream+facecam / tampil utuh
    auto_split: bool = False     # pada mode auto, dua orang berjauhan memakai split-screen

    @classmethod
    def from_settings(cls, settings: Optional[dict]) -> "TrackerParams":
        settings = settings or {}
        prof = SENSITIVITY.get(str(settings.get("speaker_sensitivity", "normal")).lower(), SENSITIVITY["normal"])
        try:
            hold = float(settings.get("speaker_min_hold", 1.6))
        except (TypeError, ValueError):
            hold = 1.6
        style = "cut" if str(settings.get("speaker_pan_style", "smooth")).lower() == "cut" else "smooth"
        return cls(thr_min=prof["thr_min"], thr_rel=prof["thr_rel"], dom=prof["dom"], ratio=prof["ratio"], dwell_s=prof["dwell"],
                   hold_s=max(0.5, min(10.0, hold)), style=style,
                   group=bool(settings.get("speaker_group_frame", True)),
                   use_audio=bool(settings.get("speaker_use_audio", True)),
                   split=str(settings.get("crop_mode", "speaker")).lower() == "split",
                   auto=str(settings.get("crop_mode", "speaker")).lower() == "auto",
                   auto_split=bool(settings.get("auto_prefer_split", False)))


@dataclass
class SpeakerPlan:
    mode: str                                   # speaker | static | center
    src_w: int
    src_h: int
    crop_w: int
    crop_h: int
    keyframes: List[Tuple[float, float]] = field(default_factory=list)
    still_x: float = 0.0
    segments: List[dict] = field(default_factory=list)
    cuts: List[float] = field(default_factory=list)
    detector: str = ""
    faces_seen: int = 0
    switches: int = 0
    note: str = ""
    debug: Optional[dict] = None
    av_sync: bool = False
    grouped_frac: float = 0.0
    split: Optional[SplitLayout] = None
    layout: Optional[LayoutPlan] = None

    def _single_filter(self) -> str:
        if self.mode == "center" or not self.keyframes:
            return center_crop_filter(self.src_w, self.src_h)
        return build_crop_filter(self.crop_w, self.crop_h, self.keyframes)

    def video_filter(self) -> str:
        if self.layout is not None:
            return self.layout.build(0.0)
        if self.split is not None:
            return build_split_filter(self.split, self._single_filter())
        return self._single_filter()

    def still_filter(self) -> str:
        if self.layout is not None:
            return self.layout.build(0.0, still=True)
        if self.split is not None:                 # thumbnail: susunan split pada posisi awal
            return build_split_filter(self.split.static(), None)
        if self.mode == "center" or not self.keyframes:
            return center_crop_filter(self.src_w, self.src_h)
        return static_crop_filter(self.crop_w, self.crop_h, self.still_x)

    def x_at(self, t: float) -> float:
        if not self.keyframes:
            return max(0.0, (self.src_w - self.crop_w) / 2.0)
        ts = [k[0] for k in self.keyframes]
        xs = [k[1] for k in self.keyframes]
        return float(np.interp(t, ts, xs))

    def summary(self) -> str:
        if self.layout is not None:
            extra = "" if self.mode == "center" else f" | {self.faces_seen} wajah, {self.switches} pergantian pembicara"
            return f"layout otomatis: {self.layout.summary()}{extra}"
        if self.mode == "center":
            return f"crop tengah ({self.note})" if self.note else "crop tengah"
        return (f"{self.faces_seen} wajah, {self.switches} pergantian pembicara, {len(self.cuts)} cut kamera, "
                f"{len(self.keyframes)} keyframe, detektor {self.detector}"
                + (", sinkron suara" if self.av_sync else "")
                + (f", {int(100 * self.grouped_frac)}% dibingkai berdua" if self.grouped_frac >= 0.05 else "")
                + (f", split-screen {self.split.coverage:.1f} dtk" if self.split is not None else ""))


def center_crop_filter(src_w: int, src_h: int) -> str:
    return "crop='min(iw,ih*9/16)':'min(ih,iw*16/9)'"


# ------------------------------------------------------------------------------------------------------ transkrip
def speech_intervals(transcript_json_path: Optional[str], start: float, end: float,
                     pad: float = 0.2, gap: float = 0.7) -> Optional[List[Tuple[float, float]]]:
    """Interval (detik, relatif awal klip) saat ada suara, dari timestamp kata. None = tidak ada data (jangan menyaring)."""
    if not transcript_json_path or not Path(transcript_json_path).exists():
        return None
    try:
        data = json.loads(Path(transcript_json_path).read_text(encoding="utf-8"))
    except Exception:
        return None
    spans: List[Tuple[float, float]] = []
    for seg in data.get("segments", []):
        try:
            s0, s1 = float(seg.get("start", 0)), float(seg.get("end", 0))
        except (TypeError, ValueError):
            continue
        if s1 < start - 1.0 or s0 > end + 1.0:
            continue
        words = seg.get("words") or []
        if words:
            for w in words:
                try:
                    spans.append((float(w["start"]), float(w["end"])))
                except (KeyError, TypeError, ValueError):
                    continue
        else:
            spans.append((s0, s1))
    rel = sorted((max(0.0, a - start), min(end - start, b - start)) for a, b in spans if b > start and a < end)
    if not rel:
        return None
    merged: List[List[float]] = []
    for a, b in rel:
        if merged and a - merged[-1][1] <= gap:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(max(0.0, a - pad), b + pad) for a, b in merged]


def _speech_mask(intervals: Optional[List[Tuple[float, float]]], n: int, fps: float) -> np.ndarray:
    mask = np.ones(n, dtype=bool)
    if intervals is None:
        return mask
    mask[:] = False
    for a, b in intervals:
        i0 = max(0, int(math.floor((a - 0.15) * fps)))
        i1 = min(n, int(math.ceil((b + 0.15) * fps)) + 1)
        if i1 > i0:
            mask[i0:i1] = True
    return mask


# -------------------------------------------------------------------------------------------------- aliran frame
class _FrameStream:
    """Membaca klip lewat FFmpeg: frame BGR kecil pada `fps`, plus daftar waktu cut (frame rate penuh)."""

    def __init__(self, video: str, start: float, dur: float, fps: float, aw: int, ah: int,
                 scene_threshold: float = SCENE_THRESHOLD, want_cuts: bool = True):
        self.video, self.start, self.dur, self.fps, self.aw, self.ah = video, start, dur, fps, aw, ah
        self.want_cuts = want_cuts
        self.scene_threshold = scene_threshold
        self.cuts: List[float] = []
        self.stderr_tail: deque = deque(maxlen=12)
        self._proc = None
        self._thread = None

    def _command(self) -> List[str]:
        if self.want_cuts:
            graph = (f"[0:v:0]split=2[a][b];"
                     f"[a]fps={self.fps},scale={self.aw}:{self.ah}:flags=bilinear[o1];"
                     f"[b]scale=160:-2:flags=bilinear,select='gt(scene,{self.scene_threshold})',showinfo[o2]")
            tail = ["-map", "[o1]", "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1", "-map", "[o2]", "-f", "null", "-"]
        else:
            graph = f"[0:v:0]fps={self.fps},scale={self.aw}:{self.ah}:flags=bilinear[o1]"
            tail = ["-map", "[o1]", "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"]
        return [get_ffmpeg(), "-hide_banner", "-nostats", "-loglevel", "info",
                "-ss", f"{self.start:.3f}", "-t", f"{self.dur:.3f}", "-i", str(Path(self.video).resolve()),
                "-an", "-sn", "-filter_complex", graph, *tail]

    def _drain_stderr(self):
        stream = self._proc.stderr
        for raw in iter(stream.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip()
            if "showinfo" in line and "pts_time:" in line:
                m = re.search(r"pts_time:\s*(-?[0-9]+(?:\.[0-9]+)?)", line)
                if m:
                    self.cuts.append(float(m.group(1)))
            elif line:
                self.stderr_tail.append(line)

    def __iter__(self):
        kwargs = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        frame_bytes = self.aw * self.ah * 3
        self._proc = subprocess.Popen(self._command(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      bufsize=frame_bytes * 4, **kwargs)
        self._thread = threading.Thread(target=self._drain_stderr, daemon=True)
        self._thread.start()
        try:
            while True:
                buf = self._read_exact(frame_bytes)
                if buf is None:
                    break
                yield np.frombuffer(buf, dtype=np.uint8).reshape(self.ah, self.aw, 3)
            try:                                   # EOF normal: biarkan FFmpeg selesai agar daftar cut lengkap
                self._proc.wait(timeout=120)
            except Exception:
                pass
        finally:
            self.close()

    def _read_exact(self, n: int) -> Optional[bytes]:
        chunks, got = [], 0
        while got < n:
            chunk = self._proc.stdout.read(n - got)
            if not chunk:
                return None
            chunks.append(chunk)
            got += len(chunk)
        return b"".join(chunks)

    def close(self):
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass
        for pipe in (proc.stdout, proc.stderr):
            try:
                pipe.close()
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._proc = None


# --------------------------------------------------------------------------------------------------------- track
class _Track:
    def __init__(self, tid: int, f: Face, i: int):
        self.id = tid
        self.cx, self.cy, self.w, self.h = f.cx, f.cy, f.w, f.h
        self.last = i
        self.hits = 1
        self.m: Dict[int, float] = {}      # sampel -> rata-rata selisih area mulut
        self.u: Dict[int, float] = {}      # sampel -> rata-rata selisih area mata/dahi
        self.pos: Dict[int, Tuple[float, float, float, float]] = {}   # sampel -> (cx, cy, tinggi, lebar wajah)

    @property
    def box(self) -> Tuple[float, float, float, float]:
        return (self.cx - self.w / 2, self.cy - self.h / 2, self.w, self.h)

    def update(self, f: Face, i: int, alpha: float = 0.4):
        self.cx += alpha * (f.cx - self.cx)
        self.cy += alpha * (f.cy - self.cy)
        self.w += alpha * (f.w - self.w)
        self.h += alpha * (f.h - self.h)
        self.last = i
        self.hits += 1


def _associate(tracks: List[_Track], faces: List[Face], i: int, counter, all_tracks: List[_Track]) -> None:
    cands = []
    for ti, t in enumerate(tracks):
        for fi, f in enumerate(faces):
            ov = iou(t.box, (f.x, f.y, f.w, f.h))
            dist = math.hypot(t.cx - f.cx, t.cy - f.cy) / max(t.w, f.w, 1.0)
            if ov > 0.1 or dist < 0.7:
                cands.append((dist - ov, ti, fi))
    cands.sort()
    used_t, used_f = set(), set()
    for _, ti, fi in cands:
        if ti in used_t or fi in used_f:
            continue
        tracks[ti].update(faces[fi], i)
        used_t.add(ti)
        used_f.add(fi)
    for fi, f in enumerate(faces):
        if fi not in used_f:
            t = _Track(next(counter), f, i)
            tracks.append(t)
            all_tracks.append(t)


_hann_cache: Dict[Tuple[int, int], np.ndarray] = {}


def _mouth_activity(prev: np.ndarray, cur: np.ndarray, box, layout, W: int, H: int) -> Optional[Tuple[float, float]]:
    """(gerak area mulut, gerak area mata/dahi) setelah menghilangkan pergeseran kepala secara keseluruhan.

    Pergeseran (translasi) seluruh wajah diperkirakan dengan phase correlation lalu frame sebelumnya digeser mengikutinya,
    sehingga mengangguk/menoleh pelan tidak terhitung sebagai bicara - yang tersisa adalah perubahan bentuk (bibir/rahang)."""
    x, y, w, h = box
    px0, px1 = int(max(0, x - 0.15 * w)), int(min(W, x + 1.15 * w))
    py0, py1 = int(max(0, y - 0.10 * h)), int(min(H, y + 1.10 * h))
    pw, ph = px1 - px0, py1 - py0
    if pw < 16 or ph < 16:
        return None
    a, b = prev[py0:py1, px0:px1], cur[py0:py1, px0:px1]
    dx = dy = 0.0
    try:
        win = _hann_cache.get((pw, ph))
        if win is None:
            win = cv2.createHanningWindow((pw, ph), cv2.CV_32F)
            _hann_cache[(pw, ph)] = win
        (dx, dy), _resp = cv2.phaseCorrelate(a.astype(np.float32), b.astype(np.float32), win)
    except cv2.error:
        dx = dy = 0.0
    lim = 0.10 * w + 1.0                                   # geseran wajar antar-sampel saja
    dx, dy = max(-lim, min(lim, dx)), max(-lim, min(lim, dy))
    aligned = cv2.warpAffine(a, np.float32([[1, 0, dx], [0, 1, dy]]), (pw, ph), flags=cv2.INTER_LINEAR,
                             borderMode=cv2.BORDER_REPLICATE)
    diff = cv2.absdiff(b, aligned)
    out = []
    for frac in (layout.mouth, layout.upper):
        x0, x1 = int(x + frac[0] * w) - px0, int(x + frac[1] * w) - px0
        y0, y1 = int(y + frac[2] * h) - py0, int(y + frac[3] * h) - py0
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(pw, x1), min(ph, y1)
        if x1 - x0 < 3 or y1 - y0 < 3:
            return None
        out.append(float(diff[y0:y1, x0:x1].mean()))
    return out[0], out[1]



def _movavg(values: np.ndarray, mask: np.ndarray, win: int) -> np.ndarray:
    kernel = np.ones(win)
    num = np.convolve(values * mask, kernel, mode="same")
    den = np.convolve(mask.astype(float), kernel, mode="same")
    return np.where(den > 0, num / np.maximum(den, 1e-9), 0.0)


def _fill_gaps(values: np.ndarray, shot_of: np.ndarray, fallback: float) -> np.ndarray:
    """Isi NaN: maju (tahan posisi terakhir) lalu mundur dalam shot yang sama; shot kosong memakai posisi shot sebelumnya."""
    out = values.copy()
    n = len(out)
    last = fallback
    shot_starts = [0] + [i for i in range(1, n) if shot_of[i] != shot_of[i - 1]] + [n]
    for a, b in zip(shot_starts[:-1], shot_starts[1:]):
        seg = out[a:b]
        valid = np.where(~np.isnan(seg))[0]
        if len(valid) == 0:
            seg[:] = last
        else:
            first = valid[0]
            seg[:first] = seg[first]
            cur = seg[first]
            for k in range(first, len(seg)):
                if np.isnan(seg[k]):
                    seg[k] = cur
                else:
                    cur = seg[k]
        last = seg[-1]
        out[a:b] = seg
    return out


# ------------------------------------------------------------------------------------- audio & logika keputusan (v1.12.0)
AV_GAIN = 1.5                   # seberapa besar korelasi suara<->mulut menaikkan skor sebuah wajah
AV_WINDOW_S = 2.5               # jendela geser (detik) untuk korelasi
AV_MIN_COUNT_FRAC = 0.5         # minimal sekian bagian jendela harus punya data gerak mulut
GROUP_RECENT_S = 5.0            # lawan bicara yang baru bicara <= sekian detik lalu ikut dibingkai bila muat
GROUP_FIT_FRAC = 0.90           # dua wajah dianggap muat bila rentangnya <= 90% lebar bingkai
GROUP_MARGIN_FRAC = 0.05        # ruang aman di sisi kiri/kanan (bagian lebar bingkai)
PENDING_GAP_S = 0.3             # celah maksimum antar-sampel "calon pembicara baru" agar tetap dihitung berturut-turut
VOICE_VAD_THRESHOLD = 0.2       # ambang envelope suara (0-1, dinormalisasi persentil 95) bila tak ada transkrip


def audio_envelope(video: str, start: float, dur: float, fps: float, n: Optional[int] = None) -> Optional[np.ndarray]:
    """Envelope energi suara (0..1) per sampel analisis. None bila klip tanpa audio / gagal dibaca."""
    cmd = [get_ffmpeg(), "-hide_banner", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
           "-i", str(Path(video).resolve()), "-vn", "-sn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"]
    kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=max(60.0, dur * 3), **kwargs)
    except Exception:
        return None
    if res.returncode != 0 or len(res.stdout) < 3200:
        return None
    a = np.frombuffer(res.stdout[: len(res.stdout) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
    hop = 8000.0 / fps
    m = int(len(a) // hop)
    if m < 2:
        return None
    starts = (np.arange(m) * hop).astype(int)
    bounds = np.append(starts, len(a))
    rms = np.sqrt(np.add.reduceat(a * a, starts) / np.maximum(np.diff(bounds), 1))
    p95 = float(np.percentile(rms, 95))
    if p95 < 1e-4:
        return None
    env = np.clip(rms / p95, 0.0, 1.0)
    if n is not None:
        env = env[:n] if len(env) >= n else np.concatenate([env, np.zeros(n - len(env))])
    return env


def speech_from_voice(voice: np.ndarray, fps: float) -> np.ndarray:
    """Deteksi suara sederhana dari envelope (dipakai bila tidak ada transkrip)."""
    k = max(1, int(round(0.4 * fps)))
    return np.convolve((voice > VOICE_VAD_THRESHOLD).astype(float), np.ones(k), mode="same") > 0


def av_sync(act: np.ndarray, has_act: np.ndarray, voice: Optional[np.ndarray], fps: float,
            win_s: float = AV_WINDOW_S) -> np.ndarray:
    """Korelasi Pearson (0..1) antara gerak mulut tiap track dan envelope suara dalam jendela geser.

    Pembicara sebenarnya = wajah yang gerak mulutnya NAIK-TURUN bersama suara; pendengar yang mengangguk/tertawa tidak
    berkorelasi. Ini membedakan orang yang aktif bergerak dari orang yang benar-benar bicara."""
    T, n = act.shape
    out = np.zeros((T, n))
    if voice is None or n < 8:
        return out
    w = max(6, int(round(win_s * fps)))
    ker = np.ones(w)
    v = voice[:n].astype(float)
    need = w * AV_MIN_COUNT_FRAC
    for k in range(T):
        m = has_act[k].astype(float)
        c = np.convolve(m, ker, mode="same")
        if not np.any(c >= need):
            continue
        a = act[k]
        sa, sv = np.convolve(a * m, ker, mode="same"), np.convolve(v * m, ker, mode="same")
        saa, svv = np.convolve(a * a * m, ker, mode="same"), np.convolve(v * v * m, ker, mode="same")
        sav = np.convolve(a * v * m, ker, mode="same")
        cs = np.maximum(c, 1.0)
        cov = sav - sa * sv / cs
        va, vv = saa - sa * sa / cs, svv - sv * sv / cs
        ok = (c >= need) & (va > 1e-6) & (vv > 1e-6)
        corr = np.where(ok, cov / np.sqrt(np.maximum(va, 1e-9) * np.maximum(vv, 1e-9)), 0.0)
        out[k] = np.clip(np.nan_to_num(corr), 0.0, 1.0)
    return out


@dataclass
class Series:
    """Data per-track hasil pemindaian video (koordinat SUMBER). Memisahkan pemindaian dari keputusan agar logika
    pemilihan pembicara bisa diuji dengan data sintetis."""
    fps: float
    n: int
    present: np.ndarray            # (T, n) bool  wajah ada
    has_act: np.ndarray            # (T, n) bool  gerak mulut terukur
    cx: np.ndarray                 # (T, n) pusat x wajah
    fw: np.ndarray                 # (T, n) lebar wajah
    fh: np.ndarray                 # (T, n) tinggi wajah
    act: np.ndarray                # (T, n) aktivitas mulut mentah (derau sudah dikurangi)
    speech: np.ndarray             # (n,) bool  ada suara
    gated: bool                    # True bila `speech` berasal dari data nyata (transkrip/audio)
    voice: Optional[np.ndarray]    # (n,) envelope suara 0..1 atau None
    shot_of: np.ndarray            # (n,) int  nomor shot per sampel
    cuts: List[float]
    ids: List[int]
    cy: Optional[np.ndarray] = None  # (T, n) pusat y wajah (dipakai mode split-screen)


def plan_from_series(base: "SpeakerPlan", s: Series, params: "TrackerParams", W0: int, dur: float,
                     pos_debug: Optional[List[dict]] = None, keep_debug: bool = False) -> "SpeakerPlan":
    n, fps = s.n, s.fps
    T = s.present.shape[0]
    crop_w = base.crop_w
    present, has_act, cx = s.present, s.has_act, s.cx
    smooth = np.vstack([_movavg(s.act[k], has_act[k], SMOOTH_SAMPLES) for k in range(T)])

    # ---- skor = gerak mulut x (1 + gain * korelasi dengan suara)
    sync = av_sync(s.act, has_act, s.voice, fps) if (params.use_audio and s.voice is not None) else np.zeros((T, n))
    score = smooth * (1.0 + AV_GAIN * sync)

    # ---- ambang adaptif: derau dasar = aktivitas saat tidak ada yang bicara (atau persentil bawah bila tak ada jeda)
    quiet = has_act & ~s.speech[None, :]
    if s.gated and quiet.sum() >= 8:
        baseline = float(np.percentile(smooth[quiet], 50))
    elif has_act.any():
        baseline = float(np.percentile(smooth[has_act], 25))
    else:
        baseline = 0.0
    thr = max(params.thr_min, params.thr_rel * baseline)

    # ---- pemimpin per sampel
    leader: List[Optional[int]] = [None] * n
    for i in range(n):
        alive = [k for k in range(T) if present[k, i]]
        if not alive or not s.speech[i]:
            continue
        if len(alive) == 1:
            leader[i] = alive[0]
            continue
        ranked = sorted(alive, key=lambda k: score[k, i], reverse=True)
        top, second = ranked[0], ranked[1]
        if smooth[top, i] >= thr and score[top, i] >= params.dom * score[second, i]:
            leader[i] = top

    # ---- histeresis (calon pembicara harus menang BERTURUT-TURUT; celah > PENDING_GAP_S membatalkan)
    dwell_n = max(1, int(round(params.dwell_s * fps)))
    hold_n = max(1, int(round(params.hold_s * fps)))
    gap_n = max(1, int(round(PENDING_GAP_S * fps)))
    chosen: List[Optional[int]] = [None] * n
    shot_of_h = s.shot_of
    cur: Optional[int] = None
    last_sw, pend, pend_n, pend_start, pend_last = -10 ** 9, None, 0, 0, -10 ** 9
    for i in range(n):
        lead = leader[i]
        if cur is not None and (not present[cur, i] or (i > 0 and shot_of_h[i] != shot_of_h[i - 1])):
            cur, pend, pend_n = None, None, 0               # wajah hilang atau kamera berganti: putuskan ulang
        if cur is None:
            if lead is not None:
                window = [x for x in leader[i:i + hold_n] if x is not None and present[x, i]]
                cur = max(set(window), key=window.count) if window else lead
                last_sw = i
                pend, pend_n = None, 0
        elif lead is not None and lead != cur:
            if pend == lead and i - pend_last <= gap_n:
                pend_n += 1
            else:
                pend, pend_n, pend_start = lead, 1, i
            pend_last = i
            if (pend_n >= dwell_n and i - last_sw >= hold_n
                    and score[lead, i] >= params.ratio * max(score[cur, i], 0.3)):
                j0 = max(pend_start, last_sw + hold_n)
                for j in range(j0, i):
                    chosen[j] = lead
                cur, last_sw, pend, pend_n = lead, j0, None, 0
        elif lead == cur:
            pend, pend_n = None, 0
        elif pend is not None and i - pend_last > gap_n:      # lead None: calon lama kedaluwarsa
            pend, pend_n = None, 0
        chosen[i] = cur

    # ---- target x per sampel (koordinat sumber)
    shot_of = s.shot_of
    target_cx = np.full(n, np.nan)
    recent: Dict[int, int] = {}                               # track -> sampel terakhir saat ia terpilih
    rapid_n = int(round(GROUP_RECENT_S * fps))
    margin = GROUP_MARGIN_FRAC * crop_w
    grouped = 0
    for i in range(n):
        c = chosen[i]
        if c is None or not present[c, i]:
            continue
        recent[c] = i
        left = cx[c, i] - 0.575 * s.fw[c, i]
        right = cx[c, i] + 0.575 * s.fw[c, i]
        if params.group:
            joined = False
            for k, last in recent.items():
                if k == c or i - last > rapid_n or not present[k, i]:
                    continue
                l2, r2 = cx[k, i] - 0.575 * s.fw[k, i], cx[k, i] + 0.575 * s.fw[k, i]
                nl, nr = min(left, l2), max(right, r2)
                if (nr - nl) + 2 * margin <= GROUP_FIT_FRAC * crop_w:
                    left, right, joined = nl, nr, True
            if joined:
                grouped += 1
                target_cx[i] = (left + right) / 2.0
                continue
        target_cx[i] = cx[c, i]

    # shot tanpa pembicara terpilih: pakai wajah paling menonjol di shot itu (bukan posisi shot sebelumnya)
    n_shots = int(shot_of.max()) + 1 if n else 0
    for sh in range(n_shots):
        idxs = np.where(shot_of == sh)[0]
        if len(idxs) == 0 or not np.all(np.isnan(target_cx[idxs])):
            continue
        sizes = np.nansum(np.where(present[:, idxs], s.fh[:, idxs], 0.0), axis=1)
        if T == 0 or sizes.max() <= 0:
            continue
        prom = int(np.argmax(sizes))
        for i in idxs:
            if present[prom, i]:
                target_cx[i] = cx[prom, i]
    if np.all(np.isnan(target_cx)) and T:
        best = max(range(T), key=lambda k: int(present[k].sum()))
        for i in range(n):
            if present[best, i]:
                target_cx[i] = cx[best, i]
    target_cx = _fill_gaps(target_cx, shot_of, W0 / 2.0)

    chosen_ids = np.array([-1 if c is None else c for c in chosen])
    dz = DEADZONE_FRAC * crop_w
    tx = np.zeros(n)
    cur_x = target_cx[0]
    for i in range(n):
        c = target_cx[i]
        new_shot = i == 0 or shot_of[i] != shot_of[i - 1]
        switched = i > 0 and chosen_ids[i] != chosen_ids[i - 1] and chosen_ids[i] >= 0 and chosen_ids[i - 1] >= 0
        if new_shot or switched:
            cur_x = c
        elif c - cur_x > dz:
            cur_x = c - dz
        elif cur_x - c > dz:
            cur_x = c + dz
        tx[i] = cur_x

    # ---- mulai bergeser sedikit lebih awal (offline), tanpa melewati batas shot
    lead_n = int(round(params.lead_s * fps))
    led = tx.copy()
    first_of: Dict[int, int] = {}
    last_of: Dict[int, int] = {}
    for i in range(n):
        first_of.setdefault(int(shot_of[i]), i)
        last_of[int(shot_of[i])] = i
    if lead_n > 0:
        for i in range(n):
            led[i] = tx[min(i + lead_n, last_of[int(shot_of[i])])]

    # ---- jalur rapat 30 Hz -> penghalus -> keyframe
    cuts = s.cuts
    K = int(math.ceil(dur / PATH_DT)) + 1
    times = np.arange(K) * PATH_DT
    cut_dense = [min(K - 1, int(math.ceil(c / PATH_DT))) for c in cuts]
    shot_k = np.searchsorted(np.array(cut_dense), np.arange(K), side="right") if cut_dense else np.zeros(K, dtype=int)
    idx = np.zeros(K, dtype=int)
    for k in range(K):
        s_id = int(shot_k[k])
        lo = first_of.get(s_id, 0)
        hi = last_of.get(s_id, n - 1)
        idx[k] = max(lo, min(hi, int(round(times[k] * fps))))
    dense = np.clip(led[idx] - crop_w / 2.0, 0, W0 - crop_w)
    snaps = set(cut_dense) | {0}
    if params.style == "cut":
        for k in range(1, K):
            if abs(dense[k] - dense[k - 1]) > 0.2 * crop_w:
                snaps.add(k)
    smoothed = spring_smooth(list(dense), PATH_DT, SPRING_TIME, 6.0 * crop_w, snaps)
    bounds = [0] + cut_dense + [K]
    ranges = [(bounds[q], bounds[q + 1] - 1) for q in range(len(bounds) - 1) if bounds[q + 1] - 1 >= bounds[q]]
    kfs = build_keyframes(times, smoothed, ranges, cuts, eps=8.0)

    plan = base
    plan.keyframes = [(float(t), float(np.clip(x, 0, W0 - crop_w))) for t, x in kfs]
    plan.still_x = float(np.median(dense[times <= STILL_WINDOW])) if np.any(times <= STILL_WINDOW) else float(dense[0])
    runs = []
    for i in range(n):
        if not runs or runs[-1]["track"] != int(chosen_ids[i]):
            runs.append({"start": i / fps, "end": (i + 1) / fps, "track": int(chosen_ids[i]), "x": float(tx[i] - crop_w / 2)})
        else:
            runs[-1]["end"] = (i + 1) / fps
    plan.segments = runs
    plan.switches = max(0, sum(1 for a, b in zip(runs[:-1], runs[1:]) if a["track"] >= 0 and b["track"] >= 0
                               and a["track"] != b["track"]))
    if params.split or (params.auto and params.auto_split):
        plan.split = plan_split_layout(present, cx, s.cy, s.fw, s.fh, score, shot_of, cuts, fps, W0, base.src_h, dur,
                                       s.ids)
        if plan.split is None and params.split:
            plan.note = "split-screen: tidak ada shot dengan dua orang; memakai crop pembicara biasa"
    plan.av_sync = bool(params.use_audio and s.voice is not None)
    plan.grouped_frac = float(grouped) / max(1, int((chosen_ids >= 0).sum()))
    xs = [x for _, x in plan.keyframes]
    plan.mode = "static" if (max(xs) - min(xs) < 1.5) else "speaker"
    if params.auto:
        plan.layout = plan_auto_layout(present, cx, s.cy, s.fw, s.fh, s.act, shot_of, cuts, fps, W0, base.src_h, dur,
                                       plan._single_filter(), plan.split, params.auto_split)
    if keep_debug:
        plan.debug = {
            "fps": fps, "n": n,
            "tracks": [{"id": s.ids[k], "pos": (pos_debug[k] if pos_debug else {}), "act": smooth[k].tolist(),
                        "sync": sync[k].tolist(), "score": score[k].tolist()} for k in range(T)],
            "chosen": [int(c) for c in chosen_ids], "speech": s.speech.tolist(), "threshold": thr,
            "baseline": baseline, "ids": list(s.ids), "voice": None if s.voice is None else s.voice.tolist(),
        }
    return plan


# ------------------------------------------------------------------------------------------------------ analisis
def analyze_clip(video_path: str, start: float, end: float, transcript_json_path: Optional[str] = None,
                 settings: Optional[dict] = None, progress: Optional[Callable[[str], None]] = None,
                 cancel: Optional[Callable[[], bool]] = None, keep_debug: bool = False) -> SpeakerPlan:
    params = TrackerParams.from_settings(settings)
    info = VideoInspector.inspect(video_path)
    W0, H0 = int(info["width"]), int(info["height"])
    if W0 <= 0 or H0 <= 0:
        raise RuntimeError("Ukuran video tidak terbaca.")
    crop_h = even(H0)
    crop_w = even(H0 * 9 / 16)
    base = SpeakerPlan(mode="center", src_w=W0, src_h=H0, crop_w=crop_w, crop_h=crop_h)
    if W0 / H0 <= 9 / 16 + 0.01 or crop_w >= W0:
        base.note = "video sudah vertikal"
        return base

    detector = get_detector()
    if detector is None:
        raise TrackerUnavailable("Tidak ada detektor wajah (OpenCV 4.x/model DNN belum tersedia).")
    base.detector = detector.name

    dur = max(0.5, end - start)
    fps = ANALYSIS_FPS
    aw = min(ANALYSIS_WIDTH, W0) - (min(ANALYSIS_WIDTH, W0) % 2)
    ah = int(round(H0 * aw / W0 / 2.0)) * 2
    scale = W0 / float(aw)
    patience_n = max(2, int(round(PATIENCE_SECONDS * fps)))
    min_face_h = MIN_FACE_FRAC * ah
    layout = detector.layout

    stream = _FrameStream(video_path, start, dur, fps, aw, ah)
    counter = itertools.count(1)
    live: List[_Track] = []
    all_tracks: List[_Track] = []
    prev_gray = prev_thumb = None
    n = 0
    expected = max(1, int(dur * fps))
    try:
        for i, bgr in enumerate(stream):
            if cancel is not None and cancel():
                raise AnalysisCancelled()
            gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            thumb = cv2.resize(gray, (32, 18), interpolation=cv2.INTER_AREA).astype(np.int16)
            cut = prev_thumb is not None and float(np.abs(thumb - prev_thumb).mean()) > THUMB_CUT_MAD
            if cut:
                live = []
                prev_gray = None
            stride = DETECT_EVERY_SOLO if (len(live) == 1 and i > 24 and not cut) else DETECT_EVERY
            if cut or i % stride == 0:
                faces = [f for f in detector.detect(bgr) if f.h >= min_face_h]
                _associate(live, faces, i, counter, all_tracks)
            live = [t for t in live if i - t.last <= patience_n]
            gray_b = cv2.GaussianBlur(gray, (5, 5), 0)
            if prev_gray is not None:
                for t in live:
                    res = _mouth_activity(prev_gray, gray_b, t.box, layout, aw, ah)
                    if res is not None:
                        t.m[i], t.u[i] = res
            for t in live:
                t.pos[i] = (t.cx, t.cy, t.h, t.w)
            prev_gray, prev_thumb = gray_b, thumb
            n = i + 1
            if progress is not None and i % 16 == 0:
                progress(f"menganalisis pembicara {min(99, int(100 * n / expected))}%")
    finally:
        stream.close()
    if n == 0:
        tail = " | ".join(stream.stderr_tail)
        raise RuntimeError(f"FFmpeg tidak menghasilkan frame untuk dianalisis. {tail[-300:]}")

    cuts = merge_close_cuts([c for c in stream.cuts if 0.0 <= c <= dur], dur)
    base.cuts = cuts
    tracks = [t for t in all_tracks if t.hits >= 2 and t.pos]
    base.faces_seen = len(tracks)
    if not tracks:
        base.note = "tidak ada wajah terdeteksi"
        if params.auto:        # rekaman layar / slide / gameplay tanpa kamera: tampilkan utuh dengan latar blur
            base.layout = LayoutPlan.fit_only(W0, H0, dur)
        return base

    # ---- seri per track (koordinat sumber)
    T = len(tracks)
    present = np.zeros((T, n), dtype=bool)
    has_act = np.zeros((T, n), dtype=bool)
    cx = np.full((T, n), np.nan)
    fw = np.full((T, n), np.nan)
    fh = np.full((T, n), np.nan)
    cy = np.full((T, n), np.nan)
    act = np.zeros((T, n))
    for k, t in enumerate(tracks):
        for i, (px, py, ph, pw) in t.pos.items():
            if i < n:
                present[k, i] = True
                cx[k, i], fw[k, i], fh[k, i], cy[k, i] = px * scale, pw * scale, ph * scale, py * scale
        for i, mv in t.m.items():
            if i < n:
                has_act[k, i] = True
                act[k, i] = max(0.0, mv - UPPER_WEIGHT * t.u.get(i, 0.0) - NOISE_FLOOR)

    intervals = speech_intervals(transcript_json_path, start, end)
    gated = intervals is not None
    speech = _speech_mask(intervals, n, fps)
    voice = audio_envelope(video_path, start, dur, fps, n) if params.use_audio else None
    if not gated and voice is not None:                  # tanpa transkrip: deteksi suara dari audio itu sendiri
        vad = speech_from_voice(voice, fps)
        if vad.any():
            speech, gated = vad, True

    shot_of = np.zeros(n, dtype=int)
    for c in cuts:
        shot_of[int(math.ceil(c * fps - 1e-6)):] += 1
    series = Series(fps=fps, n=n, present=present, has_act=has_act, cx=cx, fw=fw, fh=fh, act=act, speech=speech,
                    gated=gated, voice=voice, shot_of=shot_of, cuts=cuts, ids=[t.id for t in tracks], cy=cy)
    pos_debug = [{int(i): v for i, v in t.pos.items()} for t in tracks] if keep_debug else None
    plan = plan_from_series(base, series, params, W0, dur, pos_debug, keep_debug)
    if keep_debug and plan.debug is not None:
        plan.debug.update({"aw": aw, "ah": ah, "scale": scale})
    return plan


def iter_analysis_frames(video_path: str, start: float, dur: float, aw: int, ah: int, fps: float = ANALYSIS_FPS):
    """Frame BGR kecil yang sama dengan yang dianalisis (dipakai alat debug)."""
    return _FrameStream(video_path, start, dur, fps, aw, ah, want_cuts=False)
