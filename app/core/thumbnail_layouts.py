"""Mesin tata letak thumbnail (100% lokal, tanpa AI/token).

Setiap klip mendapat kombinasi tata letak + palet warna + letak stiker yang berbeda (ditentukan `seed`), terinspirasi
galeri template thumbnail (bingkai warna, judul bertumpuk, pita diagonal, badge, neon). Bahan yang dipakai:
frame klip + asset di folder asset (latar/stiker/badge/bingkai milik pengguna atau hasil AI) + bentuk bawaan.

Teks digambar oleh libass (FFmpeg) pada tahap akhir; modul ini hanya menyiapkan kanvas gambar dan daftar event ASS.
"""
import math
import random
import re
import textwrap
from pathlib import Path
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import cv2
import numpy as np

from app.core.subtitle_renderer import (
    PLAY_H as H, PLAY_W as W, SubtitleStyle, ass_escape, ass_tag_color, ass_time, est_char_width, is_heavy_font,
)
from app.core.thumbnail_assets import (
    PALETTES, PALETTE_KEYS, AssetLibrary, cover_resize, gradient_background, hex_to_bgr, read_image, shape_arrow,
    shape_burst, shape_pill, shape_play, shape_sparkle, to_bgra,
)

LAYOUTS = {
    "classic": "Klasik (teks + gradasi)",
    "colorblock": "Bingkai warna",
    "stacked": "Judul bertumpuk",
    "ribbon": "Pita diagonal",
    "badge": "Badge ledakan",
    "neon": "Neon gelap",
}
LAYOUT_KEYS = list(LAYOUTS)
WATERMARK_POSITIONS = {
    "top_left": "Kiri atas", "top_center": "Tengah atas", "top_right": "Kanan atas",
    "bottom_left": "Kiri bawah", "bottom_center": "Tengah bawah", "bottom_right": "Kanan bawah",
}
Rect = Tuple[int, int, int, int]


