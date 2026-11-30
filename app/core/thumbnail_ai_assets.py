"""Pembuat ASSET thumbnail dengan AI gambar gratis (Pollinations, tanpa LLM).

Hemat token: prompt disusun LOKAL dari kata kunci video (tanpa memanggil LLM), AI gambar hanya membuat file
asset (latar + stiker) yang disimpan di folder asset. Penyusunan thumbnail tetap 100% lokal.

Bila kuota/izin habis atau jaringan gagal, aplikasi mencatat masa tunggu (cooldown) di `_ai_state.json` dan
thumbnail otomatis memakai asset yang sudah ada, jadi render tidak pernah macet karena AI.

Catatan layanan: endpoint anonim Pollinations dibatasi (kira-kira 1 permintaan per 15 detik); karena itu asset dibuat
berurutan dengan jeda, dan sebaiknya dalam jumlah kecil per project. API key (opsional) bisa diisi di Settings.
"""
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Dict, List, Optional

import cv2
import numpy as np

from app.core.thumbnail_assets import AssetLibrary, chroma_key_green, resolve_assets_dir
from app.utils.logger import logger

ENDPOINT = "https://image.pollinations.ai/prompt/"
STATE_FILE = "_ai_state.json"
ANON_INTERVAL = 16.0          # detik antar permintaan (anonim ~1 per 15 detik)
KEY_INTERVAL = 4.0
REQUEST_TIMEOUT = 150
AI_CAP = 60                   # jumlah maksimum file asset AI di folder; di atas ini tidak membuat lagi
COOLDOWN_RATE = 15 * 60       # 429
COOLDOWN_QUOTA = 6 * 3600     # 401/402/403: kuota/izin habis
COOLDOWN_FAIL = 10 * 60       # gagal berturut-turut

_BG_STYLES = [
    "abstract bold gradient background with light rays",
    "dynamic geometric shapes background, vibrant colors",
    "dark moody background with glowing particles and bokeh",
    "comic pop-art halftone background",
]
_STICKER_STYLES = [
    "bold flat vector sticker icon of {k}, thick white outline, simple shapes, centered",
    "cartoon 3D style icon of {k}, glossy, thick outline, centered",
]
_RUN_LOCK = threading.Lock()


# ------------------------------------------------------------------------------------------------
# Status / cooldown
# ------------------------------------------------------------------------------------------------
def _state_path(root: Path) -> Path:
    return root / STATE_FILE


