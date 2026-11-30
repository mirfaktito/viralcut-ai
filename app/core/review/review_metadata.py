"""Judul, deskripsi, hashtag, dan teks thumbnail untuk satu part review.

Mode LLM memakai penyedia yang sama dengan AI Metadata; bila gagal/dimatikan, dipakai rancangan offline.
Deskripsi selalu memuat nama film (jika diisi) dan tidak pernah menjanjikan hal yang tidak ada di video.
"""
import re
from typing import Dict

from app.core.metadata_generator import MetadataGenerator, extract_keywords, truncate_words
from app.core.review.json_utils import lenient_json_object
from app.core.source_credit import film_credit_line
from app.utils.logger import logger


def _slug_tag(text: str) -> str:
    t = re.sub(r"[^\w]", "", text.title().replace(" ", ""))
    return f"#{t}" if t else ""


def heuristic_metadata(part: Dict, film: Dict, narration_text: str) -> Dict:
    film_title = (film.get("title") or "").strip()
    year = str(film.get("year") or "").strip()
    n, total = part["index"], part["total_parts"]
    hint = (part.get("title_hint") or "").strip()
    base = f"Review {film_title}" if film_title else "Review Film"
    title = f"{base} - Part {n}" if total > 1 else base
    if hint:
        title = truncate_words(f"{title}: {hint}", 95)
    thumb = truncate_words((hint or (f"Review {film_title}" if film_title else "Review Film")), 44).rstrip(".")
    summary = (part.get("summary") or "").strip()
    film_line = film_credit_line(film_title, year)
    desc_parts = [summary or (f"Ulasan {film_title} bagian {n} dari {total}." if film_title
                              else f"Ulasan film bagian {n} dari {total}.")]
    if film_line:
        desc_parts.append(film_line)
    desc_parts.append("Setuju atau tidak dengan ulasan ini? Tulis pendapatmu di komentar, dan ikuti untuk part berikutnya.")
    keywords = extract_keywords(narration_text, "id")[:4]
    tags = ["#ReviewFilm", "#UlasanFilm", "#RekomendasiFilm", "#Film"]
    for cand in ([_slug_tag(film_title)] if film_title else []) + [_slug_tag(k) for k in keywords]:
        if cand and cand not in tags:
            tags.append(cand)
    desc = "\n\n".join(desc_parts)
    return {"title": title, "title_candidates": [title], "thumbnail_text": thumb, "description": desc,
            "hashtags": tags[:10], "keywords": keywords, "caption": desc + "\n\n" + " ".join(tags[:10]),
            "engine": "heuristic"}


def generate_part_metadata(part: Dict, film: Dict, settings: dict, narration_text: str, use_llm: bool = True) -> Dict:
    meta = heuristic_metadata(part, film, narration_text)
    if not use_llm:
        return meta
    system = ("Kamu editor kanal YouTube ulasan film berbahasa Indonesia. Buat metadata menarik tetapi JUJUR: "
              "jangan menjanjikan hal yang tidak ada di naskah, jangan membocorkan akhir cerita, jangan memakai emoji. "
              "Balas HANYA dengan satu objek JSON valid; jangan pakai tanda kutip ganda di dalam teks.")
    user = (f"Film: {film.get('title') or '(tidak disebutkan)'} {film.get('year') or ''}\n"
            f"Ini part {part['index']} dari {part['total_parts']}.\n"
            f"Naskah narasi part ini:\n\"\"\"\n{narration_text[:3500]}\n\"\"\"\n\n"
            "Format JSON: {\"title\": \"maks 90 karakter, memuat kata Review dan nama film bila ada\", "
            "\"title_alternatives\": [\"2 judul alternatif\"], \"thumbnail_text\": \"maks 5 kata, kuat\", "
            "\"description\": \"2-3 kalimat isi ulasan + 1 ajakan berkomentar\", "
            "\"hashtags\": [\"6-10 hashtag relevan diawali #\"]}")
    try:
        raw, used = MetadataGenerator._chat_ex(settings, [{"role": "system", "content": system},
                                                          {"role": "user", "content": user}], max_tokens=1500, timeout=120, temperature=0.5)
        obj = lenient_json_object(raw)
        if obj is None:
            raise ValueError("Respons LLM bukan JSON yang valid.")
        if not str(obj.get("title", "")).strip():
            raise ValueError("Respons LLM tidak berisi judul.")
        obj["_llm_model"] = used
        merged = MetadataGenerator._merge_llm(meta, obj)
        film_title = (film.get("title") or "").strip()
        if film_title and film_title.lower() not in merged["description"].lower():
            merged["description"] += "\n\n" + film_credit_line(film_title, film.get("year", ""))
            merged["caption"] = merged["description"] + "\n\n" + " ".join(merged["hashtags"])
        return merged
    except Exception as e:
        logger.warning(f"Metadata review part {part['index']}: LLM gagal ({e}); memakai rancangan offline.")
        meta["llm_error"] = str(e)
        return meta
