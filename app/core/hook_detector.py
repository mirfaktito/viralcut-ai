"""Deteksi klip berpotensi viral dari transkrip.

Cara kerja (100% offline, hanya membaca transkrip Whisper):
  1. Bentuk banyak "kandidat" klip: jendela waktu yang dimulai di awal kalimat/segmen dan berdurasi
     min_duration..max_duration detik (bukan lagi sekadar memotong tiap 30 detik).
  2. Beri tiap kandidat skor viral 0-100 dari 6 komponen:
        Hook pembuka (30)  - 5 detik pertama: pertanyaan, angka, klaim kuat, kontras, "jangan/stop", sapaan langsung
        Nilai isi (25)     - kepadatan kata kuat/emosional, angka, tanda tanya/seru
        Tempo bicara (15)  - kata per detik yang enak ditonton (tidak lambat, tidak terlalu cepat)
        Payoff (10)        - ada kesimpulan/punchline di akhir klip
        Kebersihan (10)    - sedikit "eh/hmm/anu" dan jeda panjang
        Batas klip (10)    - mulai di awal kalimat & berakhir di akhir kalimat
  3. Pilih klip terbaik yang tidak saling tumpang tindih, hanya yang skornya >= min_score,
     maksimal max_clips. Jika tidak ada yang lolos, sedikit klip terbaik tetap ditampilkan dan ditandai
     `low_confidence`.

PENTING: skor adalah ESTIMASI berbasis teks, bukan jaminan viral. Audio, visual, dan algoritma platform
tidak ikut dianalisis.
"""
import json
import re
from pathlib import Path
from typing import Dict, List, Optional

from app.core.clip_limits import clamp_duration_range
from app.core.metadata_generator import POWER_EN, POWER_ID

# ---- kamus ---------------------------------------------------------------------------------------
CURIOSITY = ["tapi", "padahal", "ternyata", "sebenarnya", "rahasia", "kenapa", "mengapa", "bayangin", "bayangkan",
             "pernah nggak", "pernah gak", "tau nggak", "tahu nggak", "tau gak", "coba deh", "ini dia", "faktanya",
             "but", "actually", "secret", "imagine", "turns out", "the truth", "here's why", "nobody"]
ADDRESS = ["lo", "lu", "kamu", "anda", "kalian", "kita", "you", "your", "we"]
COMMAND_OPEN = ["jangan", "stop", "berhenti", "hentikan", "mulai", "dengerin", "dengarkan", "perhatikan",
                "never", "don't", "stop", "listen", "start"]
EMOTION = ["gila", "parah", "banget", "luar biasa", "hancur", "takut", "sakit", "bangkrut", "miliar", "milyar", "juta",
           "jutaan", "triliun", "nol", "mati", "bodoh", "ajaib", "mengerikan", "menyesal", "kaget", "shock", "tertipu",
           "amazing", "insane", "crazy", "terrible", "afraid", "regret", "million", "billion", "broke", "shocking"]
CONCLUSION = ["makanya", "intinya", "kesimpulannya", "itu sebabnya", "itulah", "pelajarannya", "ingat", "jadi pesannya",
              "pada akhirnya", "ujung-ujungnya", "yang penting", "that's why", "the lesson", "remember", "bottom line",
              "in the end", "so the point"]
FILLER_WORDS = {"eh", "ehm", "emm", "hmm", "hm", "mmm", "anu", "um", "uh", "err", "errr", "erm"}
FILLER_OPEN = {"jadi", "nah", "oke", "okay", "ok", "terus", "lalu", "dan", "so", "and", "well", "yeah", "ya"}

_ALL_POWER = list(dict.fromkeys(POWER_ID + POWER_EN))


def _phrase_re(phrases: List[str]) -> "re.Pattern":
    parts = sorted({re.escape(p) for p in phrases}, key=len, reverse=True)
    return re.compile(r"(?<!\w)(?:" + "|".join(parts) + r")(?!\w)", re.IGNORECASE)


