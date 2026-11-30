"""AI Thumbnail Generator.

Alur:
  1. Ambil frame kandidat dari beberapa detik pertama klip (hasil render 9:16).
  2. Beri skor tiap frame: ketajaman, pencahayaan, ukuran/posisi wajah, mata terbuka, senyum/ekspresi.
  3. Ambil frame resolusi penuh terbaik -> gradasi gelap agar teks terbaca -> teks judul tebal
     (kata kunci berwarna cerah + outline hitam tebal) dibakar lewat libass.
  4. Simpan sebagai JPG siap unggah (1080x1920).

Hanya memakai OpenCV + FFmpeg (sudah menjadi dependensi proyek); tidak ada library tambahan.
"""
import random
import shutil
import tempfile
import textwrap
from pathlib import Path
from typing import List, Optional, Tuple

import cv2
import numpy as np

from config import TEMP_DIR
from app.core.ffmpeg_engine import fontsdir_option, run_process
from app.core.subtitle_renderer import (
    PLAY_H, PLAY_W, SubtitleRenderer, SubtitleStyle, ass_escape, ass_tag_color, ass_time, est_char_width,
)
from app.core.thumbnail_assets import PALETTES, AssetLibrary, gradient_background
from app.core.thumbnail_layouts import (
    LAYOUT_FUNCS, LAYOUTS, Ctx, apply_frame, apply_watermark, ass_header, merge_overrides, overrides_from_settings,
    resolve_variant,
)
from app.core.video_inspector import VideoInspector
from app.utils.cv_support import load_cascade, warn_once_if_unavailable
from app.utils.logger import logger
from app.utils.path_manager import get_ffmpeg

SCAN_START = 0.15       # detik; lewati frame pertama yang sering hitam/transisi
SCAN_SECONDS = 6.0      # hanya memindai awal klip (hook visual)
SCAN_FPS = 4


def _read_image(path: Path):
    """Baca gambar aman untuk path Unicode di Windows (cv2.imread gagal pada path non-ASCII)."""
    data = np.fromfile(str(path), dtype=np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None


def _write_png(path: Path, image) -> None:
    ok, buf = cv2.imencode(".png", image)
    if not ok:
        raise RuntimeError("Gagal meng-encode gambar thumbnail.")
    buf.tofile(str(path))


class _Detectors:
    _cache = None

    @staticmethod
    def get():
        if _Detectors._cache is None:
            warn_once_if_unavailable()
            _Detectors._cache = {
                "face": load_cascade("haarcascade_frontalface_default.xml"),
                "eye": load_cascade("haarcascade_eye.xml"),
                "smile": load_cascade("haarcascade_smile.xml"),
            }
        return _Detectors._cache


def _largest_face(gray, scale_min: int = 32):
    face_c = _Detectors.get()["face"]
    if face_c is None:
        return None
    faces = face_c.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(scale_min, scale_min))
    if len(faces) == 0:
        return None
    return max(faces, key=lambda f: f[2] * f[3])


