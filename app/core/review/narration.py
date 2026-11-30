"""Penulis naskah narasi review.

Mode LLM  : memakai penyedia yang sama dengan AI Metadata (Ollama / Groq / Gemini / OpenRouter / kustom).
            Satu permintaan per part. Yang dikirim hanya DIALOG + suasana audio + catatan Anda (bukan gambar/video).
Mode offline: templat sederhana + satu kalimat dialog yang menonjol. Layak sebagai kerangka, bukan naskah akhir.

PENTING: AI tidak melihat gambar. Ia hanya tahu dialog dan catatan yang Anda isi (sinopsis, nama tokoh). Karena itu
prompt melarangnya mengarang nama/kejadian, dan semua narasi bisa diedit di tabel rencana sebelum render.
"""
import json
import re
from typing import Dict, List, Optional

from app.core.review.json_utils import parse_narration_reply
from app.core.metadata_generator import (MetadataGenerator, extract_keywords, score_sentence, split_sentences,
                                         strip_emoji)
from app.utils.logger import logger

STYLES = {
    "santai": "santai dan akrab seperti teman yang merekomendasikan film, kalimat pendek",
    "serius": "analitis dan tenang seperti kritikus film, kalimat jelas dan terukur",
    "dramatis": "dramatis dan membangun ketegangan seperti trailer, tetap jujur pada isi adegan",
    "humor": "ringan dan jenaka dengan sindiran halus, tanpa merendahkan pembuat film atau penonton",
}

_HOOK = ["Kita mulai ulasan {film} lewat adegan yang langsung menarik perhatian.",
         "Sebelum masuk ke ceritanya, lihat dulu bagaimana {film} membuka dirinya.",
         "Kalau kamu penasaran seperti apa rasa {film}, adegan ini memberi gambaran pertamanya."]
_SCENE = {
    "intens": ["Suasana mendadak memanas di sini.", "Intensitasnya naik tajam.", "Ini salah satu momen paling tegang di bagian ini."],
    "sedang": ["Ceritanya terus bergerak.", "Situasi bergeser sedikit demi sedikit.", "Film mulai menaruh potongan penting untuk nanti."],
    "tenang": ["Tempo melambat sebentar.", "Adegan tenang ini membangun karakter.", "Tidak ada ledakan di sini, justru di momen seperti ini film bercerita."],
}


def fit_words(text: str, max_words: int) -> str:
    """Pangkas ke `max_words` kata, diutamakan di akhir kalimat."""
    words = text.split()
    if len(words) <= max_words:
        return text.strip()
    cut = " ".join(words[:max_words])
    m = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "), cut.rfind("… "))
    if m > len(cut) * 0.5:
        return cut[:m + 1].strip()
    return cut.rstrip(",;:- ") + "."


def clean_narration(text: str) -> str:
    text = strip_emoji(str(text or ""))
    text = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", text)                # buang petunjuk panggung
    text = re.sub(r"[*_#`]+", "", text)
    text = re.sub(r"\s+", " ", text).strip().strip("\"'“”")
    return text


def _topic_words(text: str, lang: str = "id", top: int = 3) -> List[str]:
    return [k for k in extract_keywords(text, lang, top=top) if len(k) >= 4][:top]


def heuristic_narration(beat: Dict, part: Dict, film: Dict) -> str:
    """Narasi offline. TIDAK mengutip dialog film (hak cipta); hanya menyebut topik pembicaraan di adegan itu.
    Ini kerangka; untuk cerita yang benar-benar menceritakan film, pakai narasi AI + isi catatan sinopsis."""
    film_name = (film.get("title") or "").strip() or "film ini"
    i = int(beat["id"])
    if beat["role"] == "hook":
        text = _HOOK[i % len(_HOOK)].format(film=film_name)
    elif beat["role"] == "outro":
        text = f"Itu bagian {part['index']} dari {part['total_parts']}. "
        text += ("Lanjut ke bagian berikutnya untuk melihat bagaimana ceritanya berkembang."
                 if part["index"] < part["total_parts"] else "Bagaimana menurutmu? Tulis pendapatmu di komentar.")
    else:
        pool = _SCENE.get(beat.get("energy_label", "sedang"), _SCENE["sedang"])
        text = pool[i % len(pool)]
        topics = _topic_words(beat.get("text", ""))
        if topics:
            text += " Percakapan di adegan ini berkisar pada " + ", ".join(topics) + "."
    return fit_words(text, beat.get("budget_words", 20))


