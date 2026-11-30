"""Pengarah topik per channel: tiap klip diarahkan ke channel yang topiknya paling cocok (logika murni, tanpa Qt).

Mengapa: algoritma YouTube lebih mudah merekomendasikan channel yang topiknya konsisten. Channel yang mencampur keuangan,
gim, dan kesehatan membuat penonton tidak tahu harus subscribe untuk apa.

Cara kerja (berlapis, semuanya gratis):
  1. Kata kunci  : pengguna mengisi topik tiap channel (mis. "uang, investasi, saham"). Klip dinilai dari judul + deskripsi + tag.
                   Cepat dan selalu tersedia, tanpa internet.
  2. AI lokal    : (opsional) hanya untuk klip yang ragu-ragu / tidak cocok, ditanyakan ke LLM yang sudah diatur di
                   Settings > AI Metadata (mis. Ollama). Jawaban disimpan di cache agar tidak bertanya dua kali.
Klip yang benar-benar tidak cocok dengan channel mana pun diberi account_id None (dilewati atau diputuskan pengguna).
"""
import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

POINTS_PER_HIT = 35            # satu kata kunci cocok = 35 poin, tiga = 100
DEFAULT_THRESHOLD = 30         # minimal skor agar dianggap cocok (satu kata kunci sudah cukup)
AMBIGUOUS_MARGIN = 15          # dua channel dengan selisih skor <= ini dianggap ragu-ragu
NONE = "none"

STOPWORDS = set("""
yang dan di ke dari untuk dengan ini itu ada apa kamu kita saya anda aku dia mereka akan bisa jadi juga atau tapi karena
kalau agar supaya sudah belum tidak bukan lebih sangat paling saat ketika hanya pada dalam oleh para secara cara bagaimana
kenapa mengapa siapa mana kapan berapa seperti sebagai tentang antara lagi masih harus perlu punya buat bikin sih lah kah
the and for you your with that this from are was were have has what why how not but can will into about
""".split())


@dataclass
class Profile:
    id: str
    label: str
    keywords: List[str] = field(default_factory=list)


def parse_keywords(text) -> List[str]:
    """'Uang, investasi; Saham\\ncrypto' -> ['uang', 'investasi', 'saham', 'crypto'] (unik, huruf kecil)."""
    if isinstance(text, (list, tuple)):
        text = ",".join(str(t) for t in text)
    out, seen = [], set()
    for part in re.split(r"[,;\n]+", str(text or "")):
        k = re.sub(r"\s+", " ", part.strip().lower())
        if len(k) >= 2 and k not in seen:
            seen.add(k)
            out.append(k)
    return out


def build_profiles(accounts: List[dict], topics_cfg: Optional[dict]) -> List[Profile]:
    """Profil hanya untuk channel yang sudah diisi topiknya. topics_cfg = {account_id: {"topics": "a, b"}}."""
    cfg = topics_cfg or {}
    profiles = []
    for acc in accounts:
        kws = parse_keywords((cfg.get(acc["id"]) or {}).get("topics", ""))
        if kws:
            profiles.append(Profile(acc["id"], acc.get("label") or acc["id"], kws))
    return profiles


def clip_text(c: dict) -> str:
    tags = c.get("tags") or []
    if isinstance(tags, str):
        tags = [tags]
    return " ".join(str(x) for x in (c.get("title", ""), c.get("description", ""), " ".join(tags), c.get("summary", "")) if x)


def keyword_hits(text: str, keywords: List[str]) -> List[str]:
    """Kata kunci yang muncul di teks. Cocok di awal kata, sehingga 'investasi' juga cocok dengan 'investasinya'."""
    low = (text or "").lower()
    return [k for k in keywords if re.search(r"(?<!\w)" + re.escape(k), low)]


def score_clip(text: str, keywords: List[str]) -> Tuple[int, List[str]]:
    hits = keyword_hits(text, keywords)
    return min(100, POINTS_PER_HIT * len(hits)), hits


