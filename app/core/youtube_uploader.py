"""Upload video ke YouTube TANPA library tambahan (hanya pustaka standar Python).

  * Login: OAuth 2.0 "aplikasi desktop" (loopback 127.0.0.1 + PKCE). Anda membuat Client ID sendiri di
    Google Cloud Console (lihat README) -> akun & token tetap di komputer Anda.
  * Unggah: YouTube Data API v3, resumable upload (per potongan 8 MB, bisa lanjut bila koneksi putus).
  * Privasi video: private (DEFAULT) | unlisted | public. Nilai yang tidak dikenal SELALU jatuh ke private.

Modul ini murni logika (tidak memakai Qt) sehingga mudah diuji. Thread-nya ada di publish_worker.py.
"""
import base64
import hashlib
import http.server
import json
import mimetypes
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Callable, Optional

from config import BASE_DIR
from app.core.youtube_accounts import AccountStore, public_view

# Endpoint dibuat sebagai konstanta modul agar bisa diganti saat pengujian.
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
THUMB_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"
MAX_THUMB_BYTES = 2 * 1024 * 1024        # batas YouTube untuk thumbnail kustom
THUMB_QUOTA_COST = 50                    # unit kuota per thumbnails.set (unggah video = 1600)
# upload = mengunggah video; readonly = membaca NAMA channel agar akun mudah dibedakan di tabel Publish
SCOPE = ("https://www.googleapis.com/auth/youtube.upload "
         "https://www.googleapis.com/auth/youtube.readonly")
CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"
TOKEN_FILE = BASE_DIR / "youtube_token.json"

CHUNK_SIZE = 8 * 1024 * 1024          # harus kelipatan 256 KiB
PRIVACY_VALUES = ("private", "unlisted", "public")
DEFAULT_PRIVACY = "private"
PRIVACY_LABELS = {"private": "Privat", "unlisted": "Tidak Publik (unlisted)", "public": "Publik"}

MAX_TITLE_CHARS = 100
MAX_DESC_BYTES = 4900                 # batas YouTube 5000 byte, sisakan ruang aman
MAX_TAGS_CHARS = 400                  # batas YouTube 500 karakter total


class YouTubeError(Exception):
    def __init__(self, message: str, reason: str = "", retryable: bool = False):
        super().__init__(message)
        self.reason = reason
        self.retryable = retryable


class UploadCancelled(Exception):
    pass


# ----------------------------------------------------------------------------------------------------
# Metadata
# ----------------------------------------------------------------------------------------------------
def normalize_privacy(value) -> str:
    v = str(value or "").strip().lower()
    return v if v in PRIVACY_VALUES else DEFAULT_PRIVACY


def _clean(text: str) -> str:
    return (text or "").replace("<", "").replace(">", "").replace("\x00", "").strip()


