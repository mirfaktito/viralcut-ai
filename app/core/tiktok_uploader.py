"""Upload video ke TikTok lewat Content Posting API resmi (hanya pustaka standar Python).

  * Login: OAuth 2.0 + PKCE untuk aplikasi desktop (loopback http://127.0.0.1:<port>/callback/). Anda membuat
    "app" sendiri di developers.tiktok.com (lihat TIKTOK_GUIDE.md / tombol Panduan) -> token tetap di komputer Anda.
  * Mode per akun:
      direct = "Direct Post" (scope video.publish): video langsung terbit di profil. Selama aplikasi Anda BELUM lolos
               audit TikTok, semua video dipaksa privat (SELF_ONLY); itu aturan TikTok, bukan batasan aplikasi ini.
      inbox  = "Draf" (scope video.upload): video masuk ke kotak masuk TikTok Anda, Anda tinggal menekan Posting.
  * Unggah file: potongan 10 MB berurutan (aturan TikTok: 5-64 MB, potongan terakhir boleh lebih besar).
  * Akun disimpan di youtube_accounts.json bersama akun YouTube (field platform="tiktok"), jadi tab channel, jadwal,
    pengarah topik, dll. langsung bekerja untuk TikTok. client_id = Client Key TikTok, channel_id = open_id.

Murni logika (tanpa Qt) agar mudah diuji. Endpoint adalah konstanta modul supaya bisa diganti saat pengujian.
"""
import hashlib
import http.server
import json
import secrets
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Callable, Optional

from app.core.youtube_accounts import AccountStore, public_view
from app.core.youtube_uploader import UploadCancelled, _http, _json

API = "https://open.tiktokapis.com"
AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
TOKEN_URL = API + "/v2/oauth/token/"
REVOKE_URL = API + "/v2/oauth/revoke/"
USERINFO_URL = API + "/v2/user/info/?fields=open_id,display_name"
CREATOR_URL = API + "/v2/post/publish/creator_info/query/"
INIT_DIRECT_URL = API + "/v2/post/publish/video/init/"
INIT_INBOX_URL = API + "/v2/post/publish/inbox/video/init/"
STATUS_URL = API + "/v2/post/publish/status/fetch/"

DEFAULT_PORT = 3455
REDIRECT_PATH = "/callback/"
SCOPES = {"direct": "user.info.basic,video.publish,video.upload", "inbox": "user.info.basic,video.upload"}
MODES = {"direct": "Langsung posting (video.publish)", "inbox": "Kirim ke draf TikTok (video.upload)"}

MIN_CHUNK = 5 * 1024 * 1024
CHUNK = 10 * 1024 * 1024
MAX_CAPTION = 2000                      # batas TikTok 2200 (UTF-16); sisakan ruang aman
DEFAULT_MAX_SECONDS = 600               # batas durasi unggah lewat API (10 menit)
POLL_INTERVAL = 11.0                    # batas TikTok 6 permintaan/menit per token -> jangan lebih sering dari ini
POLL_MAX_SECONDS = 180.0

PRIVACY_MAP = {"private": "SELF_ONLY", "unlisted": "MUTUAL_FOLLOW_FRIENDS", "public": "PUBLIC_TO_EVERYONE"}
PRIVACY_BACK = {v: k for k, v in PRIVACY_MAP.items()}
MIME = {".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm"}

ERRORS_ID = {
    "access_token_invalid": "Token TikTok tidak valid/kedaluwarsa. Hubungkan ulang akun ini.",
    "scope_not_authorized": "Izin (scope) belum diberikan/disetujui untuk app TikTok Anda. Hubungkan ulang akun, atau ganti mode ke 'draf'.",
    "spam_risk_too_many_posts": "TikTok membatasi jumlah posting hari ini (terdeteksi spam). Coba lagi besok.",
    "spam_risk_user_banned_from_posting": "Akun TikTok ini sedang dilarang memposting oleh TikTok.",
    "spam_risk_too_many_pending_share": "Sudah ada 5 draf menunggu di TikTok dalam 24 jam. Selesaikan/hapus draf lama dulu.",
    "reached_active_user_cap": "Batas pengguna aktif app TikTok Anda tercapai (app belum diaudit).",
    "rate_limit_exceeded": "Terlalu banyak permintaan ke TikTok; coba lagi sebentar lagi.",
    "url_ownership_unverified": "Domain video belum diverifikasi.",
    "invalid_param": "Parameter ditolak TikTok.",
    "file_format_check_failed": "Format video ditolak TikTok (pakai MP4/H.264).",
    "duration_check_failed": "Durasi video tidak memenuhi syarat TikTok.",
    "frame_rate_check_failed": "Frame rate video ditolak TikTok.",
    "picture_size_check_failed": "Resolusi video ditolak TikTok.",
    "internal": "Kesalahan internal TikTok; coba lagi nanti.",
}


