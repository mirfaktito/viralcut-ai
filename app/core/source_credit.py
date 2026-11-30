"""Kredit sumber video: link referensi video asli yang otomatis dicantumkan di deskripsi saat publish.

Fungsi di sini murni (tanpa Qt) agar mudah diuji.
"""
import re
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

_YT_ID_RE = re.compile(r"^[\w-]{11}$")
_YT_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be")


def normalize_source_url(url: str) -> str:
    """Rapikan link sumber. YouTube -> https://www.youtube.com/watch?v=ID (tanpa parameter pelacak/playlist).
    Link lain dikembalikan apa adanya (hanya dipangkas). Bukan http(s) -> string kosong."""
    url = (url or "").strip()
    if not url:
        return ""
    if not re.match(r"^https?://", url, re.I):
        if re.match(r"^(www\.)?[\w.-]+\.[a-z]{2,}(/|$)", url, re.I):
            url = "https://" + url
        else:
            return ""
    try:
        p = urlparse(url)
    except ValueError:
        return ""
    host = (p.netloc or "").lower()
    if host in _YT_HOSTS:
        vid = ""
        if host.endswith("youtu.be"):
            vid = p.path.strip("/").split("/")[0]
        elif p.path.startswith(("/shorts/", "/embed/", "/live/")):
            parts = p.path.strip("/").split("/")
            vid = parts[1] if len(parts) > 1 else ""
        else:
            vid = (parse_qs(p.query).get("v") or [""])[0]
        if _YT_ID_RE.match(vid or ""):
            return f"https://www.youtube.com/watch?v={vid}"
    return url


def credit_line(source_url: str, title: str = "", channel: str = "") -> str:
    """Baris kredit untuk deskripsi. Kosong bila link tidak valid."""
    url = normalize_source_url(source_url)
    if not url:
        return ""
    title = re.sub(r"\s+", " ", (title or "")).strip()
    channel = re.sub(r"\s+", " ", (channel or "")).strip()
    who = ""
    if title and channel:
        who = f"“{title[:90]}” oleh {channel[:60]}"
    elif title:
        who = f"“{title[:90]}”"
    elif channel:
        who = channel[:60]
    head = "🎬 Klip diambil dari video asli"
    if who:
        head += f": {who}"
    # URL di baris sendiri (tanpa emoji/tanda baca menempel) agar YouTube mengenalinya sebagai link yang bisa diklik
    return f"{head}\n🔗 Tonton video lengkapnya:\n{url}"


def _is_hashtag_block(paragraph: str) -> bool:
    tokens = paragraph.split()
    return bool(tokens) and all(t.startswith("#") for t in tokens)


def _insert_before_hashtags(text: str, line: str) -> str:
    paras = text.split("\n\n") if text else []
    if paras and _is_hashtag_block(paras[-1].strip()):
        paras.insert(len(paras) - 1, line)
    else:
        paras.append(line)
    return "\n\n".join(p for p in paras if p.strip())


def ensure_source_credit(text: str, source_url: str, title: str = "", channel: str = "") -> str:
    """Sisipkan baris kredit ke deskripsi/caption: sebelum blok hashtag di akhir (bila ada), jika tidak di paling bawah.
    Idempoten: bila link sumber sudah ada di teks, teks tidak diubah."""
    text = (text or "").strip()
    url = normalize_source_url(source_url)
    line = credit_line(url, title, channel)
    if not line:
        return text
    if url in text:
        return text
    return _insert_before_hashtags(text, line)


def film_credit_line(title: str, year: str = "") -> str:
    """Kredit untuk video REVIEW FILM: hanya judul film (tanpa link)."""
    title = re.sub(r"\s+", " ", (title or "")).strip()
    year = re.sub(r"\D", "", str(year or ""))[:4]
    if not title:
        return ""
    return f"🎬 Film: {title[:120]}" + (f" ({year})" if len(year) == 4 else "")


def ensure_film_credit(text: str, title: str, year: str = "") -> str:
    """Sisipkan 'Film: <judul>' ke deskripsi review (idempoten, sebelum blok hashtag)."""
    text = (text or "").strip()
    line = film_credit_line(title, year)
    if not line:
        return text
    if re.sub(r"\s+", " ", title).strip().casefold() in text.casefold():
        return text
    return _insert_before_hashtags(text, line)


_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)


def extract_urls(text: str) -> list:
    """Semua link http(s) di teks, tanpa tanda baca penutup yang ikut menempel (untuk pratinjau yang bisa diklik)."""
    return [u.rstrip(".,;:!?") for u in _URL_RE.findall(text or "")]


_FILENAME_ID_RE = re.compile(r"_([\w-]{11})$")


def guess_source_from_filename(path: str) -> dict:
    """Tebak link YouTube dari nama file hasil unduhan (pola yt-dlp: `<judul>_<ID11>.mp4`).

    Dipakai untuk project lama / file lokal hasil unduhan sebelumnya yang link sumbernya tidak tercatat.
    ID harus mengandung angka atau campuran huruf besar-kecil supaya kata biasa tidak salah dikira ID.
    Mengembalikan {"url": ..., "title": "", "channel": "", "guessed": True} atau {} bila tidak cocok."""
    stem = Path(str(path or "")).stem
    if stem.endswith("_transcript"):
        stem = stem[: -len("_transcript")]
    m = _FILENAME_ID_RE.search(stem)
    if not m:
        return {}
    vid = m.group(1)
    has_digit = any(c.isdigit() for c in vid)
    mixed_case = any(c.islower() for c in vid) and any(c.isupper() for c in vid)
    if not (has_digit or mixed_case):
        return {}
    return {"url": f"https://www.youtube.com/watch?v={vid}", "title": "", "channel": "", "guessed": True}