def resolve_variant(layout: str, palette: str, seed: int) -> Tuple[str, str]:
    """Tentukan tata letak & palet. 'auto' => bervariasi per seed; seed berurutan selalu menghasilkan gaya berbeda."""
    seed = int(seed or 0)
    if layout not in LAYOUTS:
        layout = LAYOUT_KEYS[seed % len(LAYOUT_KEYS)]
    if palette not in PALETTES:
        palette = PALETTE_KEYS[(seed * 3 + seed // len(LAYOUT_KEYS)) % len(PALETTE_KEYS)]
    return layout, palette


def merge_overrides(global_ov: Optional[dict], clip_ov: Optional[dict]) -> dict:
    """Gabungkan pengaturan tetap dari Settings dengan pengaturan manual per klip.
    Nilai klip 'auto'/kosong berarti mengikuti pengaturan tetap Settings (atau otomatis bila itu juga kosong)."""
    out = {k: v for k, v in (global_ov or {}).items() if v not in (None, "", "auto")}
    for k, v in (clip_ov or {}).items():
        if v not in (None, "", "auto"):
            out[k] = v                            # 'auto'/kosong per klip -> tetap ikut pengaturan Settings
    return out


def overrides_from_settings(settings: dict) -> dict:
    return {"sticker": (settings.get("thumbnail_fixed_sticker") or "").strip() or None,
            "background": (settings.get("thumbnail_fixed_background") or "").strip() or None}


@dataclass
class Ctx:
    text: str
    keywords: List[str]
    style: SubtitleStyle
    pal: dict
    rng: random.Random
    lib: AssetLibrary
    use_assets: bool
    face: Optional[Rect]                      # kotak wajah pada gambar dasar (koordinat 1080x1920)
    events: List[str] = field(default_factory=list)
    occupied: List[Rect] = field(default_factory=list)
    subject: Optional[Rect] = None            # area subjek pada kanvas akhir (dihindari stiker)
    used_assets: List[str] = field(default_factory=list)
    ov: dict = field(default_factory=dict)    # pengaturan manual (lihat merge_overrides)

    def color(self, key: str) -> str:
        """Warna teks 'head'/'hl': override manual bila ada, kalau tidak dari palet."""
        return self.ov.get(f"{key}_color") or self.pal[key]

    def subject_rect(self) -> Rect:
        if self.subject:
            return self.subject
        if self.face:
            return self.face
        return (300, 280, 480, 760)


# ------------------------------------------------------------------------------------------------
# Util warna & geometri
# ------------------------------------------------------------------------------------------------
def luminance(hex_color: str) -> float:
    b, g, r = hex_to_bgr(hex_color)
    return 0.299 * r + 0.587 * g + 0.114 * b


def _intersects(a: Rect, b: Rect, pad: int = 0) -> bool:
    return not (a[0] + a[2] + pad <= b[0] or b[0] + b[2] + pad <= a[0] or a[1] + a[3] + pad <= b[1] or b[1] + b[3] + pad <= a[1])


def _expand(r: Rect, f: float) -> Rect:
    x, y, w, h = r
    return int(x - w * f), int(y - h * f), int(w * (1 + 2 * f)), int(h * (1 + 2 * f))


# ------------------------------------------------------------------------------------------------
# Komposit gambar
# ------------------------------------------------------------------------------------------------
def paste(canvas, rgba, x: int, y: int, opacity: float = 1.0) -> None:
    """Tempel BGRA ke kanvas BGR dengan alpha blending; aman untuk posisi di luar tepi."""
    h, w = rgba.shape[:2]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(canvas.shape[1], x + w), min(canvas.shape[0], y + h)
    if x1 <= x0 or y1 <= y0:
        return
    src = rgba[y0 - y:y1 - y, x0 - x:x1 - x].astype(np.float32)
    alpha = (src[:, :, 3:4] / 255.0) * float(opacity)
    dst = canvas[y0:y1, x0:x1].astype(np.float32)
    canvas[y0:y1, x0:x1] = np.clip(src[:, :, :3] * alpha + dst * (1 - alpha), 0, 255).astype(np.uint8)


def rotate_rgba(rgba, angle: float):
    """Putar BGRA (derajat, positif = berlawanan arah jarum jam) dengan kanvas diperbesar agar tidak terpotong."""
    if abs(angle) < 0.5:
        return rgba
    h, w = rgba.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    cos, sin = abs(m[0, 0]), abs(m[0, 1])
    nw, nh = int(h * sin + w * cos), int(h * cos + w * sin)
    m[0, 2] += nw / 2 - w / 2
    m[1, 2] += nh / 2 - h / 2
    return cv2.warpAffine(rgba, m, (nw, nh), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0, 0))


def scale_to_width(rgba, width: int, max_h: Optional[int] = None):
    h, w = rgba.shape[:2]
    s = width / float(w)
    if max_h and h * s > max_h:
        s = max_h / float(h)
    return cv2.resize(rgba, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)


def paste_center(canvas, rgba, cx: int, cy: int, angle: float = 0.0, shadow: bool = True, opacity: float = 1.0) -> Rect:
    img = rotate_rgba(rgba, angle)
    h, w = img.shape[:2]
    x, y = int(cx - w / 2), int(cy - h / 2)
    if shadow:
        sh = np.zeros_like(img)
        sh[:, :, 3] = (cv2.GaussianBlur(img[:, :, 3], (0, 0), 9).astype(np.float32) * 0.55).astype(np.uint8)
        paste(canvas, sh, x + 8, y + 12, opacity)
    paste(canvas, img, x, y, opacity)
    return x, y, w, h


def rounded_mask(w: int, h: int, radius: int):
    ss = 2
    m = np.zeros((h * ss, w * ss), np.uint8)
    r = radius * ss
    cv2.rectangle(m, (r, 0), (w * ss - r, h * ss), 255, -1)
    cv2.rectangle(m, (0, r), (w * ss, h * ss - r), 255, -1)
    for cx, cy in ((r, r), (w * ss - r, r), (r, h * ss - r), (w * ss - r, h * ss - r)):
        cv2.circle(m, (cx, cy), r, 255, -1, cv2.LINE_AA)
    return cv2.resize(m, (w, h), interpolation=cv2.INTER_AREA)


def photo_inset(canvas, base, rect: Rect, radius: int, border_color: str, border: int, face: Optional[Rect],
                zoom: float = 1.1) -> Optional[Rect]:
    """Tempel frame (cover-crop mengikuti wajah) ke dalam bingkai bulat bergaris tepi. Return posisi wajah di kanvas."""
    x, y, w, h = rect
    bh, bw = base.shape[:2]
    fx, fy = ((face[0] + face[2] / 2) / bw, (face[1] + face[3] / 2) / bh) if face else (0.5, 0.36)
    scale = max(w / bw, h / bh) * zoom
    nw, nh = int(bw * scale), int(bh * scale)
    resized = cv2.resize(base, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
    ox = int(np.clip(fx * nw - w / 2, 0, nw - w))
    oy = int(np.clip(fy * nh - h * 0.42, 0, nh - h))
    crop = resized[oy:oy + h, ox:ox + w]

    # bayangan + garis tepi + isi foto
    outer = rounded_mask(w + 2 * border, h + 2 * border, radius + border)
    shadow = np.zeros((h + 2 * border, w + 2 * border, 4), np.uint8)
    shadow[:, :, 3] = (cv2.GaussianBlur(outer, (0, 0), 14).astype(np.float32) * 0.6).astype(np.uint8)
    paste(canvas, shadow, x - border + 6, y - border + 14)
    frame = np.zeros((h + 2 * border, w + 2 * border, 4), np.uint8)
    frame[:, :, :3] = hex_to_bgr(border_color)
    frame[:, :, 3] = outer
    paste(canvas, frame, x - border, y - border)
    inner = np.dstack([crop, rounded_mask(w, h, radius)])
    paste(canvas, inner, x, y)
    if not face:
        return None
    sc_x, sc_y = nw / bw, nh / bh
    return (int(x + face[0] * sc_x - ox), int(y + face[1] * sc_y - oy), int(face[2] * sc_x), int(face[3] * sc_y))


def darken(img, amount: float):
    return np.clip(img.astype(np.float32) * (1.0 - amount), 0, 255).astype(np.uint8)


def vertical_gradient(img, top: float = 0.0, bottom: float = 0.0, span: float = 0.5):
    """Gelapkan tepi atas/bawah (0..1) dengan gradasi sepanjang `span` tinggi gambar."""
    h = img.shape[0]
    n = int(h * span)
    alpha = np.zeros((h, 1), np.float32)
    ramp = np.linspace(1.0, 0.0, n, dtype=np.float32)
    alpha[:n, 0] = np.maximum(alpha[:n, 0], ramp * top)
    alpha[h - n:, 0] = np.maximum(alpha[h - n:, 0], ramp[::-1] * bottom)
    return np.clip(img.astype(np.float32) * (1.0 - alpha[:, :, None]), 0, 255).astype(np.uint8)


# ------------------------------------------------------------------------------------------------
# Teks (ASS)
# ------------------------------------------------------------------------------------------------
def fit_text(text: str, max_w: int, max_lines: int, uppercase: bool,
             sizes=(170, 150, 134, 120, 106, 94, 84)) -> Tuple[int, List[str]]:
    text = ass_escape(text.upper() if uppercase else text).strip() or " "
    for fs in sizes:
        chars = max(5, int(max_w / est_char_width(fs, uppercase)))
        lines = textwrap.wrap(text, width=chars, break_long_words=False) or [text]
        if len(lines) <= max_lines and max(len(l) for l in lines) * est_char_width(fs, uppercase) <= max_w * 1.02:
            return fs, lines
    fs = sizes[-1]
    chars = max(5, int(max_w / est_char_width(fs, uppercase)))
    return fs, (textwrap.wrap(text, width=chars, break_long_words=False) or [text])[:max_lines]


def ass_header(style: SubtitleStyle) -> str:
    bold = 0 if is_heavy_font(style.font_name) else -1
    return (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {W}\nPlayResY: {H}\nWrapStyle: 2\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding\n"
        f"Style: Head,{style.font_name},100,&H00FFFFFF,&H000000FF,&H00000000,&H96000000,{bold},0,0,0,100,100,0,0,1,8,4,2,20,20,0,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )


def _color_lines(ctx: Ctx, lines: List[str], mode: str) -> List[str]:
    base, hl = ass_tag_color(ctx.color("head")), ass_tag_color(ctx.color("hl"))
    if mode == "alternate":
        return [f"{{\\1c{hl if i % 2 else base}}}{line}" for i, line in enumerate(lines)]
    kw = {w.upper() for k in (ctx.keywords or []) for w in str(k).split() if len(w) >= 4}
    any_hit = any(w.strip(".,!?").upper() in kw for line in lines for w in line.split())
    out = []
    for li, line in enumerate(lines):
        parts = []
        for w in line.split():
            hit = w.strip(".,!?").upper() in kw
            parts.append(f"{{\\1c{hl}}}{w}{{\\1c{base}}}" if (hit or (not any_hit and li == len(lines) - 1)) else w)
        out.append(" ".join(parts))
    return out


def add_text(ctx: Ctx, lines: List[str], fs: int, x: int, y: int, an: int = 8, mode: str = "keywords",
             frz: float = 0.0, glow: Optional[str] = None, outline: Optional[str] = None, register: bool = True) -> Rect:
    """Tambahkan blok teks judul. an: 8 = atas-tengah, 2 = bawah-tengah, 5 = tengah. Return kotak teks (perkiraan)."""
    dark = bool(ctx.pal.get("dark_text"))
    bord = max(5, round(fs * (0.045 if dark else 0.11)))
    oc = ass_tag_color(outline or ctx.pal["outline"])
    base = ass_tag_color(ctx.color("head"))
    body = "\\N".join(_color_lines(ctx, lines, mode))
    rot = f"\\frz{frz:.1f}" if abs(frz) > 0.1 else ""
    if glow:                                    # lapisan cahaya neon di bawah teks
        ctx.events.append(
            f"Dialogue: 1,{ass_time(0)},{ass_time(10)},Head,,0,0,0,,"
            f"{{\\an{an}\\pos({x},{y})\\fs{fs}{rot}\\1a&HFF&\\3c{ass_tag_color(glow)}\\3a&H55&\\bord{round(fs * 0.22)}\\blur16\\shad0}}"
            + "\\N".join(re.sub(r"\{[^}]*\}", "", l) for l in lines))
    ctx.events.append(
        f"Dialogue: 2,{ass_time(0)},{ass_time(10)},Head,,0,0,0,,"
        f"{{\\an{an}\\pos({x},{y})\\fs{fs}{rot}\\1c{base}\\3c{oc}\\bord{bord}\\shad{0 if dark else 4}}}{body}")
    width = int(max(len(l) for l in lines) * est_char_width(fs, ctx.style.uppercase))
    height = int(len(lines) * fs * 1.1)
    left = x - width // 2
    top = y if an == 8 else (y - height if an == 2 else y - height // 2)
    rect = (left, top, width, height)
    if register:
        ctx.occupied.append(rect)
    return rect


def add_label(ctx: Ctx, text: str, cx: int, cy: int, max_w: int, color: str, outline: str, frz: float = 0.0) -> None:
    """Teks pendek di tengah badge."""
    fs = int(max(36, min(110, max_w / max(2.0, len(text) * 0.74))))
    rot = "\\frz%.1f" % frz if abs(frz) > 0.1 else ""
    ctx.events.append(
        f"Dialogue: 3,{ass_time(0)},{ass_time(10)},Head,,0,0,0,,"
        f"{{\\an5\\pos({cx},{cy})\\fs{fs}\\1c{ass_tag_color(color)}\\3c{ass_tag_color(outline)}"
        f"\\bord{max(3, fs // 14)}\\shad0{rot}}}{ass_escape(text)}")


def short_tag(text: str, keywords: List[str]) -> str:
    """Teks pendek untuk badge: angka/satuan dari judul (mis. '100 JUTA'), kalau tidak ada kata kunci utama."""
    m = re.search(r"\d[\d.,]*\s*(?:juta|ribu|miliar|triliun|persen|%|x|kali|tips|cara|langkah|rahasia)?", text, re.I)
    if m and m.group(0).strip():
        tag = m.group(0).strip()
    elif keywords:
        tag = str(keywords[0])
    else:
        tag = "VIRAL"
    return ass_escape(tag.upper())[:12]


# ------------------------------------------------------------------------------------------------
# Stiker / badge / watermark
# ------------------------------------------------------------------------------------------------
def _slots(ctx: Ctx, size: int) -> List[Tuple[int, int]]:
    subject = _expand(ctx.subject_rect(), 0.12)
    cands = []
    for cx in (size // 2 + 30, W // 2, W - size // 2 - 30):
        for cy in (size // 2 + 90, 640, 1050, 1450, H - size // 2 - 90):
            box = (cx - size // 2, cy - size // 2, size, size)
            if any(_intersects(box, o, 12) for o in ctx.occupied) or _intersects(box, subject):
                continue
            cands.append((cx, cy))
    return cands


def _library_rgba(ctx: Ctx, category: str):
    if not ctx.use_assets:
        return None, None
    p = ctx.lib.pick(category, ctx.rng, exclude=ctx.used_assets)
    if not p:
        return None, None
    img = AssetLibrary.load(p, rgba=True)
    if img is None:
        return None, None
    ctx.used_assets.append(p.name)
    return img, p.name


def _load_path_rgba(path: str):
    try:
        return AssetLibrary.load(Path(path), rgba=True)
    except Exception:
        return None


def decorate(ctx: Ctx, canvas, count: int = 2, size: int = 340) -> None:
    """Tempel 1-2 stiker di slot kosong (menghindari wajah & teks). Pengaturan manual:
    sticker = 'none' | path gambar; sticker_pos = (x, y) relatif 0-1; sticker_size (px); sticker_angle (derajat)."""
    ov = ctx.ov
    choice = ov.get("sticker") or "auto"
    if choice == "none":
        return
    custom = _load_path_rgba(choice) if choice != "auto" else None
    if custom is not None:
        count = 1                                   # ikon pilihan pengguna menggantikan dekorasi otomatis
        ctx.used_assets.append(Path(choice).name)
    acc, hl = ctx.pal["accent"], ctx.pal["hl"]
    if luminance(acc) < 60:                         # aksen gelap (mis. #111) tidak terlihat sebagai stiker
        acc = hl
    for i in range(count):
        manual = i == 0
        sz = int(ov.get("sticker_size") or size) if manual else size
        pos = ov.get("sticker_pos") if manual else None
        if pos:
            cx, cy = int(float(pos[0]) * W), int(float(pos[1]) * H)
        else:
            slots = _slots(ctx, sz)
            if not slots:
                if custom is None:
                    return
                slots = [(W - sz // 2 - 40, H - sz // 2 - 120)]
            cx, cy = ctx.rng.choice(slots)
        angle = ctx.rng.uniform(-14, 14)
        if manual and ov.get("sticker_angle") is not None:
            angle = float(ov["sticker_angle"])
        elif custom is not None:
            angle = 0.0
        art = custom if (custom is not None and manual) else _library_rgba(ctx, "overlays")[0]
        if art is not None:
            sticker = scale_to_width(art, int(sz * (1.0 if custom is not None else ctx.rng.uniform(0.85, 1.15))),
                                     max_h=int(sz * 1.4))
        else:
            options = ["arrow", "sparkle", "play"] if i == 0 else ["sparkle", "burst", "play", "arrow"]
            options = [k for k in options if f"shape:{k}" not in ctx.used_assets] or options
            kind = ctx.rng.choice(options)
            ctx.used_assets.append(f"shape:{kind}")
            if kind == "arrow":
                sticker = shape_arrow(acc, int(sz * 1.05), int(sz * 0.75))
                if not (manual and ov.get("sticker_angle") is not None):
                    sj = ctx.subject_rect()
                    dx, dy = (sj[0] + sj[2] / 2) - cx, (sj[1] + sj[3] / 2) - cy
                    angle = -math.degrees(math.atan2(dy, dx))
            elif kind == "burst":
                sticker = shape_burst(acc, int(sz * 0.8), spikes=ctx.rng.choice([12, 16, 20]))
            elif kind == "play":
                sticker = shape_play(acc, int(sz * 0.62))
            else:
                sticker = shape_sparkle(hl if i else acc, int(sz * 0.55))
        box = paste_center(canvas, sticker, cx, cy, angle)
        ctx.occupied.append(box)


def add_badge(ctx: Ctx, canvas, cx: int, cy: int, size: int = 330, angle: float = 10.0) -> None:
    choice = ctx.ov.get("badge") or "auto"
    if choice == "none":
        return
    tag = ass_escape(str(ctx.ov.get("badge_text") or "").upper())[:14] or short_tag(ctx.text, ctx.keywords)
    art = _load_path_rgba(choice) if choice != "auto" else _library_rgba(ctx, "badges")[0]
    acc = ctx.pal["accent"] if luminance(ctx.pal["accent"]) > 60 else ctx.pal["hl"]
    if art is not None:
        badge = scale_to_width(art, size, max_h=int(size * 1.2))
    elif ctx.rng.random() < 0.5:
        badge = shape_burst(acc, size, spikes=ctx.rng.choice([14, 18]))
    else:
        badge = shape_pill(acc, int(size * 1.3), int(size * 0.42))
    box = paste_center(canvas, badge, cx, cy, angle)
    ctx.occupied.append(box)
    txt_col = "#111111" if luminance(acc) > 140 else "#FFFFFF"
    add_label(ctx, tag, cx, cy, int(min(box[2], box[3] * 2.4) * 0.74), txt_col, "#FFFFFF" if txt_col == "#111111" else "#000000", frz=angle)


def apply_watermark(ctx: Ctx, canvas, settings: dict) -> None:
    """Watermark dari Settings: teks dan/atau logo, posisi & transparansi bisa diatur."""
    if ctx.ov.get("watermark") is False:
        return
    text = (settings.get("thumbnail_watermark_text") or "").strip()
    logo_path = (settings.get("thumbnail_watermark_image") or "").strip()
    if not text and not logo_path:
        return
    pos = settings.get("thumbnail_watermark_position")
    pos = pos if pos in WATERMARK_POSITIONS else "bottom_right"
    try:
        opacity = max(0.1, min(1.0, float(settings.get("thumbnail_watermark_opacity", 75)) / 100.0))
    except (TypeError, ValueError):
        opacity = 0.75
    try:
        size = max(24, min(120, int(settings.get("thumbnail_watermark_size", 46))))
    except (TypeError, ValueError):
        size = 46
    margin = 56
    top = pos.startswith("top")
    align = pos.split("_")[1]
    # perkiraan kotak watermark; bila menabrak judul/stiker, pindah ke sisi vertikal yang berlawanan
    est_w = max(len(text) * size * 0.62 if text else 0, size * 4 if logo_path else 0)
    est_h = (size * 1.4 if text else 0) + (size * 3 + 12 if logo_path else 0)
    est_x = {"left": margin, "center": W / 2 - est_w / 2, "right": W - margin - est_w}[align]

    def _box(is_top: bool) -> Rect:
        return int(est_x), int(margin if is_top else H - margin - est_h), int(est_w), int(est_h)

    if any(_intersects(_box(top), o, 10) for o in ctx.occupied) and not any(_intersects(_box(not top), o, 10) for o in ctx.occupied):
        top = not top
    x = {"left": margin, "center": W // 2, "right": W - margin}[align]
    y_edge = margin + 20 if top else H - margin - 20
    used_h = 0

    if logo_path:
        logo = AssetLibrary.load(Path(logo_path), rgba=True)
        if logo is not None:
            logo = scale_to_width(logo, size * 4, max_h=size * 3)
            lh, lw = logo.shape[:2]
            lx = {"left": x, "center": x - lw // 2, "right": x - lw}[align]
            ly = y_edge if top else y_edge - lh
            paste(canvas, logo, lx, ly, opacity)
            used_h = lh + 12
    if text:
        alpha = f"&H{int((1 - opacity) * 255):02X}&"
        an = {"left": 1, "center": 2, "right": 3}[align] + (6 if top else 0)
        ty = y_edge + used_h if top else y_edge - used_h
        ctx.events.append(
            f"Dialogue: 5,{ass_time(0)},{ass_time(10)},Head,,0,0,0,,"
            f"{{\\an{an}\\pos({x},{ty})\\fs{size}\\1c&HFFFFFF&\\3c&H000000&\\bord{max(3, size // 12)}\\shad2"
            f"\\alpha{alpha}}}{ass_escape(text)}")


def apply_frame(ctx: Ctx, canvas) -> None:
    """Bingkai PNG transparan milik pengguna/AI (folder frames/) ditarik penuh ke seluruh thumbnail."""
    art, _ = _library_rgba(ctx, "frames")
    if art is not None:
        paste(canvas, cv2.resize(art, (W, H), interpolation=cv2.INTER_AREA), 0, 0)


# ------------------------------------------------------------------------------------------------
# Tata letak
# ------------------------------------------------------------------------------------------------
def _text_on_top(ctx: Ctx, base) -> bool:
    if ctx.face is None:
        return True
    return (ctx.face[1] + ctx.face[3] / 2.0) / base.shape[0] > 0.42


def layout_classic(ctx: Ctx, base):
    at_top = _text_on_top(ctx, base)
    canvas = cv2.convertScaleAbs(base, alpha=1.06, beta=3)
    canvas = vertical_gradient(canvas, top=0.78 if at_top else 0.0, bottom=0.0 if at_top else 0.78, span=0.5)
    fs, lines = fit_text(ctx.text, W - 140, 3, ctx.style.uppercase)
    add_text(ctx, lines, fs, W // 2, 190 if at_top else H - 250, 8 if at_top else 2)
    decorate(ctx, canvas, count=1)
    return canvas


def _band_palette(ctx: Ctx, color: str) -> dict:
    """Warna teks yang terbaca di atas pita/latar `color`."""
    if luminance(color) > 140:
        return {**ctx.pal, "head": "#111111", "hl": "#C1121F", "outline": "#FFFFFF", "dark_text": True}
    return {**ctx.pal, "head": "#FFFFFF", "hl": ctx.pal["hl"] if luminance(ctx.pal["hl"]) > 120 else "#FFE600",
            "outline": "#000000", "dark_text": False}


def _background(ctx: Ctx, darken_asset: float = 0.38):
    choice = ctx.ov.get("background") or "auto"
    if choice == "none":
        return gradient_background(W, H, ctx.pal["bg1"], ctx.pal["bg2"], ctx.rng), False
    art = None
    if choice != "auto":
        img = read_image(choice)
        art = to_bgra(img) if img is not None else None
    if art is None:
        art, _ = _library_rgba(ctx, "backgrounds")
    if art is not None:
        return darken(cover_resize(art[:, :, :3], W, H), darken_asset), True
    return gradient_background(W, H, ctx.pal["bg1"], ctx.pal["bg2"], ctx.rng), False


def layout_colorblock(ctx: Ctx, base):
    canvas, from_asset = _background(ctx)
    pal = _band_palette(ctx, ctx.pal["bg1"]) if not from_asset else {**ctx.pal, "dark_text": False,
                                                                     "head": "#FFFFFF", "outline": "#000000"}
    ctx.pal = pal
    fs, lines = fit_text(ctx.text, W - 140, 3, ctx.style.uppercase, sizes=(150, 134, 120, 106, 94, 84))
    add_text(ctx, lines, fs, W // 2, 96, 8)
    top = 96 + int(len(lines) * fs * 1.1) + 40
    rect = (70, max(top, 560), W - 140, H - 70 - max(top, 560))
    face_c = photo_inset(canvas, base, rect, 54, ctx.pal["accent"] if luminance(ctx.pal["accent"]) > 60 else ctx.pal["hl"],
                         16, ctx.face, zoom=ctx.rng.uniform(1.05, 1.25))
    ctx.subject = face_c or (rect[0] + rect[2] // 4, rect[1] + rect[3] // 6, rect[2] // 2, rect[3] // 2)
    decorate(ctx, canvas, count=2, size=330)
    return canvas


def layout_stacked(ctx: Ctx, base):
    canvas = cv2.convertScaleAbs(base, alpha=1.05, beta=0)
    canvas = vertical_gradient(canvas, top=0.80, bottom=0.45, span=0.55)
    fs, lines = fit_text(ctx.text, W - 100, 3, ctx.style.uppercase, sizes=(190, 168, 148, 130, 114, 100, 88))
    add_text(ctx, lines, fs, W // 2, 150, 8, mode="alternate")
    add_badge(ctx, canvas, 230, H - 360, size=380, angle=-8)
    decorate(ctx, canvas, count=2, size=340)
    return canvas


def layout_ribbon(ctx: Ctx, base):
    canvas = vertical_gradient(cv2.convertScaleAbs(base, alpha=1.05, beta=2), top=0.35, bottom=0.25, span=0.3)
    acc = ctx.pal["accent"] if luminance(ctx.pal["accent"]) > 60 else ctx.pal["bg1"]
    tilt = ctx.rng.choice([-1, 1])
    y_left, y_right = (1340, 1190) if tilt > 0 else (1190, 1340)
    band = np.array([(0, y_left), (W, y_right), (W, y_right + 470), (0, y_left + 470)], np.int32)
    layer = np.zeros((H, W, 4), np.uint8)
    stripe = band + np.array([0, -30], np.int32)
    cv2.fillPoly(layer, [stripe], (*hex_to_bgr(ctx.pal["hl"]), 255), lineType=cv2.LINE_AA)
    cv2.fillPoly(layer, [band], (*hex_to_bgr(acc), 255), lineType=cv2.LINE_AA)
    shadow = np.zeros_like(layer)
    shadow[:, :, 3] = (cv2.GaussianBlur(layer[:, :, 3], (0, 0), 16).astype(np.float32) * 0.5).astype(np.uint8)
    paste(canvas, shadow, 0, 14)
    paste(canvas, layer, 0, 0)
    ctx.pal = _band_palette(ctx, acc)
    angle = math.degrees(math.atan2(y_left - y_right, W))           # teks mengikuti kemiringan pita
    fs, lines = fit_text(ctx.text, 900, 3, ctx.style.uppercase, sizes=(128, 116, 104, 94, 84))
    cy = (y_left + y_right) // 2 + 235
    add_text(ctx, lines, fs, W // 2, cy, 5, frz=angle, register=False)
    ctx.occupied.append((0, min(y_left, y_right) - 40, W, 560))
    decorate(ctx, canvas, count=2, size=330)
    return canvas


def layout_badge(ctx: Ctx, base):
    at_top = _text_on_top(ctx, base)
    canvas = cv2.convertScaleAbs(base, alpha=1.06, beta=3)
    canvas = vertical_gradient(canvas, top=0.7 if at_top else 0.0, bottom=0.0 if at_top else 0.8, span=0.5)
    fs, lines = fit_text(ctx.text, W - 140, 3, ctx.style.uppercase)
    add_text(ctx, lines, fs, W // 2, 200 if at_top else H - 240, 8 if at_top else 2)
    bx = W - 230 if ctx.rng.random() < 0.7 else 230
    by = (H - 560) if at_top else 560
    add_badge(ctx, canvas, bx, by, size=400, angle=ctx.rng.choice([-12, 10, 14]))
    decorate(ctx, canvas, count=1, size=320)
    return canvas


def layout_neon(ctx: Ctx, base):
    neon = next((c for c in (ctx.pal["accent"], ctx.pal["hl"], ctx.pal["bg1"]) if luminance(c) > 110), "#00E5FF")
    ctx.pal = {**ctx.pal, "head": "#FFFFFF", "hl": neon, "outline": "#000000", "dark_text": False, "accent": neon}
    bg_choice = ctx.ov.get("background") or "auto"
    canvas = gradient_background(W, H, "#1B1B24", "#050508", ctx.rng)
    if bg_choice not in ("auto", "none"):           # latar pilihan pengguna, digelapkan agar neon tetap menonjol
        img = read_image(bg_choice)
        if img is not None:
            canvas = darken(cover_resize(img, W, H), 0.55)
    rect = (80, 150, W - 160, 1180)
    face_c = photo_inset(canvas, base, rect, 46, neon, 6, ctx.face, zoom=ctx.rng.uniform(1.0, 1.15))
    # cahaya neon di sekeliling bingkai
    glow = np.zeros((H, W), np.uint8)
    cv2.rectangle(glow, (rect[0] - 6, rect[1] - 6), (rect[0] + rect[2] + 6, rect[1] + rect[3] + 6), 255, 10, cv2.LINE_AA)
    glow = cv2.GaussianBlur(glow, (0, 0), 22)
    canvas = np.clip(canvas.astype(np.float32) + (glow[:, :, None] / 255.0) * np.array(hex_to_bgr(neon), np.float32) * 1.5, 0, 255).astype(np.uint8)
    ctx.subject = face_c or (rect[0] + rect[2] // 4, rect[1] + rect[3] // 6, rect[2] // 2, rect[3] // 2)
    fs, lines = fit_text(ctx.text, W - 140, 3, ctx.style.uppercase, sizes=(150, 134, 120, 106, 94, 84))
    add_text(ctx, lines, fs, W // 2, rect[1] + rect[3] + 70, 8, glow=neon)
    decorate(ctx, canvas, count=2, size=300)
    return canvas


LAYOUT_FUNCS = {
    "classic": layout_classic, "colorblock": layout_colorblock, "stacked": layout_stacked,
    "ribbon": layout_ribbon, "badge": layout_badge, "neon": layout_neon,
}
