"""B-roll otomatis: cuplikan video stok (Pexels, gratis) yang menyelingi klip sesuai apa yang sedang dibicarakan.

Alur per klip:
  1. plan_moments : pilih 1-4 kalimat di tengah klip (bukan di detik hook / detik akhir) yang paling "visual".
  2. kata kunci   : bahasa Indonesia -> kueri Inggris pendek. Memakai AI lokal (Ollama) bila diaktifkan di Settings, kalau
                    tidak (atau gagal) memakai kamus kata kunci bawaan. Kalimat yang tidak punya padanan visual DILEWATI
                    (lebih baik tanpa B-roll daripada B-roll yang tidak nyambung).
  3. Pexels       : cari video portrait, unduh ke cache (Projects/broll_cache), pakai ulang bila sudah ada.
  4. build_graph  : susun filter_complex FFmpeg yang menempelkan B-roll penuh layar selama ~2.4 detik, suara pembicara tetap
                    jalan; subtitle & teks hook tetap di atasnya.
Semua langkah jaringan aman-gagal: bila kunci salah / offline / kuota habis, klip tetap dirender tanpa B-roll.
Sumber (Settings: broll_provider): Pexels, Pixabay (keduanya gratis dengan API key), atau FOLDER SENDIRI berisi video stok
yang Anda unduh manual (tanpa API/key sama sekali; dicocokkan lewat nama file/folder). Video landscape (Pixabay/folder)
ditaruh di tengah dengan latar blur supaya tidak ter-crop kasar.
Lisensi Pexels/Pixabay: gratis untuk penggunaan komersial, tanpa atribusi wajib (kredit tetap dicatat di metadata klip).
"""
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Dict, List, Optional

PEXELS_URL = "https://api.pexels.com/videos/search"
PIXABAY_URL = "https://pixabay.com/api/videos/"
PROVIDERS = ("pexels", "pixabay", "folder")
PROVIDER_KEY_URL = {"pexels": "https://www.pexels.com/api/", "pixabay": "https://pixabay.com/api/docs/"}
VIDEO_EXTS = (".mp4", ".mov", ".mkv", ".webm", ".m4v")
SAFE_START = 3.6            # jangan menutupi pembicara di detik hook
SAFE_END = 1.2
MIN_GAP = 5.0               # jeda minimal antar B-roll (detik)
MIN_WORDS = 5
MAX_DOWNLOAD_BYTES = 60 * 1024 * 1024
DEFAULT_SECONDS = 2.4
DEFAULT_MAX = 3
UA = "ViralCutAI/1.15 (+desktop)"
_STRIP = " \t\r\n\"'`“”‘’()[]{}<>,.;:!?-–—…"


class BrollError(Exception):
    pass