RE_POWER = _phrase_re(_ALL_POWER)
RE_CURIOSITY = _phrase_re(CURIOSITY)
RE_ADDRESS = _phrase_re(ADDRESS)
RE_COMMAND = _phrase_re(COMMAND_OPEN)
RE_EMOTION = _phrase_re(EMOTION)
RE_CONCLUSION = _phrase_re(CONCLUSION)
RE_TOKEN = re.compile(r"[\w']+", re.UNICODE)
SENTENCE_END = (".", "?", "!", "…")


def _tokens(text: str) -> List[str]:
    return RE_TOKEN.findall(text.lower())


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


# ---- komponen skor -------------------------------------------------------------------------------
def _score_hook(hook: str) -> (float, List[str]):
    pts, why = 0.0, []
    low = hook.lower().strip()
    if "?" in hook:
        pts += 8; why.append("hook berupa pertanyaan")
    if any(c.isdigit() for c in hook):
        pts += 5; why.append("hook memuat angka")
    power = len(set(m.group(0).lower() for m in RE_POWER.finditer(hook)))
    if power:
        pts += min(10, power * 4); why.append("kata kuat di pembuka")
    if RE_CURIOSITY.search(hook):
        pts += 6; why.append("memancing rasa penasaran")
    if RE_COMMAND.search(hook[:60]):
        pts += 5; why.append("pembuka tegas (jangan/stop/mulai)")
    if RE_ADDRESS.search(hook):
        pts += 3
    if RE_EMOTION.search(hook):
        pts += 3
    words = _tokens(low)
    if words and words[0] in FILLER_OPEN:
        pts -= 4
    first_sentence = re.split(r"(?<=[.!?…])\s+", hook.strip())[0]
    if 20 <= len(first_sentence) <= 90:
        pts += 3
    return _clamp(pts, 0, 30), why


def _score_value(text: str, n_words: int) -> (float, List[str]):
    why = []
    n = max(1, n_words)
    power = len(RE_POWER.findall(text))
    density = power / n * 100.0
    pts = min(12.0, density * 2.0)
    if density >= 4:
        why.append("padat kata kuat")
    digits = len(re.findall(r"\d+", text))
    pts += min(4.0, digits)
    if digits >= 2:
        why.append("ada angka/data")
    punct = text.count("?") + text.count("!")
    pts += min(4.0, punct)
    emo = len(RE_EMOTION.findall(text))
    pts += min(5.0, emo * 1.5)
    if emo >= 2:
        why.append("bahasa emosional")
    return _clamp(pts, 0, 25), why


def _score_pace(n_words: int, duration: float) -> (float, List[str]):
    wps = n_words / max(1.0, duration)
    if wps < 1.2:
        pts = 0.0
    elif wps < 2.2:
        pts = 15.0 * (wps - 1.2) / 1.0
    elif wps <= 3.6:
        pts = 15.0
    elif wps < 4.8:
        pts = 15.0 * (4.8 - wps) / 1.2
    else:
        pts = 0.0
    return pts, (["tempo bicara enak"] if pts >= 13 else [])


def _score_payoff(last_text: str) -> (float, List[str]):
    pts, why = 0.0, []
    if RE_CONCLUSION.search(last_text):
        pts += 6; why.append("ada kesimpulan di akhir")
    if len(_tokens(last_text)) >= 5:
        pts += 2
    if re.search(r"\d", last_text) or RE_POWER.search(last_text):
        pts += 2
    return _clamp(pts, 0, 10), why


def _score_clean(tokens: List[str], gaps: List[float]) -> (float, List[str]):
    n = max(1, len(tokens))
    ratio = sum(1 for t in tokens if t in FILLER_WORDS) / n
    pts = 10.0 - ratio * 200.0
    pts -= 2.0 * sum(1 for g in gaps if g > 2.5)
    pts = _clamp(pts, 0, 10)
    return pts, (["bersih dari 'eh/hmm'"] if pts >= 9 else [])


# ---- pemuatan transkrip --------------------------------------------------------------------------
def _load_units(data: dict) -> List[dict]:
    units = []
    for seg in data.get("segments", []):
        text = re.sub(r"\s+", " ", (seg.get("text") or "")).strip()
        if not text:
            continue
        units.append({"start": float(seg["start"]), "end": float(seg["end"]), "text": text})
    return units


