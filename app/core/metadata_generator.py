"""AI Metadata Generator: judul clickbait positif, deskripsi, dan hashtag dari transkrip klip.

Dua mode (menu Settings -> AI Metadata):
  * heuristic : 100% offline, tanpa model/unduhan tambahan. Memilih kalimat "hook" terkuat dari
                transkrip + ekstraksi kata kunci + template judul (Bahasa Indonesia / Inggris).
  * llm       : memakai LLM lokal (mis. Ollama) atau API apa pun yang kompatibel dengan OpenAI.
                Jika gagal/tidak aktif, otomatis kembali ke mode heuristic.
"""
import json
import re
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime
from typing import List, Optional, Tuple

from app.utils.logger import logger

EMOJI_RE = re.compile("[\U00010000-\U0010ffff\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200d]")

STOP_ID = set("""
yang dan di ke dari ini itu untuk dengan pada adalah akan atau juga saya kamu anda kita kami mereka dia ia nya lah kah pun
sudah belum bisa dapat harus ada tidak bukan jangan tapi tetapi namun karena sebab jadi maka kalau jika agar supaya sebagai
oleh dalam antara saat ketika sedang masih lagi sangat banyak lebih paling semua setiap para sama seperti yaitu yakni bahwa
sih deh dong kan nih tuh ya yah nah oke gitu gini begitu begini apa siapa mana kapan kenapa mengapa bagaimana berapa aku gue
gua lu lo loh aja saja hanya cuma udah bakal mau ingin pernah punya kok terus lalu kemudian sampai hingga tentang soal hal
orang banget gak nggak enggak ga tak dah kayak kayaknya gimana emang memang cuman buat bikin kasih lihat liat tau tahu bilang
kata dulu nanti tadi sekarang sini situ sana pasti mungkin benar betul makanya padahal walaupun meskipun sehingga dimana
kemana tersebut satu dua tiga sekali kali waktu kadang biasanya selalu melakukan membuat menjadi terjadi dengan bisa
ternyata akhirnya sebenarnya sebetulnya misalnya contohnya intinya pokoknya berarti soalnya begitulah demikian
""".split())

STOP_EN = set("""
the a an and or but if then so of to in on at by for with from as is are was were be been being am do does did done have has
had having i you he she it we they me him her us them my your his its our their this that these those there here what which
who whom when where why how not no nor can could will would shall should may might must just very really also too than
about into over after before up down out off again more most some any each other such only own same like get got going
gonna wanna yeah okay ok um uh well know think said say says make made one two three thing things lot lots way even still
because while though although every always whether until since between through during without within
""".split())

FILLER_START_ID = {"jadi", "nah", "oke", "ya", "terus", "lalu", "dan", "tapi", "tetapi", "kan", "sih", "gini", "gitu",
                   "makanya", "intinya", "pokoknya", "berarti", "soalnya", "nah,", "oke,"}
FILLER_START_EN = {"so", "and", "but", "well", "okay", "ok", "like", "now", "yeah", "um", "uh", "right"}

POWER_ID = ["rahasia", "jangan", "salah", "kesalahan", "bahaya", "sukses", "kaya", "uang", "gagal", "ternyata", "kenapa",
            "mengapa", "cara", "penting", "wajib", "harus", "bohong", "fakta", "semua orang", "tidak ada yang", "pernah",
            "mulai", "berhenti", "hidup", "berubah", "terbukti", "percaya", "pola pikir", "kebiasaan", "masalah"]
POWER_EN = ["secret", "never", "mistake", "wrong", "danger", "success", "rich", "money", "fail", "truth", "why", "how to",
            "must", "stop", "lie", "fact", "everyone", "nobody", "change", "habit", "problem", "proven", "believe"]

SMALL_WORDS = {"yang", "di", "ke", "dari", "dan", "atau", "untuk", "dengan", "itu", "ini", "pada", "dalam",
               "of", "the", "a", "an", "to", "in", "on", "for", "and", "or", "at", "by"}