def route_offline(clips: List[dict], profiles: List[Profile], threshold: int = DEFAULT_THRESHOLD,
                  margin: int = AMBIGUOUS_MARGIN) -> Dict[str, dict]:
    """{path: {account_id|None, score, hits, ambiguous, method}} - hanya berdasarkan kata kunci."""
    routes: Dict[str, dict] = {}
    load = Counter()                                   # penyeimbang bila beberapa channel sama-sama cocok
    for c in clips:
        text = clip_text(c)
        scored = sorted(((score_clip(text, p.keywords), p) for p in profiles), key=lambda x: -x[0][0])
        if not scored or scored[0][0][0] < threshold:
            routes[c["path"]] = {"account_id": None, "score": 0, "hits": [], "ambiguous": True, "method": "kata kunci"}
            continue
        best_score = scored[0][0][0]
        near = [s for s in scored if best_score - s[0][0] <= margin and s[0][0] >= threshold]
        (score, hits), prof = min(near, key=lambda s: (load[s[1].id], -s[0][0]))
        load[prof.id] += 1
        routes[c["path"]] = {"account_id": prof.id, "score": score, "hits": hits,
                             "ambiguous": len(near) > 1, "method": "kata kunci"}
    return routes


# ---------------------------------------------------------------------------------------------- lapisan AI (opsional)
def _letters(n: int) -> List[str]:
    return [chr(ord("A") + i) for i in range(n)]


def build_llm_messages(c: dict, profiles: List[Profile]) -> List[dict]:
    letters = _letters(len(profiles))
    chan = "\n".join(f"{L}: {p.label} - topik: {', '.join(p.keywords[:12])}" for L, p in zip(letters, profiles))
    system = ("Kamu memilah video pendek ke channel YouTube yang topiknya paling cocok. "
              "Pilih berdasarkan MAKNA isi video, bukan hanya kata yang sama. Balas HANYA satu objek JSON.")
    user = (f"Channel:\n{chan}\n\nVideo:\nJudul: {c.get('title', '')[:150]}\n"
            f"Deskripsi: {(c.get('description') or '')[:350]}\nTag: {', '.join(c.get('tags') or [])[:150]}\n\n"
            f"Pilih satu huruf channel yang paling cocok, atau \"none\" bila tidak cocok dengan satu pun.\n"
            f"Format: {{\"channel\": \"{letters[0]}\" atau \"none\", \"alasan\": \"maks 10 kata\"}}")
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def parse_llm_answer(raw: str, n_profiles: int) -> Optional[str]:
    """'A'..'Z' (huruf channel), NONE bila model bilang tidak cocok, None bila jawaban tak bisa dipahami."""
    m = re.search(r"\{.*\}", raw or "", re.DOTALL)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except ValueError:
        return None
    val = str(obj.get("channel", "")).strip().strip('"\'').upper()
    if val in ("NONE", "TIDAK", "NULL", "-", ""):
        return NONE
    return val if val in _letters(n_profiles) else None


def _cache_key(c: dict, profiles: List[Profile], model: str) -> str:
    sig = "|".join(f"{p.id}:{','.join(p.keywords)}" for p in profiles)
    raw = f"{model}||{sig}||{c.get('title', '')}||{(c.get('description') or '')[:350]}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def refine_with_llm(clips: List[dict], routes: Dict[str, dict], profiles: List[Profile],
                    ask: Callable[[List[dict]], str], cache: Optional[dict] = None, model: str = "",
                    progress: Optional[Callable[[str], None]] = None,
                    cancel: Optional[Callable[[], bool]] = None) -> Dict[str, dict]:
    """Tanyakan ke LLM hanya untuk klip ragu-ragu/tidak cocok. `ask(messages) -> teks`. Kegagalan satu klip tidak
    menghentikan yang lain (hasil kata kunci dipertahankan). Mengembalikan routes yang diperbarui (objek yang sama)."""
    cache = cache if cache is not None else {}
    letters = _letters(len(profiles))
    todo = [c for c in clips if routes.get(c["path"], {}).get("ambiguous")]
    errors = 0
    for i, c in enumerate(todo, 1):
        if cancel and cancel():
            break
        if progress:
            progress(f"AI menganalisis topik klip {i}/{len(todo)}...")
        key = _cache_key(c, profiles, model)
        answer = cache.get(key)
        if answer is None:
            try:
                answer = parse_llm_answer(ask(build_llm_messages(c, profiles)), len(profiles))
            except Exception:
                errors += 1
                if errors >= 3 and i <= 3:          # LLM jelas tidak tersedia: jangan tunggu timeout berulang-ulang
                    break
                continue
            if answer is not None:
                cache[key] = answer
        if answer is None:
            continue
        if answer == NONE:
            routes[c["path"]].update(account_id=None, method="AI", ambiguous=False)
        else:
            prof = profiles[letters.index(answer)]
            routes[c["path"]].update(account_id=prof.id, method="AI", ambiguous=False)
    return routes