def score_frame(image, sharp_norm: float) -> Tuple[float, Optional[tuple]]:
    """Skor 0..~1 untuk satu frame kandidat. Return (skor, kotak_wajah)."""
    det = _Detectors.get()
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]

    brightness = float(gray.mean())
    bright_score = 1.0 - min(1.0, abs(brightness - 125.0) / 125.0)

    face = _largest_face(gray)
    face_score = eye_bonus = smile_bonus = 0.0
    if face is not None:
        fx, fy, fw, fh = face
        area_ratio = (fw * fh) / float(w * h)
        face_score = 0.45 + 0.55 * min(1.0, area_ratio / 0.05)
        # Wajah di area atas-tengah frame lebih enak untuk thumbnail
        cy = (fy + fh / 2.0) / h
        face_score *= 1.0 if 0.15 <= cy <= 0.6 else 0.8

        roi = gray[fy:fy + fh, fx:fx + fw]
        if det["eye"] is not None:
            eyes = det["eye"].detectMultiScale(roi[: int(fh * 0.62)], 1.1, 5, minSize=(max(8, fw // 10), max(8, fw // 10)))
            eye_bonus = 1.0 if len(eyes) >= 2 else 0.0           # mata terbuka (hindari frame berkedip)
        if det["smile"] is not None:
            smiles = det["smile"].detectMultiScale(roi[int(fh * 0.55):], 1.7, 18, minSize=(max(12, fw // 5), max(8, fw // 10)))
            smile_bonus = 1.0 if len(smiles) > 0 else 0.0         # ekspresi hidup

    score = (0.30 * sharp_norm + 0.12 * bright_score + 0.40 * face_score
             + 0.10 * eye_bonus + 0.08 * smile_bonus)
    return score, (None if face is None else (int(face[0]), int(face[1]), int(face[2]), int(face[3])))


class ThumbnailGenerator:

    # ------------------------------------------------------------------ pemilihan frame
    @staticmethod
    def pick_best_frame(scan_input: str, tmp_dir: Path, duration: float, offset: float = 0.0,
                        vf_prefix: str = "") -> Tuple[float, bool]:
        """Pindai beberapa detik pertama klip. `offset` = posisi awal klip di dalam file (untuk video sumber).
        Return (detik_terbaik_relatif_terhadap_awal_klip, ada_wajah)."""
        cand_dir = tmp_dir / "cands"
        cand_dir.mkdir(parents=True, exist_ok=True)
        scan_len = max(0.4, min(SCAN_SECONDS, duration - SCAN_START - 0.1))
        vf = (vf_prefix + "," if vf_prefix else "") + f"fps={SCAN_FPS},scale=405:-2"
        cmd = [get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error",
               "-ss", f"{offset + SCAN_START:.3f}", "-t", f"{scan_len:.2f}", "-i", str(Path(scan_input).resolve()),
               "-vf", vf, "-q:v", "4", str(cand_dir / "c_%03d.jpg")]
        res = run_process(cmd, timeout=180)
        frames = sorted(cand_dir.glob("c_*.jpg"))
        if res.returncode != 0 or not frames:
            logger.warning(f"Gagal mengekstrak frame kandidat thumbnail: {res.stderr.strip()[-200:]}")
            return min(0.5, max(0.0, duration / 2)), False

        images = [_read_image(f) for f in frames]
        sharp = []
        for img in images:
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img is not None else None
            sharp.append(float(cv2.Laplacian(gray, cv2.CV_64F).var()) if gray is not None else 0.0)
        max_sharp = max(sharp) or 1.0

        best_i, best_score, best_face = 0, -1.0, False
        n = len(images)
        for i, img in enumerate(images):
            if img is None:
                continue
            score, face = score_frame(img, sharp[i] / max_sharp)
            score += 0.05 * (1.0 - i / max(1, n))          # sedikit utamakan detik-detik awal
            if score > best_score:
                best_i, best_score, best_face = i, score, face is not None
        return SCAN_START + best_i / float(SCAN_FPS), best_face

    @staticmethod
    def extract_base_frame(video_path: str, base_out: Path, tmp_dir: Path, clip_duration: float,
                           frame_time: float = None, source: dict = None) -> float:
        """Simpan frame dasar 1080x1920 BERSIH (tanpa subtitle/teks) ke base_out. Return detik frame yang dipilih.

        source = {"path": video_sumber, "offset": detik_awal_klip, "crop": filter_crop} -> frame diambil dari video
        sumber (bebas subtitle). Tanpa source, frame diambil dari klip hasil render (subtitle ikut terlihat)."""
        ffmpeg = get_ffmpeg()
        if source:
            scan_input, offset = source["path"], float(source["offset"])
            vf_prefix = source["crop"]
            final_vf = f"{source['crop']},scale={PLAY_W}:{PLAY_H}:flags=lanczos,setsar=1"
        else:
            scan_input, offset, vf_prefix = video_path, 0.0, ""
            final_vf = f"scale={PLAY_W}:{PLAY_H}:flags=lanczos,setsar=1"

        if frame_time is None:
            frame_time, _ = ThumbnailGenerator.pick_best_frame(scan_input, tmp_dir, clip_duration, offset, vf_prefix)
        frame_time = max(0.0, min(frame_time, max(0.0, clip_duration - 0.1)))

        Path(base_out).parent.mkdir(parents=True, exist_ok=True)
        res = run_process([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{offset + frame_time:.3f}",
                           "-i", str(Path(scan_input).resolve()), "-vf", final_vf, "-frames:v", "1", "-q:v", "3",
                           str(Path(base_out).resolve())], timeout=90)
        if res.returncode != 0 or not Path(base_out).exists():
            raise RuntimeError(f"Gagal mengambil frame thumbnail: {res.stderr.strip()[-300:]}")
        return frame_time

    # ------------------------------------------------------------------ komposisi
    @staticmethod
    def _layout_text(text: str, max_width: int, uppercase: bool = True) -> Tuple[int, List[str]]:
        """Pilih ukuran font terbesar yang membuat teks muat dalam <= 3 baris."""
        text = ass_escape(text.upper() if uppercase else text).strip()
        for fs in (150, 135, 120, 108, 96, 88):
            max_chars = max(6, int(max_width / est_char_width(fs, uppercase)))
            lines = textwrap.wrap(text, width=max_chars, break_long_words=False) or [text]
            if len(lines) <= 3 and max(len(l) for l in lines) * est_char_width(fs, uppercase) <= max_width * 1.02:
                return fs, lines
        fs = 80
        max_chars = max(6, int(max_width / est_char_width(fs, uppercase)))
        return fs, (textwrap.wrap(text, width=max_chars, break_long_words=False) or [text])[:4]

    @staticmethod
    def _compose_ass(lines: List[str], font_size: int, style: SubtitleStyle, keywords: List[str],
                     at_top: bool) -> str:
        hl = ass_tag_color(style.highlight_color)
        base = ass_tag_color(style.text_color)
        kw_words = {w.upper() for kw in (keywords or []) for w in kw.split() if len(w) >= 4}

        any_hit = any(w.strip(".,!?").upper() in kw_words for line in lines for w in line.split())
        rendered = []
        for li, line in enumerate(lines):
            parts = []
            for w in line.split():
                hit = w.strip(".,!?").upper() in kw_words
                if hit or (not any_hit and li == len(lines) - 1):      # tanpa kata kunci: sorot baris terakhir
                    parts.append(f"{{\\1c{hl}}}{w}{{\\1c{base}}}")
                else:
                    parts.append(w)
            rendered.append(" ".join(parts))

        x = PLAY_W // 2
        y = 190 if at_top else PLAY_H - 250
        an = 8 if at_top else 2
        text = f"{{\\an{an}\\pos({x},{y})\\1c{base}\\bord{max(8, round(font_size * 0.11))}\\shad4}}" + "\\N".join(rendered)
        header = SubtitleRenderer._header(style)
        return header + f"Dialogue: 0,{ass_time(0)},{ass_time(10)},Dynamic,,0,0,0,,{text}\n"

    @staticmethod
    def _apply_gradient(image, at_top: bool):
        h = image.shape[0]
        span = int(h * (0.50 if at_top else 0.55))
        alpha = np.zeros((h, 1), dtype=np.float32)
        ramp = np.linspace(0.78, 0.0, span, dtype=np.float32)
        if at_top:
            alpha[:span, 0] = ramp
        else:
            alpha[h - span:, 0] = ramp[::-1]
        graded = image.astype(np.float32) * (1.0 - alpha[:, :, None])
        return np.clip(graded, 0, 255).astype(np.uint8)

    # ------------------------------------------------------------------ API utama
    @staticmethod
    def compose(base_path: str, output_path: str, title_text: str, keywords: List[str] = None,
                settings: dict = None, layout: str = "auto", seed: int = 0, palette: str = "auto",
                overrides: dict = None) -> dict:
        """Susun thumbnail dari frame dasar bersih: tata letak + palet + stiker + watermark (semua lokal, tanpa AI).

        layout 'auto' => dipilih dari seed (klip berurutan mendapat gaya berbeda). Return
        {"face": bool, "layout": kunci, "palette": kunci, "assets": [nama file asset yang dipakai]}."""
        settings = settings or {}
        style = SubtitleStyle.from_settings(settings)
        image = _read_image(Path(base_path))
        if image is None:
            raise RuntimeError("Frame dasar thumbnail tidak bisa dibaca.")
        if image.shape[1] != PLAY_W or image.shape[0] != PLAY_H:
            image = cv2.resize(image, (PLAY_W, PLAY_H), interpolation=cv2.INTER_LANCZOS4)

        layout_key, pal_key = resolve_variant(layout, palette, seed)
        gray = cv2.cvtColor(cv2.resize(image, None, fx=0.5, fy=0.5), cv2.COLOR_BGR2GRAY)
        face = _largest_face(gray, scale_min=40)
        face_rect = None if face is None else tuple(int(v * 2) for v in face)       # kembali ke koordinat 1080x1920
        use_assets = bool(settings.get("thumbnail_use_assets", True))
        ctx = Ctx(text=title_text or " ", keywords=keywords or [], style=style, pal=dict(PALETTES[pal_key]),
                  rng=random.Random(int(seed) * 7919 + 13), lib=AssetLibrary(settings), use_assets=use_assets,
                  face=face_rect, ov=merge_overrides(overrides_from_settings(settings), overrides))
        canvas = LAYOUT_FUNCS[layout_key](ctx, image)
        apply_frame(ctx, canvas)
        apply_watermark(ctx, canvas, settings)

        tmp_dir = Path(tempfile.mkdtemp(prefix="thumb_", dir=str(TEMP_DIR)))
        try:
            _write_png(tmp_dir / "canvas.png", canvas)
            (tmp_dir / "thumb.ass").write_text(ass_header(style) + "\n".join(ctx.events) + "\n", encoding="utf-8")
            out = Path(output_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            res = run_process([get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-i", "canvas.png",
                               "-vf", "ass=thumb.ass" + fontsdir_option(), "-frames:v", "1", "-q:v", "2",
                               str(out.resolve())], cwd=str(tmp_dir), timeout=60)
            if res.returncode != 0 or not out.exists():
                raise RuntimeError(f"Gagal membakar teks thumbnail: {res.stderr.strip()[-300:]}")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        return {"face": face is not None, "layout": layout_key, "palette": pal_key, "assets": list(ctx.used_assets)}

    @staticmethod
    def generate(video_path: str, output_path: str, title_text: str, keywords: List[str] = None,
                 settings: dict = None, frame_time: float = None, source: dict = None,
                 base_path: str = None, layout: str = "auto", seed: int = 0, palette: str = "auto",
                 overrides: dict = None) -> dict:
        """Buat thumbnail JPG siap unggah.

        - base_path ada di disk  -> pakai frame dasar bersih itu (cepat, tanpa memindai ulang video).
        - selain itu             -> pilih frame terbaik (dari `source` bila ada, kalau tidak dari video_path)
                                    lalu simpan ke base_path (jika diberikan) untuk pemakaian ulang."""
        tmp_dir = Path(tempfile.mkdtemp(prefix="thumbbase_", dir=str(TEMP_DIR)))
        try:
            if base_path and Path(base_path).exists():
                base, used_time = Path(base_path), (frame_time or 0.0)
            else:
                if source and not Path(source["path"]).exists():
                    source = None                                  # video mentah sudah dihapus -> pakai klip render
                info = VideoInspector.inspect(video_path)
                base = Path(base_path) if base_path else tmp_dir / "base.jpg"
                used_time = ThumbnailGenerator.extract_base_frame(
                    video_path, base, tmp_dir, float(info.get("duration") or 0.0), frame_time, source)
            info_c = ThumbnailGenerator.compose(str(base), output_path, title_text, keywords, settings,
                                                layout=layout, seed=seed, palette=palette, overrides=overrides)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

        logger.info(f"Thumbnail dibuat: {Path(output_path).name} (frame {used_time:.2f}s, gaya {info_c['layout']}/{info_c['palette']})")
        return {"path": str(output_path), "frame_time": round(used_time, 3), **info_c, "seed": int(seed)}

    @staticmethod
    def latest_base_frame(search_dir: str) -> Optional[Path]:
        """Frame dasar klip terbaru (…/_assets/*_base.jpg) di folder output, agar pratinjau memakai gambar sungguhan."""
        try:
            files = sorted(Path(search_dir).rglob("_assets/*_base.jpg"), key=lambda p: p.stat().st_mtime, reverse=True)
            return files[0] if files else None
        except OSError:
            return None

    @staticmethod
    def preview(output_path: str, title_text: str, settings: dict, layout: str = "auto", seed: int = 0,
                overrides: dict = None, base_frame: str = None) -> dict:
        """Pratinjau gaya thumbnail. Memakai `base_frame` (frame klip sungguhan) bila diberikan, kalau tidak gambar contoh."""
        if base_frame and Path(base_frame).exists():
            return ThumbnailGenerator.compose(str(base_frame), output_path, title_text, ["bitcoin", "uang"], settings,
                                              layout=layout, seed=seed, overrides=overrides)
        rng = random.Random(int(seed) + 5)
        base = gradient_background(PLAY_W, PLAY_H, "#3A4A66", "#141B2A", rng)
        cv2.ellipse(base, (PLAY_W // 2, 760), (230, 290), 0, 0, 360, (150, 175, 205), -1, cv2.LINE_AA)
        cv2.ellipse(base, (PLAY_W // 2, 1500), (420, 520), 0, 180, 360, (120, 150, 185), -1, cv2.LINE_AA)
        tmp = Path(tempfile.mkdtemp(prefix="thumbprev_", dir=str(TEMP_DIR)))
        try:
            _write_png(tmp / "sample.png", base)
            return ThumbnailGenerator.compose(str(tmp / "sample.png"), output_path, title_text, ["bitcoin", "uang"],
                                              settings, layout=layout, seed=seed, overrides=overrides)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