# Kamus topik -> hashtag tambahan (dicocokkan ke isi transkrip)
TOPIC_TAGS = [
    (("uang", "duit", "gaji", "investasi", "saham", "kaya", "cuan", "rupiah", "tabungan", "menabung", "utang", "hutang",
      "money", "invest", "salary", "wealth", "income", "budget"),
     ["#uang", "#keuangan", "#investasi"], ["#money", "#finance", "#investing"]),
    (("bisnis", "usaha", "jualan", "pelanggan", "omzet", "startup", "wirausaha", "business", "customer", "customers",
      "sales", "marketing", "founder", "founders"),
     ["#bisnis", "#wirausaha", "#entrepreneur"], ["#business", "#entrepreneur", "#startup"]),
    (("pola pikir", "mindset", "sukses", "gagal", "mental", "motivasi", "semangat", "disiplin", "kebiasaan", "tujuan",
      "habit", "discipline", "motivation", "goal", "success"),
     ["#motivasi", "#mindset", "#pengembangandiri"], ["#motivation", "#mindset", "#selfimprovement"]),
    (("sehat", "kesehatan", "olahraga", "diet", "tidur", "stres", "health", "fitness", "workout", "sleep"),
     ["#kesehatan", "#hidupsehat"], ["#health", "#fitness"]),
    (("teknologi", "aplikasi", "coding", "program", "komputer", "software", "tech", "ai", "app"),
     ["#teknologi", "#tech"], ["#tech", "#technology"]),
    (("cinta", "pasangan", "hubungan", "keluarga", "menikah", "relationship", "love", "marriage", "family"),
     ["#hubungan", "#relationship"], ["#relationships", "#love"]),
    (("belajar", "sekolah", "kuliah", "ilmu", "pendidikan", "study", "learn", "school", "education"),
     ["#belajar", "#edukasi"], ["#learning", "#education"]),
    (("sabar", "ikhlas", "syukur", "doa", "rezeki", "renungan", "grateful", "gratitude"),
     ["#renungan", "#inspirasi"], ["#gratitude", "#inspiration"]),
]

BASE_TAGS = {
    "id": ["#fyp", "#viral", "#reels", "#shortsindonesia"],
    "en": ["#fyp", "#viral", "#reels", "#shorts"],
}

TEMPLATES = {
    "id": {
        "curiosity": "Rahasia {kw} yang Jarang Orang Tahu",
        "warning": "Jangan Salah Paham Soal {kw}!",
        "question": "Kenapa {kw} Bisa Mengubah Segalanya?",
        "generic": "Ini yang Jarang Orang Bahas",
        "cta": "👉 Follow untuk tips lainnya!\n💬 Setuju? Tulis pendapatmu di komentar!",
    },
    "en": {
        "curiosity": "The {kw} Secret Nobody Talks About",
        "warning": "Stop Getting {kw} Wrong!",
        "question": "Why {kw} Changes Everything",
        "generic": "What Nobody Tells You",
        "cta": "👉 Follow for more tips!\n💬 Agree? Tell me in the comments!",
    },
}