# --------------------------------------------------------------------------------------------- kamus kata kunci
# kata Indonesia (awalan cocok) -> kueri visual Inggris. Hanya hal yang bisa DILIHAT; kata abstrak sengaja tidak ada.
KEYWORDS = {
    "uang": "money cash", "rupiah": "cash money", "dolar": "dollar bills", "duit": "money cash", "gaji": "salary paycheck",
    "investasi": "investing stock market", "saham": "stock market chart", "bitcoin": "bitcoin crypto", "kripto": "crypto coins",
    "emas": "gold bars", "bank": "bank finance", "bisnis": "business meeting", "usaha": "small business owner",
    "perusahaan": "office building", "kantor": "office work", "kerja": "office work", "karyawan": "office team",
    "pajak": "tax documents", "utang": "debt bills", "hutang": "debt bills", "inflasi": "shopping prices", "harga": "price tag shopping",
    "belanja": "shopping mall", "toko": "retail store", "pasar": "market crowd", "ekspor": "cargo ship port", "impor": "cargo containers",
    "pabrik": "factory production", "produksi": "factory production", "kaya": "luxury wealth", "miskin": "poverty street",
    "sukses": "success celebration", "belajar": "student studying", "sekolah": "school classroom", "buku": "reading book",
    "kuliah": "university campus", "guru": "teacher classroom", "otak": "brain science", "pikiran": "thinking person",
    "teknologi": "technology futuristic", "komputer": "computer coding", "laptop": "laptop typing", "ponsel": "smartphone scrolling",
    "internet": "internet network", "media": "social media phone", "aplikasi": "smartphone app", "robot": "robot technology",
    "kecerdasan": "artificial intelligence", "listrik": "electricity power", "energi": "solar energy",
    "kota": "city traffic", "jalan": "street walking", "macet": "traffic jam", "mobil": "car driving", "motor": "motorcycle riding",
    "pesawat": "airplane flying", "kereta": "train station", "rumah": "house home", "apartemen": "apartment city",
    "laut": "ocean waves", "pantai": "beach waves", "gunung": "mountain hiking", "hutan": "forest trees", "sungai": "river water",
    "hujan": "rain window", "banjir": "flood water", "api": "fire flames", "air": "water splash", "bumi": "earth planet",
    "langit": "sky clouds", "bintang": "night sky stars", "matahari": "sunrise", "waktu": "clock time", "jam": "clock ticking",
    "keluarga": "family together", "anak": "children playing", "ibu": "mother child", "ayah": "father child", "teman": "friends laughing",
    "cinta": "couple love", "nikah": "wedding", "sehat": "healthy lifestyle", "olahraga": "workout gym", "lari": "running",
    "makan": "eating food", "makanan": "food cooking", "masak": "cooking kitchen", "kopi": "coffee cup", "tidur": "sleeping bed",
    "dokter": "doctor hospital", "rumah sakit": "hospital", "obat": "medicine pills", "penyakit": "doctor patient",
    "film": "cinema movie", "musik": "music headphones", "game": "gaming", "olah": "sports",
    "perang": "soldiers military", "tentara": "soldiers military", "politik": "parliament government", "presiden": "government building",
    "pemerintah": "government building", "hukum": "law justice court", "polisi": "police", "senjata": "military",
    "stres": "stressed person", "lelah": "tired person", "bahagia": "happy people", "sedih": "sad person", "takut": "afraid person",
    "marah": "angry person", "percaya": "confident businessman", "berani": "mountain climbing", "gagal": "frustrated person",
    "menang": "winning celebration", "juara": "trophy winner", "kompetisi": "competition race",
}
_KW_KEYS = sorted(KEYWORDS, key=len, reverse=True)


def _norm(tok: str) -> str:
    return tok.strip().strip(_STRIP).lower()


def keyword_hits(text: str) -> List[str]:
    """Kueri Inggris unik (maks 2) dari kata-kata visual pada teks. Cocok per awalan (mis. 'investasinya' -> investasi)."""
    out: List[str] = []
    text_l = " " + re.sub(r"\s+", " ", text.lower()) + " "
    for tok in re.findall(r"[a-zA-Z\-]+", text.lower()):
        for k in _KW_KEYS:
            if " " in k:
                continue
            if tok == k or (len(k) >= 4 and tok.startswith(k) and len(tok) <= len(k) + 5):
                if KEYWORDS[k] not in out:
                    out.append(KEYWORDS[k])
                break
    if "rumah sakit" in text_l and KEYWORDS["rumah sakit"] not in out:
        out.insert(0, KEYWORDS["rumah sakit"])
    return out[:2]


def offline_query(hits: List[str]) -> str:
    return hits[0] if hits else ""


# --------------------------------------------------------------------------------------------- perencanaan momen
def split_sentences(words: List[dict]) -> List[dict]:
    sents, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        end = w["raw"].rstrip().endswith((".", "?", "!", "…")) or nxt is None or nxt["start"] - w["end"] >= 0.6
        if end:
            sents.append({"words": cur, "start": cur[0]["start"], "end": cur[-1]["end"],
                          "text": " ".join(x["raw"] for x in cur)})
            cur = []
    return sents


