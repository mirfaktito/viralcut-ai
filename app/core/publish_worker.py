"""Thread Qt untuk login YouTube dan unggahan antrean (UI tetap responsif)."""
import json

from PySide6.QtCore import QThread, Signal

from app.core.publish_queue import run_job
from app.core.youtube_uploader import UploadCancelled, YouTubeAuth, YouTubeError
from app.database.repository import PublishRepository
from app.utils.logger import logger
from app.utils.settings_manager import SETTINGS_FILE, SettingsManager


class YouTubeAuthThread(QThread):
    finished_signal = Signal(bool, str)     # sukses?, pesan

    def __init__(self, client_id: str, client_secret: str, label: str = "", account_id: str = ""):
        super().__init__()
        self.client_id = client_id
        self.client_secret = client_secret
        self.label = label
        self.account_id = account_id or None
        self._cancel = False

    def request_cancel(self):
        self._cancel = True

    def run(self):
        try:
            acc = YouTubeAuth.connect(self.client_id, self.client_secret, cancel_cb=lambda: self._cancel,
                                      label=self.label, account_id=self.account_id)
            self.finished_signal.emit(True, f"Channel '{acc.get('label', '')}' berhasil terhubung.")
        except UploadCancelled:
            self.finished_signal.emit(False, "Dibatalkan.")
        except YouTubeError as e:
            self.finished_signal.emit(False, str(e))
        except Exception as e:
            logger.exception("Login YouTube gagal")
            self.finished_signal.emit(False, f"Login gagal: {e}")


class TikTokAuthThread(QThread):
    finished_signal = Signal(bool, str)

    def __init__(self, client_key: str, client_secret: str, mode: str, port: int, label: str = "", account_id: str = ""):
        super().__init__()
        self.args = dict(client_key=client_key, client_secret=client_secret, mode=mode, port=port, label=label,
                         account_id=account_id or None)
        self._cancel = False

    def request_cancel(self):
        self._cancel = True

    def run(self):
        from app.core.tiktok_uploader import TikTokAuth, TikTokError
        try:
            acc = TikTokAuth.connect(cancel_cb=lambda: self._cancel, **self.args)
            self.finished_signal.emit(True, f"Akun TikTok '{acc.get('label', '')}' berhasil terhubung.")
        except UploadCancelled:
            self.finished_signal.emit(False, "Dibatalkan.")
        except TikTokError as e:
            self.finished_signal.emit(False, str(e))
        except Exception as e:
            logger.exception("Login TikTok gagal")
            self.finished_signal.emit(False, f"Login gagal: {e}")


class StatsThread(QThread):
    progress = Signal(str)
    finished_signal = Signal(dict)

    def run(self):
        try:
            from app.core.youtube_stats import refresh_stats
            self.finished_signal.emit(refresh_stats(SettingsManager.load_settings(), self.progress.emit))
        except Exception as e:
            logger.exception("Gagal mengambil statistik YouTube")
            self.finished_signal.emit({"updated": 0, "missing": 0, "errors": [f"Kesalahan tak terduga: {e}"]})


class TopicRouteThread(QThread):
    """Memperbaiki hasil pengarah topik dengan AI lokal (Ollama dll.) untuk klip yang ragu-ragu. Tidak pernah melempar."""
    progress = Signal(str)
    finished_signal = Signal(dict)

    def __init__(self, clips: list, routes: dict, profiles: list):
        super().__init__()
        self.clips, self.routes, self.profiles = clips, routes, profiles
        self._cancel = False

    def request_cancel(self):
        self._cancel = True

    def run(self):
        routes = {k: dict(v) for k, v in self.routes.items()}
        try:
            from app.core import topic_router
            from app.core.metadata_generator import MetadataGenerator
            settings = SettingsManager.load_settings()
            cache_file = SETTINGS_FILE.parent / "topic_cache.json"
            try:
                cache = json.loads(cache_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cache = {}
            ask = lambda msgs: MetadataGenerator._chat(settings, msgs, max_tokens=120, timeout=90, temperature=0.1)
            topic_router.refine_with_llm(self.clips, routes, self.profiles, ask, cache, settings.get("llm_model", ""),
                                         self.progress.emit, lambda: self._cancel)
            try:
                cache_file.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
        except Exception as e:
            logger.warning(f"Pengarah topik AI dilewati: {e}")
        self.finished_signal.emit(routes)


class ThumbThread(QThread):
    progress = Signal(str)
    finished_signal = Signal(dict)

    def __init__(self, job_ids=None, limit: int = 100, record: bool = False):
        super().__init__()
        self.job_ids, self.limit, self.record = job_ids, limit, record
        self._cancel = False

    def request_cancel(self):
        self._cancel = True

    def run(self):
        from datetime import date
        from app.core.publish_queue import record_backfill, send_thumbnails
        try:
            res = send_thumbnails(self.job_ids, SettingsManager.load_settings(), self.limit,
                                  progress_cb=self.progress.emit, cancel_cb=lambda: self._cancel)
        except Exception as e:
            res = {"sent": 0, "failed": 0, "skipped_limit": 0, "stopped": "", "errors": [str(e)]}
        if self.record:                       # pengiriman otomatis: catat jatah harian
            try:
                record_backfill(res, date.today().isoformat())
            except Exception:
                pass
        self.finished_signal.emit(res)


class PublishWorkerThread(QThread):
    job_progress = Signal(int, int, str)    # id job, persen, pesan
    job_finished = Signal(int, str, str)    # id job, status akhir, pesan
    all_finished = Signal(int, int)         # jumlah sukses, jumlah gagal

    def __init__(self, job_ids: list):
        super().__init__()
        self.job_ids = list(job_ids)
        self._cancel = False

    def request_cancel(self):
        self._cancel = True

    def run(self):
        settings = SettingsManager.load_settings()
        ok = failed = 0
        for job_id in self.job_ids:
            if self._cancel:
                break

            def progress(sent, total, _jid=job_id):
                self.job_progress.emit(_jid, int(sent * 100 / max(1, total)), "Mengunggah...")

            status, message = run_job(job_id, settings, progress_cb=progress, cancel_cb=lambda: self._cancel)
            if status == "done":
                ok += 1
            elif status == "failed":
                failed += 1
            self.job_finished.emit(job_id, status, message)
            if status == "pending" and self._cancel:
                break
        self.all_finished.emit(ok, failed)