def _build_prompt(part: Dict, film: Dict, style: str, spoiler_free: bool, previous_summary: str) -> tuple:
    system = (
        "Kamu penulis naskah video ULASAN film berbahasa Indonesia untuk YouTube/TikTok. SUARA ASLI FILM DIBUANG dari "
        "video, jadi penonton hanya mendengar narasimu: kamu adalah PENCERITA. Untuk tiap cuplikan, ceritakan dengan "
        "kata-katamu sendiri APA YANG TERJADI di adegan itu (siapa melakukan/membicarakan apa, apa akibatnya) sesuai "
        "dialog dan catatan, lalu sisipkan satu komentar singkat. Urutan narasi harus membentuk alur cerita yang "
        "nyambung dari cuplikan ke cuplikan. JANGAN mengutip dialog film kata demi kata (maks 5 kata, itu pun jarang); "
        "parafrasekan. Kamu TIDAK bisa melihat gambar; "
        "kamu hanya punya dialog, tingkat intensitas audio, dan catatan dari pengguna. Aturan: (1) jangan mengarang "
        "nama tokoh, tempat, atau kejadian yang tidak tertulis di dialog/catatan; bila tidak yakin, gambarkan secara "
        "umum (mis. 'adegan ini mulai menegang'). (2) Prioritaskan menceritakan jalan cerita yang akurat, baru penilaian singkat. (3) Patuhi batas jumlah kata tiap narasi. (4) Tanpa emoji. "
        "Balas HANYA dengan satu objek JSON valid. Di dalam teks narasi JANGAN pakai tanda kutip ganda (\"); "
        "kalau perlu mengutip, pakai tanda kutip tunggal ('). Jangan pakai baris baru di dalam teks.")
    spoiler = ("Jangan membocorkan akhir cerita, kematian tokoh, atau twist; singgung secara samar bila perlu."
               if spoiler_free else "Boleh membahas plot secara terbuka.")
    lines = []
    for b in part["beats"]:
        mm, ss = divmod(int(b["start"]), 60)
        lines.append(f"[id={b['id']}] menit film {mm}:{ss:02d} | suasana: {b['energy_label']} | peran: {b['role']} | "
                     f"maks {b['budget_words']} kata | dialog (acuan isi adegan): {b['text'] or '(tanpa dialog; ceritakan secara umum sesuai catatan)'}")
    user = (
        f"Film: {film.get('title') or '(judul tidak diberikan)'} {film.get('year') or ''}\n"
        f"Catatan pengguna (sinopsis/tokoh): {film.get('notes') or '(kosong)'}\n"
        f"Gaya bahasa: {STYLES.get(style, STYLES['santai'])}.\n{spoiler}\n"
        f"Ini PART {part['index']} dari {part['total_parts']} ulasan."
        + (f" Ringkasan part sebelumnya: {previous_summary}" if previous_summary else "") + "\n\n"
        "Beat (cuplikan film) berurutan:\n" + "\n".join(lines) + "\n\n"
        "Tulis satu narasi per beat. Beat 'hook' membuka dengan pernyataan yang memancing penasaran; beat 'outro' "
        "menutup part (ajak lanjut ke part berikutnya, atau ajak berkomentar bila ini part terakhir).\n"
        "Format JSON: {\"part_title\": \"judul part maks 60 karakter tanpa emoji\", "
        "\"summary\": \"ringkasan 1-2 kalimat isi part ini\", "
        "\"narrations\": [{\"id\": <id beat>, \"text\": \"narasi\"}]}")
    return system, user


def _parse_llm(raw: str, part: Dict) -> Dict:
    res = parse_narration_reply(raw)
    return {"title": clean_narration(res["title"]), "summary": clean_narration(res["summary"]), "map": res["map"]}


def write_part(part: Dict, film: Dict, settings: dict, style: str = "santai", spoiler_free: bool = True,
               use_llm: bool = True, previous_summary: str = "") -> Dict:
    """Isi `beat['narration']` untuk semua beat part ini. Return info {engine, warning}."""
    engine, warning, llm = "heuristic", "", None
    if use_llm:
        system, user = _build_prompt(part, film, style, spoiler_free, previous_summary)
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        last_err = None
        for attempt, temp in enumerate((0.6, 0.3)):               # percobaan ulang lebih "dingin" bila balasan rusak
            try:
                raw = MetadataGenerator._chat(settings, messages, max_tokens=4000, timeout=180, temperature=temp)
                cand = _parse_llm(raw, part)
                covered = sum(1 for b in part["beats"] if str(b["id"]) in cand["map"])
                if llm is None or covered > sum(1 for b in part["beats"] if str(b["id"]) in llm["map"]):
                    llm = cand
                if covered >= max(1, int(0.8 * len(part["beats"]))):
                    break
                last_err = f"hanya {covered}/{len(part['beats'])} narasi terbaca"
                logger.warning(f"Part {part['index']}: {last_err}; mencoba ulang.")
            except Exception as e:
                last_err = str(e)
                logger.warning(f"Part {part['index']}: LLM percobaan {attempt + 1} gagal ({e}).")
        if llm is not None:
            engine = "llm"
        else:
            warning = f"Part {part['index']}: LLM gagal ({last_err}); memakai narasi offline."

    missing = 0
    for b in part["beats"]:
        text = clean_narration(llm["map"].get(str(b["id"]), "")) if llm else ""
        if text:
            b["narration"] = fit_words(text, b["budget_words"])
        else:
            b["narration"] = heuristic_narration(b, part, film)
            missing += 1 if llm else 0
    if llm:
        part["title_hint"] = llm["title"]
        part["summary"] = llm["summary"]
        if missing:
            warning = f"Part {part['index']}: {missing} beat tidak ditulis LLM, diisi narasi offline."
    part["narration_engine"] = engine
    return {"engine": engine, "warning": warning}