# ----------------------------------------------------------------------------------------
# Utilitas teks
# ----------------------------------------------------------------------------------------
# Preset penyedia LLM. Semuanya memakai format OpenAI-compatible (/chat/completions), jadi cukup base URL + model + API key.
# Kuota & nama model gratis SERING berubah: jika model ditolak, ganti nama modelnya di kolom "Nama model".
LLM_PRESETS = {
    "ollama": {
        "label": "Ollama (lokal, gratis, tanpa internet)",
        "base_url": "http://localhost:11434/v1", "model": "qwen2.5:3b", "key_url": "", "needs_key": False,
        "note": "Pasang Ollama lalu jalankan:  ollama pull qwen2.5:3b  (±2 GB). Data tidak keluar dari komputer Anda."},
    "groq": {
        "label": "Groq (API gratis, sangat cepat)",
        "base_url": "https://api.groq.com/openai/v1", "model": "openai/gpt-oss-20b",
        "key_url": "https://console.groq.com/keys", "needs_key": True,
        "note": "Daftar gratis tanpa kartu kredit. Model Llama lama (llama-3.1-8b-instant, llama-3.3-70b-versatile) sudah "
                "dihentikan Groq untuk tier gratis sejak 16 Agu 2026 — pakai openai/gpt-oss-20b (cepat) atau "
                "openai/gpt-oss-120b (lebih pintar). Ada batas permintaan per menit & per hari."},
    "gemini": {
        "label": "Google Gemini (API gratis via AI Studio)",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/", "model": "gemini-flash-latest",
        "key_url": "https://aistudio.google.com/apikey", "needs_key": True,
        "note": "Cukup akun Google. Pada tier gratis, Google dapat memakai data permintaan untuk meningkatkan produknya."},
    "openrouter": {
        "label": "OpenRouter (model berlabel :free)",
        "base_url": "https://openrouter.ai/api/v1", "model": "meta-llama/llama-3.3-70b-instruct:free",
        "key_url": "https://openrouter.ai/keys", "needs_key": True,
        "note": "Pilih model berakhiran :free. Batas harian tier gratis kecil; daftar model gratis bisa berganti."},
    "custom": {
        "label": "Kustom (API lain yang kompatibel OpenAI)",
        "base_url": "", "model": "", "key_url": "", "needs_key": True,
        "note": "Isi sendiri alamat API, nama model, dan API key."},
}


# Model Groq yang sudah dihentikan untuk tier gratis/developer -> pengganti resmi (console.groq.com/docs/deprecations)
GROQ_RETIRED_MODELS = {
    "llama-3.1-8b-instant": "openai/gpt-oss-20b",
    "llama-3.3-70b-versatile": "openai/gpt-oss-120b",
    "meta-llama/llama-4-scout-17b-16e-instruct": "openai/gpt-oss-120b",
    "meta-llama/llama-4-maverick-17b-128e-instruct": "openai/gpt-oss-120b",
}


class ModelNotFoundError(RuntimeError):
    """API menjawab 404 karena nama model tidak ada / tidak boleh dipakai oleh API key ini."""


def _is_groq(settings: dict, base: str) -> bool:
    return settings.get("llm_provider") == "groq" or "api.groq.com" in (base or "")


def _looks_like_model_error(detail: str) -> bool:
    low = (detail or "").lower()
    return "model_not_found" in low or ("model" in low and any(
        k in low for k in ("does not exist", "not found", "do not have access", "decommissioned", "no longer supported")))


def _model_error_message(model: str, groq: bool) -> str:
    msg = (f"Model `{model}` tidak tersedia untuk API key ini (HTTP 404). API key dan alamat API sudah benar — "
           f"yang bermasalah adalah nama/akses modelnya.")
    if groq:
        msg += (" Groq sudah menghentikan llama-3.1-8b-instant & llama-3.3-70b-versatile untuk tier gratis/developer "
                "sejak 16 Agu 2026. Ganti ke `openai/gpt-oss-20b` (cepat) atau `openai/gpt-oss-120b` (lebih pintar). "
                "Jika tetap ditolak, cek Model Permissions di console.groq.com/settings/limits.")
    else:
        msg += " Cek daftar model terbaru di dashboard penyedia (nama model bisa berubah atau dihentikan)."
    return msg


def strip_emoji(text: str) -> str:
    return re.sub(r"\s{2,}", " ", EMOJI_RE.sub("", text or "")).strip()


def title_case(text: str) -> str:
    out = []
    for i, w in enumerate(text.split()):
        if len(w) > 1 and w.isupper():
            out.append(w)
        elif i > 0 and w.lower() in SMALL_WORDS:
            out.append(w.lower())
        else:
            out.append(w[:1].upper() + w[1:])
    return " ".join(out)


