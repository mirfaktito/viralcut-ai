"""Menebak judul & tahun film dari nama file / judul video unduhan.

Contoh: "Lk21 Nonton The Wailing (2024) Sub Indo" -> ("The Wailing", "2024"). Hanya tebakan; pengguna bisa mengeditnya
di halaman Review Film. Murni logika, tanpa Qt."""
import re
from pathlib import Path
from typing import Tuple

from app.core.source_credit import guess_source_from_filename

_NOISE = [
    r"\blk\s?21\b", r"\bln\s?21\b", r"\blayarkaca\s?21\b", r"\bindoxxi\b", r"\bdunia\s?21\b", r"\bnonton\b",
    r"\bstreaming\b", r"\bdownload\b", r"\bfull\s+movie\b", r"\bfilm\b", r"\bmovie\b", r"\bsub(?:title)?s?\s+indo(?:nesia)?\b",
    r"\bsub\s+eng(?:lish)?\b", r"\bblu-?ray\b", r"\bbrrip\b", r"\bweb-?dl\b", r"\bweb-?rip\b", r"\bhd-?rip\b",
    r"\bhdcam\b", r"\bdvd-?rip\b", r"\bx26[45]\b", r"\bhevc\b", r"\baac\b", r"\b(?:2160|1080|720|480)p\b",
    r"\b4k\b", r"\bfull\s?hd\b", r"\bhd\b",
]
_NOISE_RE = re.compile("|".join(_NOISE), re.I)


def guess_film_title(name: str) -> Tuple[str, str]:
    """Return (judul, tahun). Judul kosong tidak pernah dikembalikan bila nama tidak kosong."""
    raw = Path(str(name or "")).stem if re.search(r"\.\w{2,4}$", str(name or "")) else str(name or "")
    if guess_source_from_filename(raw + ".mp4"):                     # buang ID yt-dlp di ujung: <judul>_<ID11>
        raw = raw[:-12]
    text = re.sub(r"\[[^\]]*\]", " ", raw)                           # [grup rilis], [1080p]
    if text.count(".") >= 2 and " " not in text.strip():
        text = text.replace(".", " ")
    text = text.replace("_", " ")
    year = ""
    m = re.search(r"\((19|20)\d{2}\)", text)
    if m:
        year = m.group(0)[1:-1]
        text = text.replace(m.group(0), " ", 1)
    else:
        m = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", text)
        if m and text.strip() != m.group(1):
            year = m.group(1)
            text = text[:m.start()] + " " + text[m.end():]
    cleaned = _NOISE_RE.sub(" ", text)
    cleaned = re.sub(r"[\(\)\[\]{}]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -|:._")
    if not cleaned:
        cleaned = re.sub(r"\s+", " ", raw).strip() or year
        if cleaned == year:
            year = ""
    return cleaned, year