def load_state(root: Path) -> dict:
    try:
        return json.loads(_state_path(root).read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(root: Path, state: dict) -> None:
    try:
        _state_path(root).write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as e:
        logger.warning(f"Gagal menyimpan status asset AI: {e}")


def cooldown_remaining(root: Path) -> float:
    return max(0.0, float(load_state(root).get("cooldown_until", 0)) - time.time())


def set_cooldown(root: Path, seconds: float, reason: str) -> None:
    st = load_state(root)
    st["cooldown_until"] = time.time() + seconds
    st["last_error"] = reason
    save_state(root, st)


def clear_cooldown(root: Path) -> None:
    st = load_state(root)
    st.pop("cooldown_until", None)
    save_state(root, st)


def describe_state(settings: dict) -> str:
    root = resolve_assets_dir(settings)
    left = cooldown_remaining(root)
    if left > 0:
        st = load_state(root)
        mins = max(1, int(left // 60))
        return f"⏸️ AI istirahat ±{mins} menit ({st.get('last_error', 'kuota/jaringan')}); sementara memakai asset yang ada."
    return "✅ Siap membuat asset AI."


def should_auto_generate(settings: dict) -> tuple:
    """(boleh, alasan). Dipakai pipeline render sebelum membuat asset AI otomatis per project."""
    if (settings.get("thumbnail_asset_mode") or "ai_plus_local") != "ai_plus_local":
        return False, "Mode asset: hanya koleksi lokal (offline)."
    if int(settings.get("thumbnail_ai_per_project", 4) or 0) <= 0:
        return False, "Pembuatan asset AI otomatis dimatikan."
    root = resolve_assets_dir(settings)
    left = cooldown_remaining(root)
    if left > 0:
        return False, f"AI sedang istirahat ({int(left // 60) + 1} menit lagi); memakai asset yang ada."
    if AssetLibrary(settings).ai_count() >= AI_CAP:
        return False, f"Sudah ada {AI_CAP}+ asset AI; memakai koleksi yang ada."
    return True, ""


# ------------------------------------------------------------------------------------------------
# Prompt (lokal, tanpa LLM)
# ------------------------------------------------------------------------------------------------
def build_prompts(keywords: List[str], count: int, rng: Optional[random.Random] = None) -> List[dict]:
    """Susun prompt bergantian latar/stiker dari kata kunci. Tanpa orang, teks, atau logo (aman & hemat)."""
    rng = rng or random.Random()
    kws = [re_clean(k) for k in (keywords or []) if re_clean(k)][:4] or ["success"]
    bg_styles, st_styles = _BG_STYLES[:], _STICKER_STYLES[:]
    rng.shuffle(bg_styles)
    out = []
    for i in range(max(0, count)):
        kw = kws[i % len(kws)]
        if i % 2 == 0:
            style = bg_styles[(i // 2) % len(bg_styles)]
            out.append({"kind": "background", "w": 768, "h": 1344,
                        "prompt": f"{style}, theme: {kw}, vertical composition, no text, no letters, no people, no logo"})
        else:
            style = st_styles[(i // 2) % len(st_styles)].format(k=kw)
            out.append({"kind": "sticker", "w": 768, "h": 768,
                        "prompt": f"{style}, isolated on a solid pure green #00FF00 background, no shadow, no text, no people"})
    return out


def re_clean(text: str) -> str:
    return re.sub(r"[^\w\s-]", " ", str(text or ""), flags=re.UNICODE).strip()[:40]


# ------------------------------------------------------------------------------------------------
# Unduh + simpan
# ------------------------------------------------------------------------------------------------
class AIAssetError(Exception):
    def __init__(self, message: str, cooldown: float = 0.0, fatal: bool = False):
        super().__init__(message)
        self.cooldown = cooldown
        self.fatal = fatal


def _fetch_image(prompt: str, width: int, height: int, seed: int, key: str = "") -> bytes:
    query = {"width": width, "height": height, "nologo": "true", "model": "flux", "seed": seed}
    url = ENDPOINT + urllib.parse.quote(prompt, safe="") + "?" + urllib.parse.urlencode(query)
    headers = {"User-Agent": "ViralCutAI/1.9", "Accept": "image/*"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            data = resp.read()
            if "image" not in ctype and not (data[:2] == b"\xff\xd8" or data[:4] == b"\x89PNG"):
                raise AIAssetError(f"Respons bukan gambar ({ctype or 'tanpa tipe'}).")
            return data
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise AIAssetError("Batas permintaan tercapai (429)", cooldown=COOLDOWN_RATE, fatal=True)
        if e.code in (401, 402, 403):
            raise AIAssetError(f"Kuota/izin AI gambar habis atau ditolak (HTTP {e.code}); isi API key gratis di Settings untuk mencoba lagi", cooldown=COOLDOWN_QUOTA, fatal=True)
        raise AIAssetError(f"HTTP {e.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise AIAssetError(f"Jaringan gagal: {getattr(e, 'reason', e)}")


def _decode(data: bytes):
    arr = np.frombuffer(data, dtype=np.uint8)
    return cv2.imdecode(arr, cv2.IMREAD_COLOR) if arr.size else None


def _save_atomic(path: Path, ext: str, image) -> None:
    ok, buf = cv2.imencode(ext, image, [cv2.IMWRITE_JPEG_QUALITY, 90] if ext == ".jpg" else [])
    if not ok:
        raise AIAssetError("Gagal meng-encode gambar asset.")
    tmp = path.with_suffix(path.suffix + ".tmp")
    buf.tofile(str(tmp))
    os.replace(tmp, path)


def generate_batch(settings: dict, keywords: List[str], count: int,
                   progress_cb: Optional[Callable[[str], None]] = None,
                   cancel_event: Optional[threading.Event] = None) -> Dict:
    """Buat `count` asset AI baru (latar & stiker bergantian). Tidak pernah melempar; hasilnya dilaporkan di dict:
    {saved: [path], errors: [str], stopped: str}. Satu batch berjalan pada satu waktu."""
    result: Dict = {"saved": [], "errors": [], "stopped": ""}
    say = progress_cb or (lambda m: None)
    if not _RUN_LOCK.acquire(blocking=False):
        result["stopped"] = "Pembuatan asset AI lain sedang berjalan."
        return result
    try:
        root = resolve_assets_dir(settings)
        left = cooldown_remaining(root)
        if left > 0:
            result["stopped"] = f"AI sedang istirahat (±{int(left // 60) + 1} menit): {load_state(root).get('last_error', '')}"
            return result
        key = (settings.get("thumbnail_ai_key") or "").strip()
        interval = KEY_INTERVAL if key else ANON_INTERVAL
        rng = random.Random()
        stamp = int(time.time())
        fails = 0
        for i, item in enumerate(build_prompts(keywords, count, rng)):
            if cancel_event is not None and cancel_event.is_set():
                result["stopped"] = "Dibatalkan."
                break
            if i > 0:
                for _ in range(int(interval * 2)):          # jeda yang bisa dibatalkan
                    if cancel_event is not None and cancel_event.is_set():
                        break
                    time.sleep(0.5)
            say(f"Membuat asset AI {i + 1}/{count} ({'latar' if item['kind'] == 'background' else 'stiker'})...")
            try:
                data = _fetch_image(item["prompt"], item["w"], item["h"], rng.randint(1, 10**6), key)
                img = _decode(data)
                if img is None:
                    raise AIAssetError("Gambar dari AI tidak bisa dibaca.")
                if item["kind"] == "background":
                    path = root / "backgrounds" / f"ai_bg_{stamp}_{i}.jpg"
                    _save_atomic(path, ".jpg", img)
                else:
                    keyed = chroma_key_green(img)
                    if keyed is None:
                        raise AIAssetError("Stiker AI tidak punya latar hijau yang bersih, dilewati.")
                    path = root / "overlays" / f"ai_st_{stamp}_{i}.png"
                    _save_atomic(path, ".png", keyed)
                result["saved"].append(str(path))
                fails = 0
            except AIAssetError as e:
                result["errors"].append(str(e))
                logger.warning(f"Asset AI gagal: {e}")
                if e.fatal:
                    set_cooldown(root, e.cooldown, str(e))
                    result["stopped"] = f"{e}. Memakai asset yang ada."
                    break
                fails += 1
                if fails >= 2:
                    set_cooldown(root, COOLDOWN_FAIL, str(e))
                    result["stopped"] = f"Gagal berturut-turut ({e}). Memakai asset yang ada."
                    break
        if result["saved"]:
            st = load_state(root)
            st["generated_total"] = int(st.get("generated_total", 0)) + len(result["saved"])
            if not result["stopped"]:
                st.pop("cooldown_until", None)
            save_state(root, st)
        return result
    finally:
        _RUN_LOCK.release()


def generate_in_background(settings: dict, keywords: List[str], count: int,
                           cancel_event: Optional[threading.Event] = None) -> threading.Thread:
    """Jalankan generate_batch di thread daemon (dipakai pipeline render supaya klip tidak menunggu AI)."""
    t = threading.Thread(target=lambda: generate_batch(settings, keywords, count, cancel_event=cancel_event),
                         name="thumb-ai-assets", daemon=True)
    t.start()
    return t