# ---------------------------------------------------------------------------------------------- bantu pengguna
def suggest_keywords(titles: List[str], n: int = 12, min_count: int = 2) -> List[str]:
    """Kata yang sering muncul di judul-judul sebelumnya sebuah channel, sebagai saran topik."""
    cnt: Counter = Counter()
    for t in titles:
        for w in set(re.findall(r"[a-zA-Z]{4,}", (t or "").lower())):
            if w not in STOPWORDS:
                cnt[w] += 1
    return [w for w, k in cnt.most_common(n * 2) if k >= min_count][:n]


def summarize(routes: Dict[str, dict], paths: List[str], labels: Dict[str, str]) -> Tuple[Dict[str, int], int]:
    """({label channel: jumlah klip}, jumlah klip tidak cocok) untuk path yang dipilih."""
    counts: Counter = Counter()
    unmatched = 0
    for p in paths:
        r = routes.get(p)
        if not r or not r.get("account_id"):
            unmatched += 1
        else:
            counts[labels.get(r["account_id"], r["account_id"])] += 1
    return dict(counts), unmatched


# ---------------------------------------------------------------------------------------------- video yang sudah diunggah
def job_clip(job: dict) -> dict:
    """Job antrean -> dict klip untuk pengarah (kunci path = id job, agar unik per channel)."""
    return {"path": str(job["id"]), "title": job.get("title", ""), "description": job.get("description", ""),
            "tags": job.get("tags") or []}


def classify_jobs(jobs: List[dict], profiles: List[Profile], threshold: int = DEFAULT_THRESHOLD) -> Dict[str, dict]:
    """Cocokkan SEMUA job (menunggu / sudah terunggah) dengan topik channel. Key = str(id job)."""
    return route_offline([job_clip(j) for j in jobs], profiles, threshold)


def topic_report(jobs: List[dict], routes: Dict[str, dict], labels: Dict[str, str], examples: int = 5) -> dict:
    """Ringkasan: per topik (jumlah video, total & rata-rata views), video tak cocok topik mana pun, dan video yang
    diunggah ke channel lain dari yang paling cocok (tidak bisa dipindah di YouTube; berguna untuk keputusan ke depan)."""
    per: Dict[str, dict] = {}
    unmatched = 0
    mismatched: List[dict] = []
    for j in jobs:
        r = routes.get(str(j["id"])) or {}
        best = r.get("account_id")
        views = int(j.get("views") or 0)
        if not best:
            unmatched += 1
            continue
        row = per.setdefault(best, {"label": labels.get(best, best), "n": 0, "views": 0, "with_stats": 0})
        row["n"] += 1
        row["views"] += views
        row["with_stats"] += 1 if j.get("views") is not None else 0
        if j.get("account_id") and j["account_id"] != best:
            mismatched.append({"title": j.get("title", ""), "now": labels.get(j["account_id"], j["account_id"]),
                               "better": labels.get(best, best), "views": views})
    rows = sorted(per.values(), key=lambda x: -x["n"])
    for row in rows:
        row["avg"] = row["views"] / row["with_stats"] if row["with_stats"] else None
    mismatched.sort(key=lambda m: -m["views"])
    return {"total": len(jobs), "unmatched": unmatched, "topics": rows, "mismatched": mismatched,
            "examples": mismatched[:examples]}


def format_report(rep: dict) -> str:
    lines = [f"{rep['total']} video dicek • {rep['total'] - rep['unmatched']} cocok dengan topik sebuah channel • "
             f"{rep['unmatched']} tidak cocok topik mana pun", ""]
    if rep["topics"]:
        lines.append("Per topik (menurut kata kunci/AI):")
        for t in rep["topics"]:
            avg = f", rata-rata {t['avg']:.0f} views" if t["avg"] is not None else " (statistik belum diperbarui)"
            lines.append(f"  • {t['label']}: {t['n']} video, {t['views']:,} views{avg}")
    if rep["mismatched"]:
        lines += ["", f"⚠ {len(rep['mismatched'])} video diunggah ke channel yang kurang cocok topiknya, contoh:"]
        for m in rep["examples"]:
            lines.append(f"  • “{m['title'][:55]}” di {m['now']} → lebih cocok di {m['better']}")
        lines.append("  (Video tidak bisa dipindah antar channel di YouTube. Untuk unggahan berikutnya, gunakan pengarah topik.)")
    elif rep["topics"]:
        lines += ["", "✅ Tidak ada video yang jelas salah channel."]
    return "\n".join(lines)
