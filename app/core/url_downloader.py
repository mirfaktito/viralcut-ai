import importlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from config import DOWNLOADS_DIR
from app.core.source_credit import normalize_source_url
from app.utils.logger import logger
from app.utils.path_manager import get_ffmpeg
from app.utils.settings_manager import SettingsManager

_QUALITY_HEIGHT = {"720p": 720, "1080p": 1080, "best": None}
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_JS_RUNTIME_CANDIDATES = (("deno", "deno"), ("node", "node"), ("bun", "bun"), ("quickjs", "qjs"))


def _build_format(height) -> str:
    """Format yt-dlp: utamakan H.264 (cepat diproses & kompatibel), batasi resolusi agar hemat disk."""
    if not height:
        return "bv*[vcodec^=avc1]+ba[ext=m4a]/bv*+ba/b"
    return (
        f"bv*[height<={height}][vcodec^=avc1]+ba[ext=m4a]/"
        f"bv*[height<={height}]+ba/"
        f"b[height<={height}]/b"
    )


def _detect_js_runtimes() -> dict:
    """YouTube kini butuh JS runtime (Deno direkomendasikan) agar semua format tersedia."""
    for name, exe in _JS_RUNTIME_CANDIDATES:
        path = shutil.which(exe)
        if path:
            return {name: {"path": path}}
    return {}


def _ensure_yt_dlp(progress_cb) -> None:
    """Pastikan modul yt_dlp ada di Python yang sedang menjalankan aplikasi."""
    try:
        importlib.import_module("yt_dlp")
        return
    except ImportError:
        pass

    progress_cb("Modul yt-dlp belum terpasang di Python ini. Memasang otomatis (sekali saja)...")
    logger.warning(f"yt_dlp belum terpasang di {sys.executable}. Mencoba pip install otomatis.")
    cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-U", "yt-dlp[default]"]
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         encoding="utf-8", errors="replace", timeout=600, **kwargs)
    if res.returncode != 0:
        raise RuntimeError(
            "Gagal memasang yt-dlp otomatis.\n"
            f"Jalankan manual di terminal (venv yang sama):\n  {Path(sys.executable).name} -m pip install -U \"yt-dlp[default]\"\n\n"
            f"Detail: {res.stderr.strip()[-400:]}"
        )
    importlib.invalidate_caches()
    importlib.import_module("yt_dlp")


# YouTube kini sering memblokir (HTTP 403) client tertentu yang dipakai yt-dlp. Karena itu unduhan dicoba
# berurutan dengan beberapa "player client" sampai salah satunya berhasil.
# (nama, daftar player_client atau None=bawaan yt-dlp, format khusus atau None=sesuai kualitas)
_YT_ATTEMPTS = [
    ("standar", None, None),
    ("visionos + web_embedded + mweb", ["visionos", "web_embedded", "mweb"], None),
    ("tv_downgraded", ["tv_downgraded"], None),
    ("web_safari", ["web_safari"], None),
    ("android (360p, cadangan terakhir)", ["android"], "18/b[ext=mp4]/b"),
]
_RETRY_HINTS = ("403", "forbidden", "requested format is not available", "sign in", "po token",
                "unable to download video data", "fragment", "http error 5", "timed out", "n challenge")
_COOKIE_BROWSERS = ("chrome", "edge", "firefox", "brave", "opera", "vivaldi", "chromium")
_VIDEO_ID_RE = re.compile(r"(?:youtu\.be/|[?&]v=|/shorts/|/embed/)([\w-]{11})")


_FATAL_HINTS = ("private video", "video unavailable", "this video is not available", "has been removed",
                "members-only", "members only", "live event will begin", "premieres in", "copyright", "age-restricted",
                "confirm your age", "unsupported url")


def _is_retryable(exc: Exception) -> bool:
    """403/format/PO-token = layak dicoba ulang dengan client lain. Video privat/dihapus/dll = percuma."""
    low = _ANSI_RE.sub("", str(exc)).lower()
    if any(h in low for h in _FATAL_HINTS):
        return False
    return any(h in low for h in _RETRY_HINTS)


def _video_id(url: str) -> str:
    m = _VIDEO_ID_RE.search(url or "")
    return m.group(1) if m else ""


def _clean_partials(video_id: str) -> None:
    """Hapus sisa unduhan setengah jadi dari percobaan sebelumnya agar tidak tercampur antar-client."""
    if not video_id:
        return
    for pattern in (f"*{video_id}*.part*", f"*{video_id}*.ytdl", f"*{video_id}*.f[0-9]*"):
        for f in DOWNLOADS_DIR.glob(pattern):
            try:
                f.unlink()
            except OSError:
                pass