class HookDetector:
    @staticmethod
    def detect_hooks(transcript_json_path: str, min_duration: float = 25.0, max_duration: float = 60.0,
                     min_score: float = 65.0, max_clips: int = 10) -> List[Dict]:
        """Return daftar klip terbaik (urut skor tertinggi). Tiap klip:
        id, start, end, duration, summary, score (0-100), reasons (list), low_confidence (bool)."""
        if not Path(transcript_json_path).exists():
            return []
        min_duration, max_duration = clamp_duration_range(min_duration, max_duration)   # maks 155,4 detik (batas Short)
        with open(transcript_json_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        units = _load_units(data)
        if not units:
            return []

        candidates = []
        for i, first in enumerate(units):
            best: Optional[dict] = None
            for j in range(i, len(units)):
                dur = units[j]["end"] - first["start"]
                if dur > max_duration:
                    break
                if dur < min_duration:
                    continue
                cand = HookDetector._score_window(units, i, j)
                if best is None or cand["score"] > best["score"]:
                    best = cand
            if best:
                candidates.append(best)

        if not candidates:
            return []

        candidates.sort(key=lambda c: (-c["score"], c["start"]))

        def pick(pool: List[dict], limit: int) -> List[dict]:
            chosen: List[dict] = []
            for c in pool:
                if len(chosen) >= limit:
                    break
                if any(c["start"] < o["end"] and o["start"] < c["end"] for o in chosen):
                    continue
                chosen.append(c)
            return chosen

        strong = pick([c for c in candidates if c["score"] >= min_score], max_clips)
        low_conf = False
        if not strong:
            strong = pick([c for c in candidates if c["score"] >= 40], 3)
            low_conf = True

        result = []
        for rank, c in enumerate(strong, start=1):
            c = dict(c)
            c["id"] = rank
            c["low_confidence"] = low_conf
            result.append(c)
        return result

    @staticmethod
    def _score_window(units: List[dict], i: int, j: int) -> dict:
        window = units[i:j + 1]
        start, end = window[0]["start"], window[-1]["end"]
        duration = end - start
        text = " ".join(u["text"] for u in window)
        tokens = _tokens(text)

        # Hook = teks pada ~6 detik pertama
        hook_parts, t_hook = [], 0.0
        for u in window:
            hook_parts.append(u["text"])
            t_hook = u["end"] - start
            if t_hook >= 6.0:
                break
        hook = " ".join(hook_parts)

        gaps = [window[k]["start"] - window[k - 1]["end"] for k in range(1, len(window))]

        s_hook, w_hook = _score_hook(hook)
        s_val, w_val = _score_value(text, len(tokens))
        s_pace, w_pace = _score_pace(len(tokens), duration)
        s_pay, w_pay = _score_payoff(window[-1]["text"])
        s_clean, w_clean = _score_clean(tokens, gaps)

        s_bound = 0.0
        if i == 0 or units[i - 1]["text"].endswith(SENTENCE_END) or (window[0]["start"] - units[i - 1]["end"]) >= 0.8:
            s_bound += 5.0
        if window[-1]["text"].endswith(SENTENCE_END):
            s_bound += 5.0

        score = s_hook + s_val + s_pace + s_pay + s_clean + s_bound
        reasons = w_hook + w_val + w_pace + w_pay + w_clean
        if s_bound >= 10:
            reasons.append("mulai & selesai di batas kalimat")

        summary = hook if len(hook) <= 120 else hook[:120].rstrip() + "..."
        return {
            "start": start, "end": end, "duration": round(duration, 2),
            "summary": summary,
            "score": int(round(_clamp(score, 0, 100))),
            "reasons": reasons[:5],
            "components": {"hook": round(s_hook, 1), "isi": round(s_val, 1), "tempo": round(s_pace, 1),
                           "payoff": round(s_pay, 1), "bersih": round(s_clean, 1), "batas": round(s_bound, 1)},
        }

    @staticmethod
    def score_label(score: int) -> str:
        if score >= 80:
            return "🔥 Sangat tinggi"
        if score >= 65:
            return "⚡ Tinggi"
        if score >= 50:
            return "🙂 Sedang"
        return "⚠️ Rendah"
