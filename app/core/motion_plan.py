"""Gerak otomatis untuk klip 9:16 (logika murni, tanpa Qt/FFmpeg): zoom punch-in + pergantian sudut.

Mengapa: video bicara yang kameranya diam terasa statis, penonton Shorts cepat menggeser. Editor manusia memecahnya dengan
  1. PUNCH-IN : zoom masuk halus saat momen penting (angka, kata emosional, pertanyaan/seruan), lalu kembali.
  2. SUDUT    : bergantian shot lebar <-> shot dekat tiap beberapa detik (jump-cut), dipotong di jeda ucapan agar tidak
                memotong kata.
Semua dihitung dari transkrip klip sendiri, lalu dijadikan SATU filter FFmpeg (scale per-frame + crop) sehingga tidak ada
render ganda. Waktu di sini RELATIF terhadap awal klip (detik 0 = frame pertama klip).
"""
import re
from typing import Dict, List, Optional

STYLES = {   # amplitudo zoom (0.10 = +10%), jarak potong sudut (detik), jarak minimal antar punch-in
    "subtle":  {"close": 0.10, "punch": 0.06, "angle_every": 7.0, "punch_gap": 4.5, "max_zoom": 1.18},
    "normal":  {"close": 0.16, "punch": 0.09, "angle_every": 5.0, "punch_gap": 3.2, "max_zoom": 1.28},
    "dynamic": {"close": 0.22, "punch": 0.12, "angle_every": 3.6, "punch_gap": 2.4, "max_zoom": 1.38},
}
DEFAULT_STYLE = "normal"
FOCUS_Y = 0.38              # titik pertahanan vertikal (wajah umumnya di sepertiga atas) agar wajah tidak terpotong
SAFE_START = 3.1            # detik awal dibiarkan lebar (teks hook tampil di sini)
SAFE_END = 1.0              # jangan ada gerakan di detik terakhir
PUNCH_IN, PUNCH_HOLD, PUNCH_OUT = 0.22, 1.1, 0.35
MIN_PAUSE = 0.30            # jeda antar kata (detik) yang dianggap tempat potong yang aman

EMPHASIS = {
    "rahasia", "gila", "penting", "jangan", "bahaya", "ternyata", "bayangkan", "harus", "wajib", "salah", "kenapa", "mengapa",
    "bohong", "fakta", "gratis", "murah", "mahal", "kaya", "miskin", "uang", "juta", "miliar", "triliun", "ribu", "persen",
    "pertama", "terakhir", "satu-satunya", "terbesar", "terbaik", "terburuk", "luar", "biasa", "mustahil", "berhasil", "gagal",
    "secret", "never", "always", "crazy", "million", "billion", "percent", "free", "mistake", "truth",
}
_STRIP = " \t\r\n\"'`“”‘’()[]{}<>,.;:!?-–—…"


def _norm(tok: str) -> str:
    return tok.strip().strip(_STRIP).lower()


def _is_emphasis(raw: str) -> bool:
    n = _norm(raw)
    return bool(n) and (n in EMPHASIS or any(ch.isdigit() for ch in n))


def pause_points(words: List[dict], clip_start: float, duration: float) -> List[float]:
    """Waktu relatif tempat boleh memotong sudut: tengah jeda antar kata >= MIN_PAUSE atau akhir kalimat."""
    pts = []
    for a, b in zip(words, words[1:]):
        gap = b["start"] - a["end"]
        ends = a["raw"].rstrip().endswith((".", "?", "!", "…"))
        if gap >= MIN_PAUSE or (ends and gap >= 0.08):
            pts.append(round((a["end"] + b["start"]) / 2 - clip_start, 3))
    return [p for p in pts if SAFE_START <= p <= duration - SAFE_END - 1.5]


def plan_angles(words: List[dict], clip_start: float, duration: float, style: Dict) -> List[dict]:
    """Segmen shot dekat [{start,end,amp}] bergantian dengan shot lebar; titik potong di jeda ucapan terdekat."""
    every = style["angle_every"]
    pauses = pause_points(words, clip_start, duration)
    segs: List[dict] = []
    t = SAFE_START + 0.5
    close = True                                           # setelah hook: mulai dari shot dekat, lalu bergantian
    cur = None
    limit = duration - SAFE_END
    while t < limit - 1.0:
        near = [p for p in pauses if abs(p - t) <= every * 0.45 and (not segs or p > segs[-1]["end"] + 0.5)]
        cut = min(near, key=lambda p: abs(p - t)) if near else (t if not words else None)
        if cut is None:                                    # tidak ada jeda aman di dekat target: geser target ke depan
            t += every * 0.5
            continue
        if close:
            cur = cut
        else:
            if cur is not None:
                segs.append({"start": round(cur, 3), "end": round(cut, 3), "amp": style["close"]})
                cur = None
        close = not close
        t = cut + every
    if cur is not None and limit - cur >= 1.2:
        segs.append({"start": round(cur, 3), "end": round(limit, 3), "amp": style["close"]})
    return [s for s in segs if s["end"] - s["start"] >= 1.0]