def _cookie_browser() -> str:
    b = str(SettingsManager.get("youtube_cookies_browser", "") or "").strip().lower()
    return b if b in _COOKIE_BROWSERS else ""


def _upgrade_yt_dlp(progress_cb) -> bool:
    """Perbarui yt-dlp ke versi nightly (perbaikan YouTube biasanya rilis di sana lebih dulu)."""
    progress_cb("Semua metode gagal. Memperbarui yt-dlp ke versi terbaru...")
    cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-U", "--pre", "yt-dlp[default]"]
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             encoding="utf-8", errors="replace", timeout=600, **kwargs)
    except Exception as e:
        logger.warning(f"Gagal memperbarui yt-dlp: {e}")
        return False
    if res.returncode != 0:
        logger.warning(f"pip upgrade yt-dlp gagal: {res.stderr.strip()[-300:]}")
    return res.returncode == 0


def _cli_download(url: str, height, cookies_browser: str, progress_cb) -> Path:
    """Unduh lewat proses `python -m yt_dlp` BARU (memakai versi yang baru saja diperbarui)."""
    out_tpl = str(DOWNLOADS_DIR / "%(title).80s_%(id)s.%(ext)s")
    last_error = ""
    for name, clients, fmt in _YT_ATTEMPTS[:3]:
        progress_cb(f"Mencoba yt-dlp terbaru ({name})...")
        _clean_partials(_video_id(url))
        cmd = [sys.executable, "-m", "yt_dlp", "-f", fmt or _build_format(height), "--merge-output-format", "mp4",
               "-o", out_tpl, "--restrict-filenames", "--no-playlist", "-q", "--no-warnings", "--no-simulate",
               "--print", "after_move:filepath", "--ffmpeg-location", str(get_ffmpeg())]
        if clients:
            cmd += ["--extractor-args", "youtube:player_client=" + ",".join(clients)]
        if cookies_browser:
            cmd += ["--cookies-from-browser", cookies_browser]
        cmd.append(url)
        kwargs = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 encoding="utf-8", errors="replace", timeout=3600, **kwargs)
        except Exception as e:
            last_error = str(e)
            continue
        lines = [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip()]
        if res.returncode == 0 and lines and Path(lines[-1]).exists():
            return Path(lines[-1])
        last_error = _ANSI_RE.sub("", (res.stderr or "").strip())[-400:]
        if not _is_retryable(RuntimeError(last_error)):
            break
    raise RuntimeError(last_error or "Unduhan gagal.")


def _friendly_error(exc: Exception, url: str, has_js_runtime: bool) -> str:
    msg = _ANSI_RE.sub("", str(exc)).strip()
    hints = []
    is_youtube = "youtu" in url.lower()
    if is_youtube:
        low = msg.lower()
        looks_like_js_issue = any(k in low for k in (
            "javascript", "js runtime", "not available", "sign in", "po token", "requested format is not available", "n challenge"))
        if looks_like_js_issue or not has_js_runtime:
            hints.append("1) Perbarui yt-dlp:  python -m pip install -U \"yt-dlp[default]\"")
            if not has_js_runtime:
                hints.append("2) Pasang JavaScript runtime (Deno) untuk YouTube:  winget install --id=DenoLand.Deno\n"
                             "    lalu TUTUP & buka ulang VS Code/terminal, kemudian jalankan python run.py lagi.")
    if is_youtube and ("403" in msg or "forbidden" in msg.lower() or "sign in" in msg.lower()):
        hints.append("Buka Settings -> Unduhan -> \"Pakai cookies dari browser\" (mis. Chrome), simpan, lalu coba lagi. "
                     "Pastikan Anda sedang login YouTube di browser itu.")
        hints.append("Coba lagi beberapa menit kemudian; 403 dari YouTube kadang bersifat sementara.")
    if hints:
        msg += "\n\nSaran perbaikan:\n" + "\n".join(hints)
    return msg


