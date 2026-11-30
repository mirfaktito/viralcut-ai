"""Teks hook di detik-detik pertama + pemangkasan kata pengisi di awal klip (logika murni, tanpa Qt/FFmpeg).

Mengapa: penonton Shorts memutuskan menggeser atau bertahan dalam 1-3 detik pertama. Dua hal yang dilakukan di sini:
  1. trim_start  : membuang jeda hening dan kata pengisi di awal klip ("eh", "hmm", "jadi", "nah", ...) supaya klip langsung
                   masuk ke isi.
  2. pick_hook_text : mengambil kalimat pembuka klip (dipersingkat) untuk ditampilkan besar di layar selama ~3 detik.

Teks hook diambil dari ucapan klip itu sendiri (bukan karangan AI), sehingga selalu sesuai isi video.
"""
import json
import re
from pathlib import Path
from typing import Dict, List, Optional

FILLER_STRONG = {"eh", "ehm", "emm", "hmm", "hm", "mmm", "anu", "um", "uh", "err", "errr", "erm", "ee", "eee"}
FILLER_SOFT = {"jadi", "nah", "oke", "okay", "ok", "terus", "lalu", "dan", "so", "and", "well", "yeah", "ya", "yaa",
               "baik", "gini", "begini", "nih", "tuh", "kan", "ayo", "oh"}

SENTENCE_END = (".", "?", "!", "…")
CLAUSE_END = (",", ";", ":")
_STRIP = " \t\r\n\"'`“”‘’()[]{}<>,.;:!?-–—…"

MAX_TRIM_SECONDS = 2.5          # tidak pernah memangkas lebih dari ini dari awal klip
MIN_KEEP_SECONDS = 8.0          # klip hasil pangkas harus tetap sepanjang ini
LEAD_PAD = 0.12                 # sisakan sedikit napas sebelum kata pertama
MIN_WORDS, MAX_WORDS, MAX_HOOK_SECONDS = 3, 9, 7.0
MAX_CHARS = 56                  # supaya muat 3-4 baris di layar 9:16 tanpa terpotong di tengah


def _norm(token: str) -> str:
    return token.strip().strip(_STRIP).lower()