def plan_moments(words: List[dict], clip_start: float, clip_end: float, max_count: int = DEFAULT_MAX,
                 seconds: float = DEFAULT_SECONDS, allow_blind: bool = False) -> List[dict]:
    """Momen B-roll [{start, duration, text, query}] (waktu relatif klip), terurut waktu.

    allow_blind=True (dipakai bersama AI): kalimat tanpa kata kunci kamus tetap jadi kandidat; kueri diisi AI."""
    duration = clip_end - clip_start
    max_count = max(0, min(int(max_count), int(duration // 10)))
    if max_count == 0 or not words:
        return []
    cands = []
    for s in split_sentences(words):
        rel = s["start"] - clip_start + 0.35
        if rel < SAFE_START or rel + seconds > duration - SAFE_END or len(s["words"]) < MIN_WORDS:
            continue
        hits = keyword_hits(s["text"])
        if not hits and not allow_blind:
            continue
        cands.append({"start": round(rel, 3), "duration": seconds, "text": s["text"], "query": offline_query(hits),
                      "score": len(hits)})
    pool = max_count * 2 if allow_blind else max_count
    chosen: List[dict] = []
    for c in sorted(cands, key=lambda c: (-c["score"], c["start"])):
        if all(c["start"] >= o["start"] + o["duration"] + MIN_GAP or o["start"] >= c["start"] + c["duration"] + MIN_GAP
               for o in chosen):
            chosen.append(c)
        if len(chosen) >= pool:
            break
    return sorted(chosen, key=lambda c: c["start"])


# --------------------------------------------------------------------------------------------- kueri dari AI lokal
def build_llm_messages(moments: List[dict]) -> list:
    lines = "\n".join(f'{i + 1}. {m["text"][:220]}' for i, m in enumerate(moments))
    return [
        {"role": "system", "content": "You pick stock-footage search queries for short vertical videos. Reply with JSON only."},
        {"role": "user", "content": (
            "For each numbered sentence (Indonesian), give a concrete English search query of 2-4 words describing footage that "
            "can be SEEN (objects, places, people doing something). Use an empty string when the sentence is abstract or has "
            'nothing filmable. Example reply: {"1": "money cash", "2": "", "3": "city traffic"}\n\n' + lines)},
    ]


def parse_llm_queries(text: str, n: int) -> Dict[int, str]:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return {}
    out: Dict[int, str] = {}
    for k, v in data.items():
        try:
            i = int(str(k).strip().rstrip("."))
        except ValueError:
            continue
        q = re.sub(r"[^a-zA-Z0-9 \-]", " ", str(v or "")).strip()
        q = re.sub(r"\s+", " ", q)[:40]
        if 1 <= i <= n and len(q) >= 3:
            out[i] = q.lower()
    return out


def refine_queries(moments: List[dict], ask: Callable[[list], str]) -> List[dict]:
    """Isi/perbaiki kueri dengan AI. Gagal -> kembalikan apa adanya (kueri kamus). Momen tanpa kueri dibuang."""
    if moments:
        try:
            got = parse_llm_queries(ask(build_llm_messages(moments)), len(moments))
            moments = [dict(m, query=got.get(i + 1) or m.get("query", "")) for i, m in enumerate(moments)]
        except Exception:
            pass
    return [m for m in moments if m.get("query")]


# --------------------------------------------------------------------------------------------- Pexels
def _get(url: str, key: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers={"Authorization": key, "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise BrollError("API key Pexels ditolak (salah/kedaluwarsa).")
        if e.code == 429:
            raise BrollError("Kuota Pexels habis untuk saat ini (maks 200 permintaan/jam). Coba lagi nanti.")
        raise BrollError(f"Pexels error HTTP {e.code}.")
    except (urllib.error.URLError, OSError) as e:
        raise BrollError(f"Tidak bisa terhubung ke Pexels: {e}")


def pick_file(video: dict, need_seconds: float) -> Optional[dict]:
    """File mp4 terbaik dari satu hasil Pexels: durasi cukup, portrait, lebar paling dekat 1080 (tapi >= 540)."""
    if float(video.get("duration") or 0) < need_seconds + 0.3:
        return None
    best, best_score = None, None
    for f in video.get("video_files", []) or []:
        w, h = int(f.get("width") or 0), int(f.get("height") or 0)
        if f.get("file_type", "video/mp4") != "video/mp4" or not f.get("link") or w < 540 or w > 1500:
            continue
        score = abs(w - 1080) + (0 if h >= w else 800)
        if best_score is None or score < best_score:
            best, best_score = f, score
    return best


def search(query: str, key: str, need_seconds: float, api_url: str = PEXELS_URL, per_page: int = 12) -> List[dict]:
    """[{id, link, width, author, page}] urut relevansi (hanya yang punya file layak)."""
    url = api_url + "?" + urllib.parse.urlencode({"query": query, "orientation": "portrait", "size": "medium",
                                                   "per_page": per_page})
    try:
        body = json.loads(_get(url, key).decode("utf-8"))
    except ValueError:
        raise BrollError("Balasan Pexels tidak terbaca.")
    out = []
    for v in body.get("videos", []) or []:
        f = pick_file(v, need_seconds)
        if f:
            out.append({"id": int(v["id"]), "link": f["link"], "width": int(f.get("width") or 0),
                        "author": (v.get("user") or {}).get("name", ""), "page": v.get("url", "")})
    return out


def search_pixabay(query: str, key: str, need_seconds: float, api_url: str = PIXABAY_URL, per_page: int = 15) -> List[dict]:
    """Pixabay: tidak ada filter orientasi, kebanyakan landscape -> ditandai landscape agar ditempel dengan latar blur."""
    url = api_url + "?" + urllib.parse.urlencode({"key": key, "q": query[:100], "video_type": "film", "per_page": per_page,
                                                   "safesearch": "true"})
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            body = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (400, 401, 403):
            raise BrollError("API key Pixabay ditolak (salah atau belum aktif).")
        if e.code == 429:
            raise BrollError("Batas permintaan Pixabay tercapai (100/menit). Coba lagi sebentar lagi.")
        raise BrollError(f"Pixabay error HTTP {e.code}.")
    except (urllib.error.URLError, OSError) as e:
        raise BrollError(f"Tidak bisa terhubung ke Pixabay: {e}")
    except ValueError:
        raise BrollError("Balasan Pixabay tidak terbaca.")
    out = []
    for hit in body.get("hits", []) or []:
        if float(hit.get("duration") or 0) < need_seconds + 0.3:
            continue
        vids = hit.get("videos") or {}
        pick = next((vids[k] for k in ("small", "medium", "tiny") if (vids.get(k) or {}).get("url")), None)  # 1280x720 cukup
        if not pick:
            continue
        w, h = int(pick.get("width") or 0), int(pick.get("height") or 0)
        sep = "&" if "?" in pick["url"] else "?"
        out.append({"id": int(hit["id"]), "link": pick["url"] + sep + "download=1", "width": w, "height": h,
                    "landscape": w > h, "author": hit.get("user", ""), "page": hit.get("pageURL", ""), "source": "pixabay"})
    return out


def _ffprobe_path() -> str:
    """ffprobe di sebelah ffmpeg bila ada, selain itu yang ada di PATH."""
    import shutil
    try:
        from app.utils.path_manager import get_ffmpeg
        ff = Path(get_ffmpeg())
        sib = ff.with_name("ffprobe" + ff.suffix)
        if sib.exists():
            return str(sib)
    except Exception:
        pass
    return shutil.which("ffprobe") or "ffprobe"


def _probe(path: Path) -> Optional[dict]:
    ffprobe = _ffprobe_path()
    try:
        import subprocess
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration",
                            "-of", "json", str(path)], capture_output=True, text=True, timeout=20, creationflags=flags)
        data = json.loads(r.stdout or "{}")
        st = (data.get("streams") or [{}])[0]
        return {"width": int(st.get("width") or 0), "height": int(st.get("height") or 0),
                "duration": float((data.get("format") or {}).get("duration") or 0)}
    except Exception:
        return None


def scan_folder(folder: str) -> List[Path]:
    try:
        root = Path(folder)
        return sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in VIDEO_EXTS)
    except OSError:
        return []


def folder_tokens(path: Path, root: Path) -> set:
    parts = list(path.relative_to(root).parts[:-1]) + [path.stem]
    return {t for part in parts for t in re.split(r"[^a-z0-9]+", part.lower()) if len(t) >= 3}


def search_folder(query: str, folder: str, need_seconds: float) -> List[dict]:
    """Cocokkan kata kueri (Inggris) atau kata Indonesia-nya dengan nama file/subfolder. Contoh: money_01.mp4, kota/jalan.mp4."""
    root = Path(folder)
    words = {w for w in re.split(r"[^a-z0-9]+", query.lower()) if len(w) >= 3}
    id_words = {k for k, v in KEYWORDS.items() if any(w in v.split() for w in words)}      # padanan Indonesia
    wanted = words | id_words
    out = []
    for f in scan_folder(folder):
        try:
            toks = folder_tokens(f, root)
        except ValueError:
            continue
        hit = sum(1 for t in toks if t in wanted or any(len(w) >= 4 and t.startswith(w) for w in wanted))
        if hit:
            out.append((hit, f))
    out.sort(key=lambda x: (-x[0], str(x[1])))
    res = []
    for _, f in out:
        meta = _probe(f)
        if meta is None or meta["duration"] < need_seconds + 0.3 or meta["width"] <= 0:
            continue
        res.append({"id": abs(hash(str(f))) % (10 ** 9), "path": str(f), "width": meta["width"], "height": meta["height"],
                    "landscape": meta["width"] > meta["height"], "author": "Folder sendiri", "page": "", "source": "folder"})
    return res


def download(item: dict, key: str, cache_dir: Path) -> Path:
    if item.get("source") == "folder":                       # sudah ada di komputer: tidak diunduh
        return Path(item["path"])
    cache_dir.mkdir(parents=True, exist_ok=True)
    dest = cache_dir / f"{item.get('source', 'pexels')}_{item['id']}_{item['width']}.mp4"
    if dest.exists() and dest.stat().st_size > 10_000:
        return dest
    tmp = dest.with_suffix(".part")
    req = urllib.request.Request(item["link"], headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
            total = 0
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_DOWNLOAD_BYTES:
                    raise BrollError("File B-roll terlalu besar; dilewati.")
                f.write(chunk)
        tmp.replace(dest)
    except (urllib.error.URLError, OSError) as e:
        tmp.unlink(missing_ok=True)
        raise BrollError(f"Gagal mengunduh B-roll: {e}")
    except BrollError:
        tmp.unlink(missing_ok=True)
        raise
    return dest


def test_key(key: str, api_url: str = None, provider: str = "pexels") -> str:
    """Pesan hasil uji sumber B-roll (untuk tombol 'Tes')."""
    name = provider.capitalize()
    try:
        if provider == "folder":
            n = len(scan_folder(key))
            return (f"✅ {n} video ditemukan di folder." if n else
                    "⚠️ Tidak ada video (.mp4/.mov/.mkv/.webm) di folder itu. Beri nama file sesuai isi, mis. money_1.mp4, city_traffic.mp4.")
        if provider == "pixabay":
            res = search_pixabay("business", key, 1.0, api_url or PIXABAY_URL, per_page=3)
        else:
            res = search("business", key, 1.0, api_url or PEXELS_URL, per_page=3)
    except BrollError as e:
        return f"❌ {e}"
    return f"✅ API key {name} valid." if res else "⚠️ Key diterima, tetapi tidak ada hasil uji."


def search_provider(provider: str, query: str, settings: dict, key: str, need_seconds: float) -> List[dict]:
    if provider == "folder":
        return search_folder(query, settings.get("broll_folder", ""), need_seconds)
    if provider == "pixabay":
        return search_pixabay(query, key, need_seconds, settings.get("pixabay_api_url") or PIXABAY_URL)
    return search(query, key, need_seconds, settings.get("pexels_api_url") or PEXELS_URL)


def provider_ready(settings: dict) -> bool:
    prov = settings.get("broll_provider", "pexels")
    if prov == "folder":
        return bool((settings.get("broll_folder") or "").strip())
    return bool((settings.get("pixabay_api_key" if prov == "pixabay" else "pexels_api_key") or "").strip())


# --------------------------------------------------------------------------------------------- satu klip
def prepare(words: List[dict], clip_start: float, clip_end: float, settings: dict,
            ask: Optional[Callable[[list], str]] = None, progress: Callable[[str], None] = None,
            cancel: Callable[[], bool] = None, cache_dir: Optional[Path] = None) -> List[dict]:
    """Daftar B-roll siap pakai [{path, start, duration, query, author, page}]. [] bila tidak ada / gagal. Tidak melempar."""
    provider = settings.get("broll_provider", "pexels")
    key = (settings.get("pixabay_api_key" if provider == "pixabay" else "pexels_api_key") or "").strip()
    if not words or not provider_ready(settings):
        return []
    cancel = cancel or (lambda: False)
    say = progress or (lambda m: None)
    seconds = float(settings.get("broll_seconds", DEFAULT_SECONDS))
    try:
        moments = plan_moments(words, clip_start, clip_end, int(settings.get("broll_max", DEFAULT_MAX)), seconds,
                               allow_blind=ask is not None)
        if ask is not None and moments:
            say("B-roll: menyusun kata kunci dengan AI...")
            moments = refine_queries(moments, ask)
        moments = moments[:max(0, min(int(settings.get("broll_max", DEFAULT_MAX)), int((clip_end - clip_start) // 10)))]
        if cache_dir is None:
            from config import PROJECTS_DIR
            cache_dir = Path(PROJECTS_DIR) / "broll_cache"
        used: set = set()
        out: List[dict] = []
        for m in moments:
            if cancel():
                break
            say(f"B-roll: mencari \"{m['query']}\"...")
            results = [r for r in search_provider(provider, m["query"], settings, key, m["duration"]) if r["id"] not in used]
            if not results:
                continue
            item = results[0]
            path = download(item, key, cache_dir)
            used.add(item["id"])
            out.append({"path": str(path), "start": m["start"], "duration": m["duration"], "query": m["query"],
                        "author": item["author"], "page": item["page"], "id": item["id"],
                        "landscape": bool(item.get("landscape", False))})
        return out
    except BrollError as e:
        say(f"B-roll dilewati: {e}")
        return []
    except Exception as e:                                   # pemanis: jangan pernah menggagalkan render
        say(f"B-roll dilewati: {e}")
        return []


# --------------------------------------------------------------------------------------------- FFmpeg
def build_graph(pre_chain: str, items: List[dict], post_chain: str = "", out_w: int = 1080, out_h: int = 1920):
    """(filter_complex, argumen_input_tambahan, label_output). Input 0 = video utama; B-roll = input 1..N.

    pre_chain: filter video utama sampai sebelum subtitle. post_chain: filter setelah B-roll (subtitle/hook) atau ''."""
    parts = [f"[0:v]{pre_chain}[v0]"]
    extra: List[str] = []
    for i, it in enumerate(items):
        s, e = float(it["start"]), float(it["start"]) + float(it["duration"])
        extra += ["-t", f"{float(it['duration']):.3f}", "-i", str(Path(it["path"]).resolve())]
        if it.get("landscape"):      # video landscape: latar blur 9:16 + video utuh di tengah (tanpa crop kasar)
            parts.append(f"[{i + 1}:v]fps=30,format=yuv420p,split=2[a{i}][c{i}];"
                         f"[a{i}]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,crop={out_w}:{out_h},boxblur=24:3[bg{i}];"
                         f"[c{i}]scale={out_w}:-2[fg{i}];"
                         f"[bg{i}][fg{i}]overlay=(W-w)/2:(H-h)/2,setsar=1,setpts=PTS-STARTPTS+{s:.3f}/TB[b{i}]")
        else:
            parts.append(f"[{i + 1}:v]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,crop={out_w}:{out_h},setsar=1,"
                         f"fps=30,format=yuv420p,setpts=PTS-STARTPTS+{s:.3f}/TB[b{i}]")
        parts.append(f"[v{i}][b{i}]overlay=enable='between(t,{s:.3f},{e:.3f})':eof_action=pass[v{i + 1}]")
    parts.append(f"[v{len(items)}]{post_chain or 'null'}[vout]")
    return ";".join(parts), extra, "[vout]"


def drop_overlapping(segments: List[dict], intervals: List[tuple], margin: float = 0.4) -> List[dict]:
    """Buang segmen gerak (start/end relatif) yang menimpa interval B-roll [(start, end)]."""
    return [s for s in segments
            if all(s["end"] + margin < a or s["start"] - margin > b for a, b in intervals)]