class UrlDownloaderThread(QThread):
    progress_signal = Signal(str)
    finished_signal = Signal(bool, str)

    def __init__(self, url: str, quality: str = None):
        super().__init__()
        self.url = url
        self.quality = quality or SettingsManager.get("download_quality", "1080p")
        # Info video asli (untuk kredit di deskripsi publish); diisi setelah unduhan sukses
        self.source_info = {"url": normalize_source_url(url), "title": "", "channel": ""}

    def run(self):
        js_runtimes = {}
        try:
            self.progress_signal.emit("Menghubungkan ke URL / YouTube...")
            _ensure_yt_dlp(self.progress_signal.emit)
            import yt_dlp

            DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
            height = _QUALITY_HEIGHT.get(self.quality, 1080)
            js_runtimes = _detect_js_runtimes()

            last_pct = {"v": -1}

            def hook(d):
                if d.get("status") == "downloading":
                    total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                    done = d.get("downloaded_bytes") or 0
                    if total:
                        pct = int(done * 100 / total)
                        if pct != last_pct["v"]:
                            last_pct["v"] = pct
                            self.progress_signal.emit(f"Mengunduh video dari link... {pct}%")
                elif d.get("status") == "finished":
                    self.progress_signal.emit("Menggabungkan video & audio...")

            base_opts = {
                "merge_output_format": "mp4",
                "outtmpl": str(DOWNLOADS_DIR / "%(title).80s_%(id)s.%(ext)s"),
                "restrictfilenames": True,
                "noplaylist": True,
                "quiet": True,
                "no_warnings": True,
                "progress_hooks": [hook],
                "ffmpeg_location": get_ffmpeg(),
                "retries": 5,
                "fragment_retries": 8,
                "socket_timeout": 30,
            }
            if js_runtimes:
                base_opts["js_runtimes"] = js_runtimes
            cookies = _cookie_browser()
            if cookies:
                base_opts["cookiesfrombrowser"] = (cookies,)

            is_youtube = "youtu" in self.url.lower()
            attempts = _YT_ATTEMPTS if is_youtube else [("standar", None, None)]
            vid = _video_id(self.url)
            final_path, last_exc = None, None

            for n, (name, clients, fmt) in enumerate(attempts, start=1):
                if n > 1:
                    self.progress_signal.emit(f"Metode unduhan alternatif {n}/{len(attempts)}: {name}...")
                    _clean_partials(vid)
                last_pct["v"] = -1
                opts = dict(base_opts)
                opts["format"] = fmt or _build_format(height)
                if clients:
                    opts["extractor_args"] = {"youtube": {"player_client": clients}}
                try:
                    with yt_dlp.YoutubeDL(opts) as ydl:
                        info = ydl.extract_info(self.url, download=True)
                        self._capture_source(info)
                        final_path = self._resolve_final_path(ydl, info)
                    last_exc = None
                    break
                except Exception as e:
                    last_exc = e
                    logger.warning(f"Unduhan metode '{name}' gagal: {_ANSI_RE.sub('', str(e))[:300]}")
                    if not (is_youtube and _is_retryable(e)):
                        break

            if last_exc is not None and is_youtube and _is_retryable(last_exc) \
                    and SettingsManager.get("ytdlp_auto_update", True):
                if _upgrade_yt_dlp(self.progress_signal.emit):
                    try:
                        final_path = _cli_download(self.url, height, cookies, self.progress_signal.emit)
                        last_exc = None
                    except Exception as e:
                        last_exc = e
            if last_exc is not None:
                raise last_exc

            if not final_path or not final_path.exists():
                raise RuntimeError("Unduhan selesai tetapi file video tidak ditemukan di folder unduhan.")

            self.finished_signal.emit(True, str(final_path))
        except Exception as e:
            logger.error(f"UrlDownloader Error: {e}")
            self.finished_signal.emit(False, _friendly_error(e, self.url, bool(js_runtimes)))

    def _capture_source(self, info) -> None:
        try:
            page = normalize_source_url((info or {}).get("webpage_url") or "") or self.source_info["url"]
            self.source_info = {
                "url": page,
                "title": str((info or {}).get("title") or ""),
                "channel": str((info or {}).get("channel") or (info or {}).get("uploader") or ""),
            }
        except Exception as e:
            logger.warning(f"Gagal membaca info sumber video: {e}")

    @staticmethod
    def _resolve_final_path(ydl, info) -> Path:
        # 1) Lokasi akhir yang dilaporkan yt-dlp setelah merge
        for item in (info.get("requested_downloads") or []):
            fp = item.get("filepath")
            if fp and Path(fp).exists():
                return Path(fp)
        # 2) Tebakan dari template nama (ekstensi bisa berubah jadi .mp4 setelah merge)
        guess = Path(ydl.prepare_filename(info))
        for candidate in (guess, guess.with_suffix(".mp4")):
            if candidate.exists():
                return candidate
        # 3) Cadangan: file video terbaru di folder unduhan
        videos = [p for p in DOWNLOADS_DIR.glob("*.*")
                  if p.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov")]
        videos.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return videos[0] if videos else guess
