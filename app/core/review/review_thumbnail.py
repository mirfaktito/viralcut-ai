"""Thumbnail untuk video review (16:9 1280x720, atau 9:16 1080x1920).

Frame diambil dari beat berskor tertinggi (frame terbaik: tajam, terang cukup, ada wajah bila mungkin), digelapkan
halus di bagian bawah, lalu diberi judul besar + badge \"PART n\" + watermark teks (Settings -> Thumbnail).
Tanpa AI/token. Frame dasar disimpan agar thumbnail bisa dibuat ulang tanpa film.
"""
import shutil
import tempfile
from pathlib import Path
from typing import Dict, List, Optional

import cv2
import numpy as np

from config import TEMP_DIR
from app.core.ffmpeg_engine import fontsdir_option, run_process
from app.core.review.review_renderer import _ass_header
from app.core.subtitle_renderer import ass_escape, ass_tag_color, ass_time, resolve_color
from app.core.thumbnail_generator import _read_image, score_frame
from app.utils.logger import logger
from app.utils.path_manager import get_ffmpeg


def thumb_size(aspect: str) -> tuple:
    return (1080, 1920) if aspect == "9:16" else (1280, 720)


def _fit_title(text: str, width: int, height: int) -> tuple:
    """Pilih ukuran font terbesar agar judul (huruf kapital) muat dalam <= 3 baris di 88% lebar."""
    text = " ".join(text.upper().split())
    avail = width * 0.88
    for fs in range(int(height * 0.14), int(height * 0.05), -4):
        cpl = max(6, int(avail / (fs * 0.66)))
        lines, cur = [], ""
        for w in text.split():
            if cur and len(cur) + 1 + len(w) > cpl:
                lines.append(cur)
                cur = w
            else:
                cur = f"{cur} {w}".strip()
        if cur:
            lines.append(cur)
        if len(lines) <= 3 and all(len(l) <= cpl for l in lines):
            return fs, lines
    return int(height * 0.05), [" ".join(text.split()[:8])]


def build_thumb_ass(w: int, h: int, title: str, badge: str, accent: str, watermark: str, font: str = "Arial") -> str:
    fs, lines = _fit_title(title, w, h)
    acc = resolve_color(accent)
    margin = int(w * 0.05)
    title_style = (f"Style: Title,{font},{fs},&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,"
                   f"{max(3, fs // 14)},3,1,{margin},{margin},{int(h * 0.07)},1")
    badge_fs = max(22, int(h * 0.05))
    # BorderStyle 3 = kotak berwarna di belakang teks (warna kotak = OutlineColour)
    badge_style = (f"Style: Badge,{font},{badge_fs},&H00101010,&H000000FF,&H00{acc.lstrip('#')[4:6]}{acc.lstrip('#')[2:4]}"
                   f"{acc.lstrip('#')[0:2]},&H00000000,-1,0,0,0,100,100,2,0,3,{int(badge_fs * 0.35)},0,7,{margin},{margin},"
                   f"{int(h * 0.05)},1")
    mark_style = (f"Style: Mark,{font},{max(18, int(h * 0.032))},&HA0FFFFFF,&H000000FF,&HA0000000,&H00000000,-1,0,0,0,"
                  f"100,100,0,0,1,2,0,9,{margin},{margin},{int(h * 0.035)},1")
    last = len(lines) - 1
    body = "\\N".join((f"{{\\c{ass_tag_color(acc)}}}{ass_escape(l)}{{\\r}}" if i == last and len(lines) > 1 else ass_escape(l))
                      for i, l in enumerate(lines))
    out = _ass_header(w, h, [title_style, badge_style, mark_style])
    out += f"Dialogue: 0,{ass_time(0)},{ass_time(5)},Title,,0,0,0,,{body}\n"
    if badge.strip():
        out += f"Dialogue: 1,{ass_time(0)},{ass_time(5)},Badge,,0,0,0,, {ass_escape(badge.strip())} \n"
    if watermark.strip():
        out += f"Dialogue: 1,{ass_time(0)},{ass_time(5)},Mark,,0,0,0,,{ass_escape(watermark.strip())}\n"
    return out


def _extract(source: str, t: float, out: Path, w: int, h: int) -> bool:
    vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1"
    res = run_process([get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, t):.3f}",
                       "-i", str(Path(source).resolve()), "-vf", vf, "-frames:v", "1", "-q:v", "2", str(out)], timeout=90)
    return res.returncode == 0 and out.exists()


def pick_frame(source: str, part: Dict, tmp: Path, w: int, h: int) -> Optional[Path]:
    beats = sorted([b for b in part["beats"] if b.get("enabled", True)], key=lambda b: -b["score"])[:3]
    cands: List[Path] = []
    for bi, b in enumerate(beats):
        lo, hi = b["start"] + 0.8, max(b["start"] + 1.0, b["end"] - 0.8)
        for k in range(4):
            t = lo + (hi - lo) * k / 3.0
            p = tmp / f"cand_{bi}_{k}.jpg"
            if _extract(source, t, p, w, h):
                cands.append(p)
    if not cands:
        return None
    imgs = [(p, _read_image(p)) for p in cands]
    imgs = [(p, im) for p, im in imgs if im is not None]
    if not imgs:
        return None
    sharp = [float(cv2.Laplacian(cv2.cvtColor(im, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var()) for _, im in imgs]
    top = max(sharp) or 1.0
    scored = [(score_frame(im, s / top)[0], p) for (p, im), s in zip(imgs, sharp)]
    return max(scored, key=lambda x: x[0])[1]


def make_thumbnail(source: str, part: Dict, out_path: str, title_text: str, settings: dict, aspect: str = "16:9",
                   base_path: Optional[str] = None, accent: str = "#FFD400") -> Dict:
    w, h = thumb_size(aspect)
    tmp = Path(tempfile.mkdtemp(prefix="revthumb_", dir=str(TEMP_DIR)))
    try:
        if base_path and Path(base_path).exists():
            base = Path(base_path)
        else:
            if not Path(source).exists():
                raise RuntimeError("Film sumber tidak ditemukan untuk mengambil frame thumbnail.")
            picked = pick_frame(source, part, tmp, w, h)
            if picked is None:
                raise RuntimeError("Tidak ada frame yang bisa diambil untuk thumbnail.")
            base = picked
            if base_path:
                Path(base_path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(base, base_path)
                base = Path(base_path)
        badge = f"PART {part['index']}" if part.get("total_parts", 1) > 1 else "REVIEW"
        (tmp / "t.ass").write_text(build_thumb_ass(w, h, title_text or "Review Film", badge, accent,
                                                   (settings.get("thumbnail_watermark_text") or "").strip()), encoding="utf-8")
        shade = ("geq=lum='lum(X,Y)*(1-0.62*pow(max(0,Y/H-0.40)/0.60,1.4))':cb='cb(X,Y)':cr='cr(X,Y)'")
        vf = f"eq=contrast=1.08:saturation=1.25,format=yuv420p,{shade},ass=t.ass{fontsdir_option()}"
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        res = run_process([get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(base.resolve()),
                           "-vf", vf, "-frames:v", "1", "-q:v", "2", "-update", "1", str(out.resolve())],
                          cwd=str(tmp), timeout=90)
        if res.returncode != 0 or not out.exists():
            raise RuntimeError(f"Gagal membuat thumbnail review: {res.stderr.strip()[-300:]}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    logger.info(f"Thumbnail review dibuat: {Path(out_path).name}")
    return {"path": str(out_path), "aspect": aspect}