def _truncate_bytes(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore").rstrip()


def build_metadata(title: str, description: str, tags=None, privacy: str = DEFAULT_PRIVACY,
                   category_id: str = "22", add_shorts_tag: bool = True) -> dict:
    """Body JSON untuk videos.insert. Semua batas YouTube dipatuhi; privasi tak valid -> private."""
    title = _clean(title).replace("\n", " ")
    title = (title[:MAX_TITLE_CHARS].rstrip() if len(title) > MAX_TITLE_CHARS else title) or "Video"

    desc = _clean(description)
    if add_shorts_tag and "#shorts" not in desc.lower():
        desc = (desc + "\n\n#Shorts").strip()
    desc = _truncate_bytes(desc, MAX_DESC_BYTES)

    clean_tags, total = [], 0
    for t in tags or []:
        t = _clean(str(t)).lstrip("#").strip()
        if not t or len(t) > 60 or t.lower() in (x.lower() for x in clean_tags):
            continue
        cost = len(t) + (2 if " " in t else 0) + 1
        if total + cost > MAX_TAGS_CHARS:
            break
        clean_tags.append(t)
        total += cost

    snippet = {"title": title, "description": desc, "categoryId": str(category_id or "22")}
    if clean_tags:
        snippet["tags"] = clean_tags
    return {
        "snippet": snippet,
        "status": {"privacyStatus": normalize_privacy(privacy), "selfDeclaredMadeForKids": False},
    }


# ----------------------------------------------------------------------------------------------------
# HTTP util
# ----------------------------------------------------------------------------------------------------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _http(method: str, url: str, headers: dict = None, data: bytes = None, timeout: float = 120.0):
    """Return (status, headers_dict_lowercase, body_bytes). Tidak melempar untuk status HTTP non-2xx."""
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except Exception:
            body = b""
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, body


def _json(body: bytes) -> dict:
    try:
        return json.loads(body.decode("utf-8")) if body else {}
    except Exception:
        return {}


FRIENDLY = {
    "quotaExceeded": "Kuota harian YouTube API habis. Coba lagi besok (atau ajukan kenaikan kuota di Google Cloud Console).",
    "dailyLimitExceeded": "Kuota harian YouTube API habis. Coba lagi besok.",
    "uploadLimitExceeded": "Batas unggahan harian kanal YouTube Anda tercapai. Coba lagi nanti.",
    "youtubeSignupRequired": "Akun Google ini belum punya kanal YouTube. Buat kanal dulu di youtube.com.",
    "accessNotConfigured": "YouTube Data API v3 belum diaktifkan di project Google Cloud Anda (APIs & Services -> Library).",
    "insufficientPermissions": "Izin tidak cukup. Putuskan lalu hubungkan ulang akun YouTube.",
    "forbidden": "Akses ditolak oleh YouTube. Hubungkan ulang akun atau periksa status kanal.",
    "invalidTitle": "Judul ditolak YouTube.",
    "invalidDescription": "Deskripsi ditolak YouTube.",
    "invalidTags": "Tag ditolak YouTube.",
    "mediaBodyRequired": "File video kosong atau tidak terbaca.",
}


def _api_error(status: int, body: bytes) -> YouTubeError:
    err = _json(body).get("error", {})
    reason = ""
    if isinstance(err, dict):
        errs = err.get("errors") or []
        reason = (errs[0].get("reason") if errs and isinstance(errs[0], dict) else "") or err.get("status", "") or ""
        message = err.get("message", "")
    else:
        message = str(err)
    friendly = FRIENDLY.get(reason)
    text = friendly or f"YouTube menolak permintaan (HTTP {status}{', ' + reason if reason else ''}): {message}".strip()
    return YouTubeError(text, reason=reason, retryable=status >= 500)


# ----------------------------------------------------------------------------------------------------
# Token & OAuth
# ----------------------------------------------------------------------------------------------------
class TokenStore:
    @staticmethod
    def load() -> dict:
        try:
            return json.loads(Path(TOKEN_FILE).read_text(encoding="utf-8"))
        except Exception:
            return {}

    @staticmethod
    def save(data: dict) -> None:
        p = Path(TOKEN_FILE)
        p.write_text(json.dumps(data), encoding="utf-8")
        try:
            os.chmod(p, 0o600)       # di Windows tidak berpengaruh; aman diabaikan
        except OSError:
            pass

    @staticmethod
    def clear() -> None:
        try:
            Path(TOKEN_FILE).unlink()
        except OSError:
            pass


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
        if ("code" in q or "error" in q) and q.get("state") == self.server.expected_state:
            self.server.result = q
            ok = "code" in q
            msg = ("✅ Berhasil terhubung ke YouTube. Anda boleh menutup tab ini dan kembali ke ViralCut AI."
                   if ok else "❌ Izin ditolak. Kembali ke ViralCut AI dan coba lagi.")
            body = (f"<html><head><meta charset='utf-8'><title>ViralCut AI</title></head>"
                    f"<body style='font-family:Segoe UI,sans-serif;background:#09090B;color:#F3F4F6;"
                    f"text-align:center;padding-top:15vh'><h2>{msg}</h2></body></html>").encode("utf-8")
            self.send_response(200)
        else:
            body = b"Not found"
            self.send_response(404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _fetch_channel(access_token: str) -> tuple:
    """(channel_id, judul channel) milik akun yang baru diotorisasi. Best-effort: ("", "") bila gagal."""
    try:
        status, _, body = _http("GET", CHANNELS_URL + "?part=snippet&mine=true",
                                {"Authorization": f"Bearer {access_token}"}, timeout=20)
        items = _json(body).get("items") or []
        if status == 200 and items:
            return items[0].get("id", ""), (items[0].get("snippet") or {}).get("title", "")
    except Exception:
        pass
    return "", ""


def _resolve_account(account_id: Optional[str]) -> Optional[dict]:
    """Akun yang dimaksud; tanpa id -> akun terhubung pertama (job lama yang belum menunjuk channel)."""
    return AccountStore.get(account_id) if account_id else AccountStore.default()


class YouTubeAuth:
    @staticmethod
    def is_connected(account_id: Optional[str] = None) -> bool:
        if account_id:
            return bool((AccountStore.get(account_id) or {}).get("refresh_token"))
        return AccountStore.any_connected()

    @staticmethod
    def accounts() -> list:
        """Daftar channel (tanpa rahasia) untuk UI."""
        return [public_view(a) for a in AccountStore.list("youtube")]

    @staticmethod
    def connect(client_id: str, client_secret: str, timeout: float = 240.0,
                open_browser: bool = True, on_url: Optional[Callable[[str], None]] = None,
                cancel_cb: Optional[Callable[[], bool]] = None, label: str = "",
                account_id: Optional[str] = None) -> dict:
        """Buka browser untuk izin akun Google, lalu simpan sebagai channel baru (atau perbarui channel yang sama /
        `account_id` bila menghubungkan ulang). Blokir sampai selesai/timeout. Return data akun (tanpa rahasia)."""
        client_id, client_secret = (client_id or "").strip(), (client_secret or "").strip()
        if not client_id or not client_secret:
            raise YouTubeError("Isi Client ID dan Client Secret dulu (lihat petunjuk di halaman Publish).")

        verifier = secrets.token_urlsafe(64)
        challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
        state = secrets.token_urlsafe(16)

        httpd = http.server.HTTPServer(("127.0.0.1", 0), _CallbackHandler)
        httpd.timeout = 0.5
        httpd.result = None
        httpd.expected_state = state
        redirect_uri = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            url = AUTH_URL + "?" + urllib.parse.urlencode({
                "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
                "scope": SCOPE, "code_challenge": challenge, "code_challenge_method": "S256",
                "state": state, "access_type": "offline", "prompt": "consent select_account",
            })
            if on_url:
                on_url(url)
            if open_browser:
                webbrowser.open(url)

            deadline = time.time() + timeout
            while httpd.result is None and time.time() < deadline:
                if cancel_cb and cancel_cb():
                    raise UploadCancelled()
                httpd.handle_request()
            result = httpd.result
        finally:
            httpd.server_close()

        if result is None:
            raise YouTubeError("Waktu habis menunggu izin dari browser. Coba hubungkan lagi.")
        if "error" in result:
            raise YouTubeError(f"Izin ditolak atau gagal ({result['error']}).")

        status, _, body = _http("POST", TOKEN_URL, {"Content-Type": "application/x-www-form-urlencoded"},
                                urllib.parse.urlencode({
                                    "code": result["code"], "client_id": client_id, "client_secret": client_secret,
                                    "redirect_uri": redirect_uri, "grant_type": "authorization_code",
                                    "code_verifier": verifier}).encode("utf-8"), timeout=30)
        data = _json(body)
        if status != 200 or "access_token" not in data:
            raise YouTubeError(f"Gagal menukar kode izin: {data.get('error_description') or data.get('error') or status}")
        if not data.get("refresh_token"):
            raise YouTubeError("Google tidak mengirim refresh token. Cabut akses aplikasi di myaccount.google.com/permissions lalu coba lagi.")

        channel_id, channel_title = _fetch_channel(data["access_token"])
        fields = {"client_id": client_id, "client_secret": client_secret, "access_token": data["access_token"],
                  "refresh_token": data["refresh_token"], "expires_at": time.time() + int(data.get("expires_in", 3600)),
                  "channel_id": channel_id, "channel_title": channel_title}
        existing = AccountStore.get(account_id) if account_id else AccountStore.find_by_channel(channel_id)
        if existing:                                   # channel yang sama / hubungkan ulang: perbarui, jangan gandakan
            if not channel_id:
                fields.pop("channel_id"), fields.pop("channel_title")
            acc = AccountStore.update(existing["id"], **fields)
        else:
            acc = AccountStore.add(label=AccountStore.unique_label(label.strip() or channel_title or "Channel"), **fields)
        return public_view(acc)

    @staticmethod
    def get_access_token(client_id: str, client_secret: str, force_refresh: bool = False,
                         account_id: Optional[str] = None) -> str:
        acc = _resolve_account(account_id)
        if account_id and acc is None:
            raise YouTubeError("Channel tujuan sudah dihapus dari aplikasi. Edit unggahan lalu pilih channel lain.")
        if not acc or not acc.get("refresh_token"):
            raise YouTubeError("Channel YouTube belum terhubung atau perlu dihubungkan ulang (halaman Publish).")
        if not force_refresh and acc.get("access_token") and float(acc.get("expires_at", 0)) - time.time() > 60:
            return acc["access_token"]

        cid = (acc.get("client_id") or client_id or "").strip()          # kredensial milik akun diutamakan
        secret = (acc.get("client_secret") or client_secret or "").strip()
        status, _, body = _http("POST", TOKEN_URL, {"Content-Type": "application/x-www-form-urlencoded"},
                                urllib.parse.urlencode({
                                    "client_id": cid, "client_secret": secret,
                                    "refresh_token": acc["refresh_token"], "grant_type": "refresh_token"}).encode("utf-8"),
                                timeout=30)
        data = _json(body)
        if status != 200 or "access_token" not in data:
            if data.get("error") == "invalid_grant":
                AccountStore.update(acc["id"], refresh_token="", access_token="")
                raise YouTubeError(f"Akses channel '{acc.get('label', '')}' sudah dicabut/kedaluwarsa. "
                                   "Hubungkan ulang channel ini.")
            raise YouTubeError(f"Gagal memperbarui token: {data.get('error_description') or data.get('error') or status}",
                               retryable=status >= 500)
        expires = time.time() + int(data.get("expires_in", 3600))
        AccountStore.update(acc["id"], access_token=data["access_token"], expires_at=expires)
        return data["access_token"]

    @staticmethod
    def disconnect(account_id: Optional[str] = None) -> None:
        """Cabut akses di Google (best-effort) lalu hapus channel dari aplikasi. Tanpa id = semua channel."""
        targets = [AccountStore.get(account_id)] if account_id else AccountStore.list("youtube")
        for acc in targets:
            if not acc:
                continue
            if acc.get("refresh_token"):
                try:
                    _http("POST", REVOKE_URL, {"Content-Type": "application/x-www-form-urlencoded"},
                          urllib.parse.urlencode({"token": acc["refresh_token"]}).encode("utf-8"), timeout=15)
                except Exception:
                    pass
            AccountStore.remove(acc["id"])


# ----------------------------------------------------------------------------------------------------
# Resumable upload
# ----------------------------------------------------------------------------------------------------
def upload_video(file_path: str, body: dict, get_token: Callable[[bool], str],
                 progress_cb: Optional[Callable[[int, int], None]] = None,
                 cancel_cb: Optional[Callable[[], bool]] = None,
                 chunk_size: int = CHUNK_SIZE, max_retries: int = 6, sleep=time.sleep) -> dict:
    """Unggah satu file. `get_token(force_refresh)` -> access token. Return JSON video dari YouTube."""
    path = Path(file_path)
    if not path.exists():
        raise YouTubeError(f"File klip tidak ditemukan: {path}")
    total = path.stat().st_size
    if total <= 0:
        raise YouTubeError("File klip kosong.")
    chunk_size = max(256 * 1024, (chunk_size // (256 * 1024)) * (256 * 1024))
    mime = mimetypes.guess_type(path.name)[0] or "video/mp4"

    # 1) mulai sesi resumable
    init_body = json.dumps(body, ensure_ascii=False).encode("utf-8")
    token, session = get_token(False), None
    for attempt in range(2):
        status, headers, resp = _http(
            "POST", UPLOAD_URL + "?uploadType=resumable&part=snippet,status",
            {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8",
             "X-Upload-Content-Length": str(total), "X-Upload-Content-Type": mime}, init_body, timeout=60)
        if status == 401 and attempt == 0:
            token = get_token(True)
            continue
        if status != 200 or not headers.get("location"):
            raise _api_error(status, resp)
        session = headers["location"]
        break

    # 2) kirim potongan demi potongan
    offset, failures, auth_retries = 0, 0, 0
    with open(path, "rb") as f:
        while True:
            if cancel_cb and cancel_cb():
                raise UploadCancelled()
            f.seek(offset)
            chunk = f.read(chunk_size)
            end = offset + len(chunk) - 1
            try:
                status, headers, resp = _http(
                    "PUT", session,
                    {"Authorization": f"Bearer {token}", "Content-Length": str(len(chunk)),
                     "Content-Range": f"bytes {offset}-{end}/{total}", "Content-Type": mime},
                    chunk, timeout=300)
            except (urllib.error.URLError, OSError, TimeoutError):
                status, headers, resp = 0, {}, b""

            if status in (200, 201):
                if progress_cb:
                    progress_cb(total, total)
                return _json(resp)
            if status == 308:
                failures = 0
                rng = headers.get("range", "")
                offset = int(rng.split("-")[-1]) + 1 if rng.startswith("bytes=") else 0
                if progress_cb:
                    progress_cb(min(offset, total), total)
                continue
            if status == 401:
                auth_retries += 1
                if auth_retries > 2:
                    raise YouTubeError("YouTube menolak token berulang kali. Putuskan lalu hubungkan ulang akun.")
                token = get_token(True)
                continue

            # error sementara -> coba lanjutkan dari posisi yang sudah diterima server
            if status == 0 or status >= 500:
                failures += 1
                if failures > max_retries:
                    raise YouTubeError("Koneksi terputus terus-menerus saat mengunggah. Coba lagi nanti.", retryable=True)
                sleep(min(2 ** failures, 30))
                try:
                    s2, h2, r2 = _http("PUT", session, {"Authorization": f"Bearer {token}", "Content-Length": "0",
                                                        "Content-Range": f"bytes */{total}"}, b"", timeout=60)
                except (urllib.error.URLError, OSError, TimeoutError):
                    continue
                if s2 in (200, 201):
                    return _json(r2)
                if s2 == 308:
                    rng = h2.get("range", "")
                    offset = int(rng.split("-")[-1]) + 1 if rng.startswith("bytes=") else 0
                continue
            if status in (404, 410):
                raise YouTubeError("Sesi unggahan kedaluwarsa. Coba unggah ulang.", retryable=True)
            raise _api_error(status, resp)


THUMB_FORBIDDEN = ("Channel belum boleh memakai thumbnail kustom. Verifikasi nomor telepon channel di youtube.com/verify, "
                   "tunggu beberapa menit, lalu klik tombol 🖼 Kirim Thumbnail di halaman Publish.")


def set_thumbnail(video_id: str, image_path: str, get_token: Callable[[bool], str], max_retries: int = 3,
                  sleep=time.sleep) -> None:
    """Pasang thumbnail kustom ke video (thumbnails.set). Melempar YouTubeError bila gagal."""
    path = Path(image_path)
    if not path.exists():
        raise YouTubeError("File thumbnail tidak ditemukan.")
    size = path.stat().st_size
    if size <= 0:
        raise YouTubeError("File thumbnail kosong.")
    if size > MAX_THUMB_BYTES:
        raise YouTubeError(f"Thumbnail {size // 1024} KB melebihi batas YouTube 2 MB.")
    data = path.read_bytes()
    mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    url = THUMB_URL + "?" + urllib.parse.urlencode({"videoId": video_id, "uploadType": "media"})
    token, refreshed, failures = get_token(False), False, 0
    while True:
        try:
            status, _, body = _http("POST", url, {"Authorization": f"Bearer {token}", "Content-Type": mime,
                                                   "Content-Length": str(len(data))}, data, timeout=60)
        except (urllib.error.URLError, OSError, TimeoutError):
            status, body = 0, b""
        if 200 <= status < 300:
            return
        if status == 401 and not refreshed:
            token, refreshed = get_token(True), True
            continue
        if status in (0, 404) or status >= 500:         # 404: video baru diunggah, belum siap -> tunggu sebentar
            failures += 1
            if failures > max_retries:
                if status == 404:
                    raise YouTubeError("Video belum ditemukan YouTube (masih diproses). Klik 🖼 Kirim Thumbnail lagi nanti.")
                raise YouTubeError("Koneksi bermasalah saat mengirim thumbnail. Coba lagi nanti.", retryable=True)
            sleep(min(3 * failures, 10))
            continue
        err = _api_error(status, body)
        if status == 403 and err.reason in ("forbidden", "insufficientPermissions", ""):
            raise YouTubeError(THUMB_FORBIDDEN if err.reason != "insufficientPermissions" else err.args[0], reason=err.reason)
        raise err


# ----------------------------------------------------------------------------------------------------
# Tingkat tinggi
# ----------------------------------------------------------------------------------------------------
def upload_job(job: dict, settings: dict, progress_cb=None, cancel_cb=None, chunk_size: int = CHUNK_SIZE) -> dict:
    """Unggah satu job antrean. Return {video_id, url, privacy, note}."""
    cid, secret = settings.get("youtube_client_id", ""), settings.get("youtube_client_secret", "")
    account_id = (job.get("account_id") or "").strip() or None
    account = _resolve_account(account_id)
    if account_id and account is None:
        raise YouTubeError("Channel tujuan sudah dihapus dari aplikasi. Edit unggahan lalu pilih channel lain.")
    account_id = account["id"] if account else None
    channel_label = (account or {}).get("label", "")
    requested = normalize_privacy(job.get("privacy"))
    shorts_tag = bool(settings.get("youtube_add_shorts_tag", True))
    try:   # review 16:9 adalah video biasa, bukan Short: jangan beri #Shorts
        from app.core.clip_sidecar import ClipSidecar
        meta = ClipSidecar.load(job["file_path"]) or {}
        if meta.get("kind") == "review" and meta.get("aspect") != "9:16":
            shorts_tag = False
    except Exception:
        pass
    body = build_metadata(job.get("title", ""), job.get("description", ""), job.get("tags") or [], requested,
                          category_id=settings.get("youtube_category_id", "22"),
                          add_shorts_tag=shorts_tag)
    result = upload_video(job["file_path"], body,
                          lambda force=False: YouTubeAuth.get_access_token(cid, secret, force, account_id=account_id),
                          progress_cb=progress_cb, cancel_cb=cancel_cb, chunk_size=chunk_size)
    video_id = result.get("id", "")
    if not video_id:
        raise YouTubeError("YouTube tidak mengembalikan ID video; periksa YouTube Studio sebelum mengulang.")
    actual = (result.get("status") or {}).get("privacyStatus", requested)
    note = ""
    if actual != requested:
        note = (f"YouTube menetapkan video sebagai '{actual}', bukan '{requested}'. Biasanya karena project API "
                f"Google Anda belum lolos audit; ubah manual di YouTube Studio atau ajukan audit.")
    thumb, thumb_note = "none", ""
    if settings.get("youtube_set_thumbnail", True):
        try:
            from app.core.clip_sidecar import ClipSidecar
            tp = ClipSidecar.thumb_path(job["file_path"])
            if tp.exists():
                set_thumbnail(video_id, str(tp),
                              lambda force=False: YouTubeAuth.get_access_token(cid, secret, force, account_id=account_id))
                thumb = "ok"
            else:
                thumb_note = "File thumbnail tidak ada di folder klip."
        except YouTubeError as e:                 # thumbnail gagal TIDAK menggagalkan unggahan yang sudah berhasil
            thumb, thumb_note = "failed", str(e)
        except Exception as e:
            thumb, thumb_note = "failed", f"Thumbnail gagal: {e}"
    return {"video_id": video_id, "url": f"https://www.youtube.com/watch?v={video_id}", "privacy": actual, "note": note,
            "channel": channel_label, "thumb": thumb, "thumb_note": thumb_note}