def load_words(transcript_json_path: str, start: float, end: float) -> List[dict]:
    """Kata mentah (dengan tanda baca) dalam rentang [start, end], waktu ABSOLUT. [] bila transkrip tak ada."""
    if not transcript_json_path or not Path(transcript_json_path).exists():
        return []
    try:
        with open(transcript_json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    words: List[dict] = []
    for seg in data.get("segments", []):
        if float(seg.get("end", 0)) <= start or float(seg.get("start", 0)) >= end:
            continue
        seg_words = seg.get("words")
        if not seg_words:                       # transkrip lama tanpa word timestamps: bagi rata
            toks = (seg.get("text") or "").split()
            if not toks:
                continue
            s, e = float(seg["start"]), float(seg["end"])
            step = (e - s) / len(toks)
            seg_words = [{"word": t, "start": s + i * step, "end": s + (i + 1) * step} for i, t in enumerate(toks)]
        for w in seg_words:
            raw = (w.get("word") or "").strip()
            if not raw:
                continue
            ws, we = float(w["start"]), float(w["end"])
            if we <= start or ws >= end:
                continue
            words.append({"raw": raw, "start": ws, "end": we})
    words.sort(key=lambda w: w["start"])
    return words


def trim_start(words: List[dict], clip_start: float, clip_end: float) -> float:
    """Waktu mulai baru (>= clip_start) setelah membuang hening & kata pengisi di awal. Aman: bila ragu, kembalikan clip_start."""
    if len(words) < 6:
        return clip_start
    i = 0
    # kata pengisi di awal: pengisi kuat boleh beberapa, pengisi lunak maksimal 2, dan jangan sampai habis
    soft = 0
    while i < min(len(words) - 5, 4):
        tok = _norm(words[i]["raw"])
        if tok in FILLER_STRONG:
            i += 1
        elif tok in FILLER_SOFT and soft < 2:
            soft += 1
            i += 1
        else:
            break
    new_start = max(clip_start, words[i]["start"] - LEAD_PAD)
    shift = new_start - clip_start
    if shift < 0.20:                      # selisih kecil tidak terasa: biarkan
        return clip_start
    shift = min(shift, MAX_TRIM_SECONDS)
    new_start = clip_start + shift
    if clip_end - new_start < MIN_KEEP_SECONDS:
        return clip_start
    return round(new_start, 3)


def _tidy(tokens: List[str]) -> str:
    text = " ".join(tokens).strip()
    text = re.sub(r"\s+", " ", text)
    return text.rstrip(",;:- ").strip()


def pick_hook_text(words: List[dict], start: float) -> str:
    """Kalimat pembuka klip (mulai dari `start`), dipersingkat <= MAX_WORDS kata. '' bila tidak ada teks."""
    toks = [w for w in words if w["end"] > start - 1e-6]
    toks = [w for w in toks if w["start"] - start <= MAX_HOOK_SECONDS]
    # buang pengisi di awal teks hook (mis. klip tidak dipangkas)
    while len(toks) > MIN_WORDS and _norm(toks[0]["raw"]) in (FILLER_STRONG | FILLER_SOFT):
        toks = toks[1:]
    if not toks:
        return ""

    sent: List[str] = []
    for w in toks:
        sent.append(w["raw"])
        if w["raw"].endswith(SENTENCE_END):
            if len(sent) >= MIN_WORDS:
                break
        if len(sent) >= MAX_WORDS + 3:
            break
    if len(sent) > MAX_WORDS:
        cut = None
        for k in range(MIN_WORDS - 1, MAX_WORDS):          # potong di koma terakhir yang masih muat
            if sent[k].endswith(CLAUSE_END):
                cut = k + 1
        if cut:
            sent = sent[:cut]
        else:
            sent = sent[:MAX_WORDS]
            sent[-1] = sent[-1].rstrip(",;:- ") + "…"
    text = _tidy(sent)
    if len(text) > MAX_CHARS:                                  # terlalu panjang: potong di koma, atau buang kata dari belakang
        parts = text.split()
        cut = None
        for k in range(MIN_WORDS - 1, len(parts)):
            if parts[k].endswith(CLAUSE_END) and len(" ".join(parts[:k + 1])) <= MAX_CHARS:
                cut = k + 1
        if cut:
            text = _tidy(parts[:cut])
        else:
            while len(parts) > MIN_WORDS and len(" ".join(parts)) > MAX_CHARS - 1:
                parts.pop()
            text = _tidy(parts).rstrip(",;:- ") + "…"
    return text if len(_norm(text)) >= 6 else ""


def prepare(transcript_json_path: str, clip_start: float, clip_end: float, trim: bool = True,
            want_hook: bool = True) -> Dict:
    """Satu panggilan untuk pipeline render. Return {start, trimmed, hook_text}. Tidak pernah melempar."""
    out = {"start": clip_start, "trimmed": 0.0, "hook_text": ""}
    try:
        words = load_words(transcript_json_path, clip_start, clip_end)
        if not words:
            return out
        start = trim_start(words, clip_start, clip_end) if trim else clip_start
        out["start"], out["trimmed"] = start, round(start - clip_start, 3)
        if want_hook:
            out["hook_text"] = pick_hook_text(words, start)
    except Exception:           # fitur pemanis: jangan pernah menggagalkan render
        return {"start": clip_start, "trimmed": 0.0, "hook_text": ""}
    return out


# ----------------------------------------------------------------------------------------------- tata letak
def wrap_hook(text: str, max_chars: int, max_lines: int = 3) -> List[str]:
    """Bungkus teks ke baris-baris <= max_chars (rakus), maksimal max_lines; kelebihan dipotong dengan '…'."""
    words = text.split()
    lines: List[str] = []
    cur = ""
    for i, w in enumerate(words):
        trial = (cur + " " + w).strip()
        if len(trial) <= max_chars or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
            if len(lines) == max_lines:
                lines[-1] = lines[-1].rstrip(" ,.;:-…") + "…"
                return lines
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(" ,.;:-…") + "…"
    return lines