def truncate_words(text: str, max_chars: int) -> str:
    text = text.strip()
    if len(text) <= max_chars:
        return text.rstrip(" ,;:-")
    cut = text[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;:-.")
    words = cut.split()
    while words and words[-1].lower() in SMALL_WORDS:
        words.pop()
    return (" ".join(words) or cut) + "..."


def detect_language(text: str, declared: str = None) -> str:
    if declared:
        return "id" if declared.lower().startswith(("id", "ms")) else "en"
    tokens = re.findall(r"[a-zA-Z']+", text.lower())
    id_hits = sum(1 for t in tokens if t in STOP_ID)
    en_hits = sum(1 for t in tokens if t in STOP_EN)
    return "id" if id_hits >= en_hits else "en"


def make_hook_title(hook: str, max_chars: int = 72) -> str:
    """Ambil klausa pertama yang utuh bila kalimat terlalu panjang (lebih rapi daripada memotong di tengah)."""
    if len(hook) <= max_chars:
        return hook.rstrip(" ,;:-")
    for sep in (", ", " — ", " - ", "; ", ": "):
        head = hook.split(sep)[0].strip()
        if 22 <= len(head) <= max_chars:
            return head
    return truncate_words(hook, max_chars)


def capitalize_first(text: str) -> str:
    text = text.strip()
    return text[:1].upper() + text[1:]


def split_sentences(text: str) -> List[str]:
    parts = [s.strip() for s in re.split(r"(?<=[.!?…])\s+", text.strip()) if s.strip()]
    if len(parts) <= 1 and len(text.split()) > 24:   # tanpa tanda baca: pecah per ~14 kata
        words = text.split()
        parts = [" ".join(words[i:i + 14]) for i in range(0, len(words), 14)]
    return parts


def strip_leading_fillers(sentence: str, lang: str) -> str:
    fillers = FILLER_START_ID if lang == "id" else FILLER_START_EN
    words = sentence.split()
    while len(words) > 3 and words[0].lower().strip(",.") in fillers:
        words.pop(0)
    return " ".join(words)


_TOPIC_WORDS = {t for triggers, _, _ in TOPIC_TAGS for t in triggers}
_VERB_PREFIXES = ("di", "me", "ber", "ter")


def extract_keywords(text: str, lang: str, top: int = 6) -> List[str]:
    stop = STOP_ID if lang == "id" else STOP_EN
    raw_tokens = re.findall(r"[A-Za-zÀ-ÿ0-9']+", text.lower())
    tokens, surface = raw_tokens, {}
    if lang != "id":   # samakan bentuk jamak sederhana (customers -> customer) saat menghitung frekuensi
        tokens = [t[:-1] if len(t) > 4 and t.endswith("s") and not t.endswith("ss") else t for t in raw_tokens]
        for key, raw in zip(tokens, raw_tokens):
            surface.setdefault(key, Counter())[raw] += 1

    first_pos = {}
    for i, t in enumerate(tokens):
        first_pos.setdefault(t, i)
    unigrams = Counter(t for t in tokens if t not in stop and len(t) >= 4 and not t.isdigit())
    bigrams = Counter(f"{a} {b}" for a, b in zip(tokens, tokens[1:])
                      if a not in stop and b not in stop and len(a) >= 3 and len(b) >= 3
                      and not a.isdigit() and not b.isdigit())

    scored = {}
    for bg, c in bigrams.items():
        if c >= 2 or bg in _TOPIC_WORDS:
            scored[bg] = c * 2.5
    covered = {w for bg in scored for w in bg.split()}
    power = set(POWER_ID if lang == "id" else POWER_EN)
    n = max(1, len(tokens))
    for w, c in unigrams.items():
        if w in covered:
            continue
        score = float(c)
        if w in _TOPIC_WORDS or w in power:
            score += 1.5                                  # kata topik/kuat lebih layak jadi kata kunci
        score += min(len(w), 12) * 0.05                   # kata lebih panjang biasanya lebih spesifik
        score += (1 - first_pos[w] / n) * 0.3             # kata yang muncul lebih awal sedikit diutamakan
        if lang == "id" and w.startswith(_VERB_PREFIXES):
            score -= 0.6                                  # kemungkinan kata kerja, bukan topik
        scored[w] = score
    ranked = sorted(scored.items(), key=lambda kv: (-kv[1], kv[0]))

    def display(keyword: str) -> str:   # tampilkan bentuk asli yang paling sering muncul
        return " ".join(surface[w].most_common(1)[0][0] if w in surface else w for w in keyword.split())

    return [display(k) for k, _ in ranked[:top]]


def score_sentence(sentence: str, idx: int, keywords: List[str], lang: str) -> float:
    s = sentence.strip()
    low = s.lower()
    n = len(s)
    score = 0.0
    if 25 <= n <= 110:
        score += 2.0
    elif 15 <= n < 25 or 110 < n <= 160:
        score += 0.8
    if any(c.isdigit() for c in s):
        score += 2.0
    if "?" in s:
        score += 2.0
    if "!" in s:
        score += 0.7
    for pw in (POWER_ID if lang == "id" else POWER_EN):
        if pw in low:
            score += 1.5
    score += sum(1.0 for kw in keywords[:4] if kw in low)
    if idx == 0:
        score += 1.0
    if re.search(r"\b(eh|hmm|anu|um|uh|errr?)\b", low):
        score -= 2.0
    return score


# ----------------------------------------------------------------------------------------
# Generator
# ----------------------------------------------------------------------------------------
class MetadataGenerator:

    # ---------- ambil teks klip dari transkrip ----------
    @staticmethod
    def get_clip_text(transcript_json_path: str, start: float, end: float) -> Tuple[str, Optional[str]]:
        with open(transcript_json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        language = data.get("language")
        pieces: List[str] = []
        for seg in data.get("segments", []):
            if float(seg.get("end", 0)) <= start or float(seg.get("start", 0)) >= end:
                continue
            words = seg.get("words") or []
            if words:
                inside = [w["word"] for w in words if float(w["end"]) > start and float(w["start"]) < end]
                if inside:
                    pieces.append("".join(inside).strip())
            else:
                pieces.append((seg.get("text") or "").strip())
        text = re.sub(r"\s+", " ", " ".join(p for p in pieces if p)).strip()
        return text, language

    @staticmethod
    def generate_for_clip(transcript_json_path: str, start: float, end: float, settings: dict = None) -> dict:
        text, declared_lang = MetadataGenerator.get_clip_text(transcript_json_path, start, end)
        lang = detect_language(text, declared_lang)
        meta = MetadataGenerator.generate(text, lang, settings)
        meta.update({"clip_start": round(start, 2), "clip_end": round(end, 2),
                     "excerpt": text[:400], "created_at": datetime.now().isoformat(timespec="seconds")})
        return meta

    @staticmethod
    def generate(text: str, lang: str = "id", settings: dict = None) -> dict:
        settings = settings or {}
        heuristic = MetadataGenerator._heuristic(text, lang)
        if settings.get("ai_metadata_mode") != "llm" or not text.strip():
            return heuristic
        try:
            llm = MetadataGenerator._llm(text, lang, settings)
        except Exception as e:
            logger.warning(f"AI Metadata (LLM) gagal: {e}. Memakai generator heuristik sebagai cadangan.")
            heuristic["engine"] = "heuristic (LLM gagal, memakai cadangan)"
            return heuristic
        return MetadataGenerator._merge_llm(heuristic, llm)

    # ---------- mode heuristik ----------
    @staticmethod
    def _heuristic(text: str, lang: str) -> dict:
        tpl = TEMPLATES.get(lang, TEMPLATES["en"])
        text = re.sub(r"\s+", " ", text or "").strip()
        sentences = split_sentences(text) if text else []
        keywords = extract_keywords(text, lang) if text else []

        scored = sorted(((score_sentence(s, i, keywords, lang), i, s) for i, s in enumerate(sentences)),
                        key=lambda t: (-t[0], t[1]))
        best_sentences = [s for _, _, s in scored[:2]]

        candidates: List[str] = []
        if scored:
            hook = capitalize_first(strip_leading_fillers(scored[0][2], lang).rstrip(".,;: "))
            if hook:
                candidates.append(title_case(make_hook_title(hook)))

        enough_text = len(text.split()) >= 15             # transkrip terlalu pendek -> jangan pakai template kata kunci
        kw_main = title_case(keywords[0]) if (keywords and enough_text) else ""
        if kw_main:
            candidates.append(tpl["curiosity"].format(kw=kw_main))
            candidates.append(tpl["warning"].format(kw=kw_main))
            candidates.append(tpl["question"].format(kw=kw_main))
        else:
            candidates.append(tpl["generic"])

        candidates = list(dict.fromkeys(strip_emoji(c) for c in candidates if c))
        title = candidates[0]

        # Teks thumbnail: ringkas & memancing rasa penasaran
        thumb_text = tpl["curiosity"].format(kw=kw_main) if kw_main else title
        if len(thumb_text) > 44:
            thumb_text = truncate_words(thumb_text, 44).rstrip(".")

        # Deskripsi
        summary_src = sorted(best_sentences, key=lambda s: sentences.index(s)) if best_sentences else []
        summary = " ".join(capitalize_first(truncate_words(strip_leading_fillers(s, lang), 150))
                           for s in summary_src).strip()
        description = (summary + "\n\n" if summary else "") + tpl["cta"]

        hashtags = MetadataGenerator._hashtags(text, lang, keywords)
        return {
            "title": title,
            "title_candidates": candidates,
            "thumbnail_text": strip_emoji(thumb_text),
            "description": description,
            "hashtags": hashtags,
            "caption": description + "\n\n" + " ".join(hashtags),
            "keywords": keywords,
            "language": lang,
            "engine": "heuristic",
        }

    @staticmethod
    def _hashtags(text: str, lang: str, keywords: List[str]) -> List[str]:
        low = text.lower()
        tags: List[str] = list(BASE_TAGS.get(lang, BASE_TAGS["en"]))
        for triggers, tags_id, tags_en in TOPIC_TAGS:
            if any(re.search(rf"\b{re.escape(t)}\b", low) for t in triggers):
                tags.extend(tags_id if lang == "id" else tags_en)
        for kw in keywords[:4]:
            tag = "#" + re.sub(r"[^a-z0-9]", "", kw.replace(" ", ""))
            if 3 < len(tag) <= 22:
                tags.append(tag)
        seen, unique = set(), []
        for t in tags:
            if t.lower() not in seen:
                seen.add(t.lower())
                unique.append(t)
        return unique[:10]

    # ---------- mode LLM (OpenAI-compatible, mis. Ollama) ----------
    @staticmethod
    def _chat(settings: dict, messages: list, max_tokens: int = 2048, timeout: int = 120,
              allow_empty: bool = False, temperature: float = 0.8) -> str:
        return MetadataGenerator._chat_ex(settings, messages, max_tokens, timeout, allow_empty, temperature)[0]

    @staticmethod
    def _chat_ex(settings: dict, messages: list, max_tokens: int = 2048, timeout: int = 120,
                 allow_empty: bool = False, temperature: float = 0.8) -> Tuple[str, str]:
        """Return (isi_balasan, nama_model_yang_dipakai).

        Khusus Groq: bila model yang dipilih sudah dihentikan (404 model_not_found), otomatis dicoba ulang
        dengan pengganti resminya agar fitur tetap jalan."""
        base = (settings.get("llm_base_url") or "http://localhost:11434/v1").strip().rstrip("/")
        model = (settings.get("llm_model") or "qwen2.5:3b").strip()
        groq = _is_groq(settings, base)
        try:
            return MetadataGenerator._chat_once(settings, base, model, messages, max_tokens, timeout, groq, allow_empty,
                                                temperature), model
        except ModelNotFoundError as first_error:
            replacement = GROQ_RETIRED_MODELS.get(model) if groq else None
            if not replacement:
                raise
            logger.warning(f"Model Groq `{model}` sudah dihentikan; mencoba pengganti resmi `{replacement}`.")
            try:
                content = MetadataGenerator._chat_once(settings, base, replacement, messages, max_tokens, timeout, groq, allow_empty,
                                                       temperature)
            except ModelNotFoundError as second_error:
                raise ModelNotFoundError(f"{first_error} Pengganti resminya `{replacement}` juga ditolak untuk API key ini.") from second_error
            return content, replacement

    @staticmethod
    def _chat_once(settings: dict, base: str, model: str, messages: list, max_tokens: int, timeout: int,
                   groq: bool, allow_empty: bool, temperature: float = 0.8) -> str:
        payload = {"model": model, "messages": messages, "temperature": temperature, "stream": False}
        # Groq memakai max_completion_tokens; model penalaran (gpt-oss) menghitung token 'berpikir' ke dalam batas ini
        payload["max_completion_tokens" if groq else "max_tokens"] = max_tokens
        if groq and "gpt-oss" in model.lower():
            payload["reasoning_effort"] = "low"          # cukup untuk menulis judul; hemat token & waktu
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "ViralCutAI/1.7 (+desktop)",      # sebagian API (mis. di belakang Cloudflare) menolak UA bawaan Python
                   "HTTP-Referer": "https://localhost/viralcut-ai", "X-Title": "ViralCut AI"}
        key = (settings.get("llm_api_key") or "").strip()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        data = json.dumps(payload).encode("utf-8")

        last_err = None
        for attempt in range(3):                                   # tier gratis sering kena batas laju (429)
            req = urllib.request.Request(base + "/chat/completions", data=data, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as e:
                full_detail = e.read().decode("utf-8", errors="replace")
                detail = full_detail[:300]
                if e.code in (429, 503) and attempt < 2:
                    try:
                        wait = float(e.headers.get("Retry-After", "")) if e.headers else 0.0
                    except ValueError:
                        wait = 0.0
                    time.sleep(min(20.0, wait if wait > 0 else 4.0 * (attempt + 1)))
                    last_err = e
                    continue
                if e.code in (401, 403):
                    raise RuntimeError(f"API key ditolak / tidak punya akses (HTTP {e.code}). Periksa API key. {detail}") from e
                if e.code == 404:
                    if _looks_like_model_error(full_detail):
                        raise ModelNotFoundError(_model_error_message(model, groq)) from e
                    raise RuntimeError(f"Alamat API tidak ditemukan (HTTP 404). Periksa base URL. {detail}") from e
                if e.code == 429:
                    raise RuntimeError(f"Batas kuota/permintaan gratis tercapai (HTTP 429). Coba lagi nanti atau ganti penyedia. {detail}") from e
                raise RuntimeError(f"HTTP {e.code}: {detail}") from e
            except urllib.error.URLError as e:
                raise RuntimeError(f"Tidak bisa terhubung ke {base} ({e.reason}). Periksa internet / pastikan server LLM berjalan.") from e
        else:
            raise RuntimeError(f"Penyedia LLM sibuk terus-menerus: {last_err}")

        try:
            choice = body["choices"][0]
            content = choice["message"].get("content") or ""
            finish = choice.get("finish_reason")
        except (KeyError, IndexError, TypeError, AttributeError) as e:
            raise RuntimeError(f"Format respons API tidak dikenali: {str(body)[:200]}") from e
        content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()   # buang 'pikiran' model penalaran
        if not content and not allow_empty:
            if finish == "length":
                raise RuntimeError("Jawaban kosong: model penalaran menghabiskan seluruh batas token untuk 'berpikir'. "
                                   "Coba model non-penalaran atau penyedia lain.")
            raise RuntimeError("Model mengembalikan jawaban kosong.")
        return content

    @staticmethod
    def _llm(text: str, lang: str, settings: dict) -> dict:
        lang_name = "Bahasa Indonesia" if lang == "id" else "English"
        system = (
            "Kamu adalah editor konten short-video (TikTok/Reels/YouTube Shorts) profesional. "
            "Buat metadata yang menarik tetapi JUJUR: clickbait positif yang memancing rasa penasaran, "
            "tanpa menyesatkan atau melebih-lebihkan isi klip. Balas HANYA dengan satu objek JSON valid."
        )
        user = (
            f"Transkrip klip:\n\"\"\"\n{text[:3500]}\n\"\"\"\n\n"
            f"Bahasa output: {lang_name}.\n"
            "Format JSON:\n"
            "{\"title\": \"maks 70 karakter, tanpa emoji\", "
            "\"title_alternatives\": [\"2 judul alternatif\"], "
            "\"thumbnail_text\": \"maks 6 kata singkat & kuat\", "
            "\"description\": \"2-3 kalimat menarik + 1 ajakan (CTA) di akhir\", "
            "\"hashtags\": [\"6-10 hashtag relevan, diawali #\"]}"
        )
        raw, used_model = MetadataGenerator._chat_ex(settings, [{"role": "system", "content": system},
                                                                {"role": "user", "content": user}])
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if not match:
            raise ValueError("Respons LLM bukan JSON.")
        obj = json.loads(match.group(0))
        if not str(obj.get("title", "")).strip():
            raise ValueError("Respons LLM tidak berisi judul.")
        obj["_llm_model"] = used_model
        return obj

    @staticmethod
    def _merge_llm(heuristic: dict, llm: dict) -> dict:
        result = dict(heuristic)
        title = truncate_words(strip_emoji(str(llm.get("title", ""))).strip(" \"'"), 80)
        alts = [truncate_words(strip_emoji(str(a)).strip(" \"'"), 80) for a in (llm.get("title_alternatives") or [])
                if isinstance(a, str)]
        result["title"] = title
        result["title_candidates"] = list(dict.fromkeys([title] + [a for a in alts if a] + heuristic["title_candidates"]))
        thumb = strip_emoji(str(llm.get("thumbnail_text", ""))).strip(" \"'")
        if thumb:
            result["thumbnail_text"] = truncate_words(thumb, 44).rstrip(".")
        desc = str(llm.get("description", "")).strip()
        if desc:
            result["description"] = desc
        tags = []
        for t in (llm.get("hashtags") or []):
            t = re.sub(r"[^\w#]", "", str(t))
            if t:
                tags.append(t if t.startswith("#") else "#" + t)
        if tags:
            result["hashtags"] = list(dict.fromkeys(tags))[:12]
        result["caption"] = result["description"] + "\n\n" + " ".join(result["hashtags"])
        result["engine"] = "llm"
        if llm.get("_llm_model"):
            result["llm_model"] = llm["_llm_model"]
        return result

    @staticmethod
    def test_llm_ex(settings: dict) -> Tuple[bool, str, str]:
        """Return (berhasil, pesan, nama_model_yang_berfungsi)."""
        try:
            reply, used = MetadataGenerator._chat_ex(
                settings, [{"role": "user", "content": "Balas hanya dengan kata: OK"}],
                max_tokens=256, timeout=90, allow_empty=True)
            wanted = (settings.get("llm_model") or "").strip()
            if used != wanted:
                return True, (f"Koneksi & API key OK. Model `{wanted}` sudah dihentikan penyedia, jadi dipakai penggantinya "
                              f"`{used}`. Nama model di kolom sudah diganti — klik Simpan."), used
            shown = reply.strip()[:60] or "(kosong — normal untuk model penalaran)"
            return True, f"Terhubung (model `{used}`). Balasan model: {shown}", used
        except Exception as e:
            return False, str(e), ""

    @staticmethod
    def test_llm(settings: dict) -> Tuple[bool, str]:
        ok, msg, _ = MetadataGenerator.test_llm_ex(settings)
        return ok, msg