class TikTokError(Exception):
    def __init__(self, message: str, code: str = "", retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


def _err_text(code: str, message: str = "") -> str:
    base = ERRORS_ID.get(code, "")
    extra = (message or "").strip()
    if base and extra and extra.lower() not in base.lower():
        return f"{base} ({code}: {extra})"
    return base or f"TikTok menolak permintaan ({code or 'error'}{': ' + extra if extra else ''})."


def _api_check(status: int, body: bytes) -> dict:
    """Kembalikan isi 'data' bila sukses; lempar TikTokError bila error.code != ok atau HTTP gagal."""
    js = _json(body)
    err = js.get("error") or {}
    code = err.get("code") or ""
    if status == 429:
        raise TikTokError(_err_text("rate_limit_exceeded"), "rate_limit_exceeded", retryable=True)
    if status >= 500:
        raise TikTokError(_err_text("internal", f"HTTP {status}"), "internal", retryable=True)
    if status >= 400 or (code and code != "ok"):
        code = code or ("access_token_invalid" if status == 401 else "invalid_param")
        raise TikTokError(_err_text(code, err.get("message", "")), code)
    return js.get("data") or {}


# ---------------------------------------------------------------------------------------------- bantu
def build_caption(title: str, tags=None, max_chars: int = MAX_CAPTION) -> str:
    """Judul + hashtag. Deskripsi panjang & link tidak dipakai (tidak bisa diklik di TikTok)."""
    title = " ".join(str(title or "").split())
    tag_txt = ""
    seen = set()
    for t in tags or []:
        t = "".join(ch for ch in str(t).strip().lstrip("#") if ch.isalnum() or ch == "_")
        if t and t.lower() not in seen:
            seen.add(t.lower())
            tag_txt += f" #{t}"
    text = (title + tag_txt).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rsplit(" ", 1)[0] if " " in text[:max_chars] else text[:max_chars]
    return text


def pick_privacy(requested: str, options: Optional[list]) -> tuple:
    """(privacy_level TikTok, catatan). Bila pilihan tidak diizinkan akun, turun ke tingkat yang diizinkan (SELF_ONLY)."""
    want = PRIVACY_MAP.get((requested or "private").lower(), "SELF_ONLY")
    if not options or want in options:
        return want, ""
    fallback = "SELF_ONLY" if "SELF_ONLY" in options else options[0]
    return fallback, f"Privasi '{want}' tidak diizinkan untuk akun ini, dipakai '{fallback}'."


def plan_chunks(size: int, chunk: int = CHUNK) -> tuple:
    """(chunk_size, total_chunk_count) sesuai aturan TikTok: <5 MB utuh; selain itu total = size // chunk
    dan potongan terakhir menampung sisa byte."""
    if size <= 0:
        raise TikTokError("File video kosong.")
    if size < MIN_CHUNK:
        return size, 1
    chunk = max(MIN_CHUNK, min(chunk, 64 * 1024 * 1024))
    total = size // chunk
    if total > 1000:
        chunk = -(-size // 1000)
        total = size // chunk
    return chunk, max(1, total)


def make_pkce() -> tuple:
    """TikTok memakai SHA-256 yang di-encode HEX (bukan base64url seperti RFC 7636)."""
    verifier = secrets.token_urlsafe(48)[:64]
    verifier = "".join(c for c in verifier if c.isalnum() or c in "-._~")
    while len(verifier) < 43:
        verifier += secrets.choice("abcdefghijklmnopqrstuvwxyz0123456789")
    return verifier, hashlib.sha256(verifier.encode("ascii")).hexdigest()


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        if parsed.path.rstrip("/") == REDIRECT_PATH.rstrip("/") and ("code" in q or "error" in q) \
                and q.get("state") == self.server.expected_state:
            self.server.result = q
            msg = ("✅ Berhasil terhubung ke TikTok. Anda boleh menutup tab ini dan kembali ke ViralCut AI."
                   if "code" in q else "❌ Izin ditolak. Kembali ke ViralCut AI dan coba lagi.")
            body = (f"<html><head><meta charset='utf-8'><title>ViralCut AI</title></head><body style='font-family:"
                    f"Segoe UI,sans-serif;background:#09090B;color:#F3F4F6;text-align:center;padding-top:15vh'>"
                    f"<h2>{msg}</h2></body></html>").encode("utf-8")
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


# ---------------------------------------------------------------------------------------------- auth
class TikTokAuth:
    @staticmethod
    def accounts() -> list:
        return [public_view(a) for a in AccountStore.list("tiktok")]

    @staticmethod
    def redirect_uri(port: int = DEFAULT_PORT) -> str:
        return f"http://127.0.0.1:{int(port)}{REDIRECT_PATH}"

    @staticmethod
    def connect(client_key: str, client_secret: str, mode: str = "direct", port: int = DEFAULT_PORT,
                label: str = "", account_id: Optional[str] = None, timeout: float = 240.0, open_browser: bool = True,
                on_url: Optional[Callable[[str], None]] = None, cancel_cb: Optional[Callable[[], bool]] = None) -> dict:
        """Buka browser untuk izin akun TikTok lalu simpan sebagai akun (atau perbarui akun yang sama).
        Blokir sampai selesai/timeout. Return data akun tanpa rahasia."""
        client_key, client_secret = (client_key or "").strip(), (client_secret or "").strip()
        if not client_key or not client_secret:
            raise TikTokError("Isi Client Key dan Client Secret app TikTok Anda dulu (lihat Panduan TikTok).")
        mode = mode if mode in SCOPES else "direct"
        verifier, challenge = make_pkce()
        state = secrets.token_urlsafe(16)
        try:
            httpd = http.server.HTTPServer(("127.0.0.1", int(port)), _CallbackHandler)
        except OSError as e:
            raise TikTokError(f"Port {port} dipakai program lain ({e}). Tutup programnya atau ganti port di pengaturan TikTok.")
        httpd.timeout = 0.5
        httpd.result = None
        httpd.expected_state = state
        redirect = TikTokAuth.redirect_uri(httpd.server_address[1])
        try:
            url = AUTH_URL + "?" + urllib.parse.urlencode({
                "client_key": client_key, "scope": SCOPES[mode], "response_type": "code", "redirect_uri": redirect,
                "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})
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
            raise TikTokError("Waktu habis menunggu izin dari browser. Coba hubungkan lagi.")
        if "error" in result:
            raise TikTokError(f"Izin ditolak atau gagal ({result.get('error_description') or result['error']}).")

        data = TikTokAuth._token_request({
            "client_key": client_key, "client_secret": client_secret, "code": result["code"],
            "grant_type": "authorization_code", "redirect_uri": redirect, "code_verifier": verifier})
        open_id = data.get("open_id", "")
        name = TikTokAuth._display_name(data["access_token"])
        now = time.time()
        fields = {"platform": "tiktok", "mode": mode, "client_id": client_key, "client_secret": client_secret,
                  "access_token": data["access_token"], "refresh_token": data["refresh_token"],
                  "expires_at": now + int(data.get("expires_in", 86400)),
                  "refresh_expires_at": now + int(data.get("refresh_expires_in", 31536000)),
                  "channel_id": open_id, "channel_title": name, "redirect_port": int(port)}
        existing = AccountStore.get(account_id) if account_id else AccountStore.find_by_channel(open_id, "tiktok")
        if existing and (existing.get("platform") or "youtube") != "tiktok":
            existing = None
        if existing:
            if not open_id:
                fields.pop("channel_id"), fields.pop("channel_title")
            acc = AccountStore.update(existing["id"], **fields)
        else:
            acc = AccountStore.add(label=AccountStore.unique_label("🎵 " + (label.strip() or name or "TikTok")), **fields)
        return public_view(acc)

    @staticmethod
    def _token_request(params: dict) -> dict:
        status, _, body = _http("POST", TOKEN_URL, {"Content-Type": "application/x-www-form-urlencoded",
                                                    "Cache-Control": "no-cache"},
                                urllib.parse.urlencode(params).encode("utf-8"), timeout=30)
        data = _json(body)
        if status != 200 or "access_token" not in data:
            reason = data.get("error") or (data.get("error") or {}).get("code") if isinstance(data.get("error"), dict) else data.get("error")
            desc = data.get("error_description") or (data.get("error") or {}).get("message") if isinstance(data.get("error"), dict) \
                else data.get("error_description")
            raise TikTokError(f"Gagal mengambil token TikTok: {desc or reason or status}",
                              code=str(reason or ""), retryable=status >= 500)
        if not data.get("refresh_token"):
            raise TikTokError("TikTok tidak mengirim refresh token.")
        return data

    @staticmethod
    def _display_name(access_token: str) -> str:
        try:
            status, _, body = _http("GET", USERINFO_URL, {"Authorization": f"Bearer {access_token}"}, timeout=20)
            return ((_json(body).get("data") or {}).get("user") or {}).get("display_name", "") if status == 200 else ""
        except Exception:
            return ""

    @staticmethod
    def get_access_token(account_id: str, force_refresh: bool = False) -> str:
        acc = AccountStore.get(account_id) if account_id else AccountStore.default("tiktok")
        if account_id and acc is None:
            raise TikTokError("Akun TikTok tujuan sudah dihapus dari aplikasi. Edit unggahan lalu pilih akun lain.")
        if not acc or (acc.get("platform") or "youtube") != "tiktok" or not acc.get("refresh_token"):
            raise TikTokError("Akun TikTok belum terhubung atau perlu dihubungkan ulang (halaman Publish).")
        if not force_refresh and acc.get("access_token") and float(acc.get("expires_at", 0)) - time.time() > 120:
            return acc["access_token"]
        if float(acc.get("refresh_expires_at") or 0) and float(acc["refresh_expires_at"]) < time.time():
            AccountStore.update(acc["id"], refresh_token="", access_token="")
            raise TikTokError(f"Akses akun TikTok '{acc.get('label', '')}' sudah kedaluwarsa (365 hari). Hubungkan ulang.")
        try:
            data = TikTokAuth._token_request({
                "client_key": acc.get("client_id", ""), "client_secret": acc.get("client_secret", ""),
                "grant_type": "refresh_token", "refresh_token": acc["refresh_token"]})
        except TikTokError as e:
            if e.code in ("invalid_grant", "invalid_request") and not e.retryable:
                AccountStore.update(acc["id"], refresh_token="", access_token="")
                raise TikTokError(f"Akses akun TikTok '{acc.get('label', '')}' dicabut/kedaluwarsa. Hubungkan ulang.", e.code)
            raise
        now = time.time()
        AccountStore.update(acc["id"], access_token=data["access_token"], expires_at=now + int(data.get("expires_in", 86400)),
                            refresh_token=data["refresh_token"],        # TikTok boleh mengganti refresh token: pakai yang baru
                            refresh_expires_at=now + int(data.get("refresh_expires_in", 31536000)))
        return data["access_token"]

    @staticmethod
    def disconnect(account_id: str) -> None:
        acc = AccountStore.get(account_id)
        if not acc:
            return
        if acc.get("refresh_token"):
            try:
                _http("POST", REVOKE_URL, {"Content-Type": "application/x-www-form-urlencoded"},
                      urllib.parse.urlencode({"client_key": acc.get("client_id", ""), "client_secret": acc.get("client_secret", ""),
                                              "token": acc.get("access_token", "")}).encode("utf-8"), timeout=15)
            except Exception:
                pass
        AccountStore.remove(account_id)


# ---------------------------------------------------------------------------------------------- API
def _post_json(url: str, token: str, payload: Optional[dict], get_token: Callable[[bool], str]) -> dict:
    """POST JSON dengan satu kali percobaan ulang bila token ditolak (kedaluwarsa)."""
    for attempt in (0, 1):
        status, _, body = _http("POST", url, {"Authorization": f"Bearer {token}",
                                              "Content-Type": "application/json; charset=UTF-8"},
                                json.dumps(payload or {}).encode("utf-8"), timeout=60)
        if status == 401 and attempt == 0:
            token = get_token(True)
            continue
        return _api_check(status, body)
    return {}


def query_creator_info(token: str, get_token: Callable[[bool], str]) -> dict:
    return _post_json(CREATOR_URL, token, None, get_token)


def upload_chunks(upload_url: str, path: str, chunk_size: int, total: int, progress_cb=None, cancel_cb=None) -> None:
    size = Path(path).stat().st_size
    mime = MIME.get(Path(path).suffix.lower(), "video/mp4")
    sent = 0
    with open(path, "rb") as f:
        for i in range(total):
            if cancel_cb and cancel_cb():
                raise UploadCancelled()
            last = i == total - 1
            n = (size - sent) if last else chunk_size
            data = f.read(n)
            if len(data) != n:
                raise TikTokError("File video berubah saat diunggah.")
            headers = {"Content-Type": mime, "Content-Length": str(n), "Content-Range": f"bytes {sent}-{sent + n - 1}/{size}"}
            for attempt in range(3):
                status, _, body = _http("PUT", upload_url, headers, data, timeout=300)
                if status < 500:
                    break
                time.sleep(2 * (attempt + 1))
            if status not in (200, 201, 206):
                hint = {403: "URL unggah sudah kedaluwarsa (1 jam).", 404: "Tugas unggah tidak ditemukan.",
                        416: "Posisi potongan tidak cocok."}.get(status, "")
                raise TikTokError(f"Unggah potongan {i + 1}/{total} ditolak TikTok (HTTP {status}). {hint}".strip(),
                                  retryable=status >= 500)
            sent += n
            if progress_cb:
                progress_cb(sent, size)


def fetch_status(token: str, publish_id: str, get_token: Callable[[bool], str]) -> dict:
    return _post_json(STATUS_URL, token, {"publish_id": publish_id}, get_token)


def wait_for_publish(token: str, publish_id: str, get_token, mode: str, sleep=time.sleep, interval: float = POLL_INTERVAL,
                     max_seconds: float = POLL_MAX_SECONDS, cancel_cb=None) -> dict:
    """Tunggu TikTok selesai memproses. Return {state: done|processing, post_ids, raw}. FAILED -> TikTokError."""
    waited, last = 0.0, {}
    while True:
        last = fetch_status(token, publish_id, get_token)
        st = last.get("status", "")
        if st == "FAILED":
            reason = last.get("fail_reason", "")
            raise TikTokError(_err_text(reason, "") if reason in ERRORS_ID else f"TikTok gagal memproses video ({reason or 'tanpa alasan'}).",
                              reason)
        if st == "PUBLISH_COMPLETE" or (st == "SEND_TO_USER_INBOX" and mode == "inbox"):
            ids = last.get("publicaly_available_post_id") or last.get("publicly_available_post_id") or []
            return {"state": "done", "post_ids": [str(x) for x in ids], "raw": last}
        if waited >= max_seconds:
            return {"state": "processing", "post_ids": [], "raw": last}
        if cancel_cb and cancel_cb():
            raise UploadCancelled()
        sleep(interval)
        waited += interval


def _video_seconds(path: str) -> float:
    try:
        from app.core.video_inspector import VideoInspector
        return float(VideoInspector.inspect(path).get("duration") or 0.0)
    except Exception:
        return 0.0


def upload_job(job: dict, settings: dict, progress_cb=None, cancel_cb=None, sleep=time.sleep,
               poll_interval: float = POLL_INTERVAL, poll_max: float = POLL_MAX_SECONDS) -> dict:
    """Unggah satu job antrean ke TikTok. Return {publish_id, url, privacy, note, channel, state}."""
    account_id = (job.get("account_id") or "").strip()
    acc = AccountStore.get(account_id) if account_id else AccountStore.default("tiktok")
    if account_id and acc is None:
        raise TikTokError("Akun TikTok tujuan sudah dihapus dari aplikasi. Edit unggahan lalu pilih akun lain.")
    if not acc or (acc.get("platform") or "youtube") != "tiktok":
        raise TikTokError("Job ini menunjuk akun yang bukan TikTok. Edit unggahan lalu pilih akun TikTok.")
    account_id = acc["id"]
    mode = acc.get("mode") if acc.get("mode") in SCOPES else "direct"
    path = str(job["file_path"])
    if not Path(path).exists():
        raise TikTokError(f"File video tidak ditemukan: {path}")
    get_token = lambda force=False: TikTokAuth.get_access_token(account_id, force)
    token = get_token(False)
    notes = []

    options, max_sec = None, DEFAULT_MAX_SECONDS
    if mode == "direct":
        try:
            ci = query_creator_info(token, get_token)
            options = ci.get("privacy_level_options") or None
            max_sec = int(ci.get("max_video_post_duration_sec") or DEFAULT_MAX_SECONDS)
        except TikTokError as e:
            if e.code in ("access_token_invalid", "scope_not_authorized"):
                raise
            notes.append("Info kreator tidak terbaca; memakai pengaturan bawaan.")
    dur = _video_seconds(path)
    if dur and dur > max_sec:
        raise TikTokError(f"Video {int(dur)} detik melebihi batas TikTok {max_sec} detik untuk akun ini. "
                          "Pilih jumlah part lebih banyak / part lebih pendek.")

    size = Path(path).stat().st_size
    chunk, total = plan_chunks(size)
    source = {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk, "total_chunk_count": total}
    level = ""
    caption = build_caption(job.get("title", ""), job.get("tags") or [])
    if mode == "direct":
        level, why = pick_privacy(job.get("privacy"), options)
        if why:
            notes.append(why)
        info = {"title": caption, "privacy_level": level, "disable_comment": False, "disable_duet": False,
                "disable_stitch": False}
        if settings.get("tiktok_ai_label", False):
            info["is_aigc"] = True
        try:
            init = _post_json(INIT_DIRECT_URL, token, {"post_info": info, "source_info": source}, get_token)
        except TikTokError as e:
            if e.code == "unaudited_client_can_only_post_to_private_accounts" and level != "SELF_ONLY":
                level = "SELF_ONLY"
                info["privacy_level"] = level
                notes.append("App TikTok Anda belum lolos audit, jadi video diposting PRIVAT (aturan TikTok). "
                             "Ubah ke publik manual di aplikasi TikTok atau ajukan audit app.")
                init = _post_json(INIT_DIRECT_URL, token, {"post_info": info, "source_info": source}, get_token)
            elif e.code == "scope_not_authorized" and settings.get("tiktok_fallback_inbox", True):
                mode = "inbox"
                notes.append("Izin posting langsung belum disetujui; video dikirim sebagai DRAF ke kotak masuk TikTok.")
                init = _post_json(INIT_INBOX_URL, token, {"source_info": source}, get_token)
            else:
                raise
    else:
        init = _post_json(INIT_INBOX_URL, token, {"source_info": source}, get_token)

    publish_id, upload_url = init.get("publish_id", ""), init.get("upload_url", "")
    if not publish_id or not upload_url:
        raise TikTokError("TikTok tidak mengembalikan publish_id/upload_url.")
    upload_chunks(upload_url, path, chunk, total, progress_cb, cancel_cb)

    result = wait_for_publish(token, publish_id, get_token, mode, sleep, poll_interval, poll_max, cancel_cb)
    if result["state"] == "processing":
        notes.append("TikTok masih memproses video; cek di aplikasi TikTok beberapa menit lagi.")
    elif mode == "inbox":
        notes.append("Draf sudah di TikTok: buka aplikasi TikTok → Kotak masuk → ketuk notifikasi → Posting. "
                     f"Caption yang disarankan: {caption}")
    url = ""
    if result["post_ids"]:
        url = f"https://www.tiktok.com/@{acc.get('username') or acc.get('channel_title') or '_'}/video/{result['post_ids'][0]}"
    if (job.get("file_path") and str(job["file_path"]).lower().endswith(".mp4")):
        try:                                   # 16:9 tampil kecil di TikTok: beri tahu, jangan gagalkan
            from app.core.clip_sidecar import ClipSidecar
            if (ClipSidecar.load(path) or {}).get("aspect") == "16:9":
                notes.append("Video 16:9 tampil kecil di TikTok; format 9:16 lebih bagus.")
        except Exception:
            pass
    return {"publish_id": publish_id, "url": url, "privacy": PRIVACY_BACK.get(level, "private") if level else "private",
            "note": " ".join(notes), "channel": acc.get("label", ""), "state": result["state"], "mode": mode}