def plan_punches(words: List[dict], clip_start: float, duration: float, style: Dict, angles: List[dict]) -> List[dict]:
    """Punch-in [{start,end,amp}] di momen penting, berjarak minimal punch_gap dan tidak menimpa potongan sudut."""
    cand: List[float] = []
    for i, w in enumerate(words):
        t = w["start"] - clip_start - 0.05
        if t < SAFE_START or t > duration - SAFE_END - PUNCH_IN - PUNCH_HOLD - PUNCH_OUT:
            continue
        last_in_sentence = w["raw"].rstrip().endswith(("?", "!"))
        if _is_emphasis(w["raw"]) or last_in_sentence:
            cand.append(t)
    out: List[dict] = []
    for t in cand:
        if out and t - out[-1]["start"] < style["punch_gap"]:
            continue
        end = t + PUNCH_IN + PUNCH_HOLD + PUNCH_OUT
        if any(not (end + 0.3 < a["start"] or t - 0.3 > a["end"]) for a in angles):   # bentrok potongan sudut: lewati
            continue
        out.append({"start": round(t, 3), "end": round(end, 3), "amp": style["punch"]})
    return out


def plan(words: List[dict], clip_start: float, clip_end: float, style_name: str = DEFAULT_STYLE,
         angles_on: bool = True, punch_on: bool = True) -> Dict:
    """Rencana gerak: {"angles": [...], "punches": [...], "style": nama}. Kosong bila klip terlalu pendek / tanpa transkrip."""
    style = STYLES.get(style_name) or STYLES[DEFAULT_STYLE]
    duration = clip_end - clip_start
    out = {"angles": [], "punches": [], "style": style_name if style_name in STYLES else DEFAULT_STYLE}
    if duration < 8.0:
        return out
    try:
        if angles_on:
            out["angles"] = plan_angles(words, clip_start, duration, style)
        if punch_on and words:
            out["punches"] = plan_punches(words, clip_start, duration, style, out["angles"])
    except Exception:           # fitur pemanis: jangan pernah menggagalkan render
        return {"angles": [], "punches": [], "style": out["style"]}
    return out


# --------------------------------------------------------------------------------------------- ekspresi FFmpeg
def zoom_expression(mplan: Dict, max_zoom: float = 1.38) -> str:
    """Ekspresi zoom z(t) (>= 1) untuk filter scale eval=frame; '' bila tidak ada gerakan. Tanpa tanda kutip."""
    terms = []
    for a in mplan.get("angles", []):                      # potongan keras (jump-cut) shot dekat
        terms.append(f"{a['amp']:.3f}*between(t,{a['start']:.3f},{a['end']:.3f})")
    for p in mplan.get("punches", []):                     # ramp halus masuk-tahan-keluar
        s, e = p["start"], p["end"]
        ramp = f"clip(min((t-{s:.3f})/{PUNCH_IN},({e:.3f}-t)/{PUNCH_OUT}),0,1)"
        terms.append(f"{p['amp']:.3f}*{ramp}")
    if not terms:
        return ""
    return f"min({max_zoom:.3f},1+" + "+".join(terms) + ")"


def build_filter(mplan: Dict, out_w: int = 1080, out_h: int = 1920, max_zoom: Optional[float] = None) -> str:
    """Filter FFmpeg gerak (dipasang SETELAH scale ke out_w x out_h), '' bila tidak ada gerakan.

    Ekspresi memakai tanda kutip tunggal supaya koma di dalamnya tidak dianggap pemisah filter."""
    style = STYLES.get(mplan.get("style"), STYLES[DEFAULT_STYLE])
    expr = zoom_expression(mplan, max_zoom or style["max_zoom"])
    if not expr:
        return ""
    return (f"scale=w='trunc({out_w}*({expr})/2)*2':h='trunc({out_h}*({expr})/2)*2':eval=frame:flags=bicubic,"
            f"crop={out_w}:{out_h}:'(iw-{out_w})/2':'(ih-{out_h})*{FOCUS_Y}'")


def summarize(mplan: Dict) -> str:
    return (f"{len(mplan.get('angles', []))} potongan sudut, {len(mplan.get('punches', []))} punch-in "
            f"(gaya {mplan.get('style', DEFAULT_STYLE)})")
