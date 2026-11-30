"""Uji pengiriman thumbnail kustom ke YouTube (server tiruan, tanpa jaringan sungguhan).
python -m unittest tests.test_thumbnail_upload -v"""
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core import publish_queue as pq, youtube_uploader as yu
from app.core.clip_sidecar import ClipSidecar
from app.database import connection
from app.database.repository import PublishRepository


class Fake(BaseHTTPRequestHandler):
    plan = []          # daftar (status, json_body) yang dikembalikan berurutan
    seen = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n)
        Fake.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                          "ctype": self.headers.get("Content-Type"), "len": len(body)})
        status, payload = Fake.plan.pop(0) if Fake.plan else (200, "{}")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(payload.encode())


def err(reason, msg="x"):
    return '{"error": {"code": 403, "message": "%s", "errors": [{"reason": "%s"}]}}' % (msg, reason)


class ThumbTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls._orig = yu.THUMB_URL
        yu.THUMB_URL = f"http://127.0.0.1:{cls.srv.server_port}/upload/youtube/v3/thumbnails/set"

    @classmethod
    def tearDownClass(cls):
        yu.THUMB_URL = cls._orig
        cls.srv.shutdown()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="thumb_"))
        self.img = self.tmp / "a_thumb.jpg"
        self.img.write_bytes(b"\xff\xd8\xff" + b"x" * 5000)
        Fake.plan, Fake.seen = [], []
        self.tokens = []
        self.get_token = lambda force=False: (self.tokens.append(force) or ("T2" if force else "T1"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_success_sends_image_with_video_id(self):
        yu.set_thumbnail("VID123", str(self.img), self.get_token)
        s = Fake.seen[0]
        self.assertIn("videoId=VID123", s["path"])
        self.assertIn("uploadType=media", s["path"])
        self.assertEqual((s["auth"], s["ctype"], s["len"]), ("Bearer T1", "image/jpeg", 5003))

    def test_401_refreshes_token_once(self):
        Fake.plan = [(401, "{}"), (200, "{}")]
        yu.set_thumbnail("V", str(self.img), self.get_token)
        self.assertEqual(self.tokens, [False, True])
        self.assertEqual(Fake.seen[1]["auth"], "Bearer T2")

    def test_forbidden_gives_verification_hint(self):
        Fake.plan = [(403, err("forbidden", "The authenticated user doesn't have permissions to upload and set custom video thumbnails."))]
        with self.assertRaises(yu.YouTubeError) as cm:
            yu.set_thumbnail("V", str(self.img), self.get_token)
        self.assertIn("youtube.com/verify", str(cm.exception))

    def test_video_not_ready_is_retried(self):
        Fake.plan = [(404, "{}"), (404, "{}"), (200, "{}")]
        yu.set_thumbnail("V", str(self.img), self.get_token, sleep=lambda s: None)
        self.assertEqual(len(Fake.seen), 3)

    def test_local_validation(self):
        with self.assertRaises(yu.YouTubeError):
            yu.set_thumbnail("V", str(self.tmp / "none.jpg"), self.get_token)
        big = self.tmp / "big.jpg"
        big.write_bytes(b"x" * (yu.MAX_THUMB_BYTES + 1))
        with self.assertRaises(yu.YouTubeError) as cm:
            yu.set_thumbnail("V", str(big), self.get_token)
        self.assertIn("2 MB", str(cm.exception))
        self.assertEqual(Fake.seen, [])

    def test_note_replaces_not_stacks(self):
        m = pq.with_thumb_note("Terunggah (public).", "failed", "ditolak")
        self.assertTrue(m.endswith("⚠️ Thumbnail: ditolak"))
        m = pq.with_thumb_note(m, "ok")
        self.assertEqual(m, "Terunggah (public). 🖼 Thumbnail terkirim.")
        self.assertEqual(pq.with_thumb_note(m, "none"), "Terunggah (public).")


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="thumbq_"))
        self._db = connection.DB_PATH
        connection.DB_PATH = self.tmp / "t.db"
        connection.init_db()
        self._set, self._tok = yu.set_thumbnail, yu.YouTubeAuth.get_access_token
        self.calls = []
        yu.YouTubeAuth.get_access_token = staticmethod(lambda *a, **k: "T")
        self.behaviour = lambda vid: None

        def fake(video_id, path, get_token, **k):
            self.calls.append(video_id)
            self.behaviour(video_id)
        yu.set_thumbnail = fake

    def tearDown(self):
        yu.set_thumbnail, yu.YouTubeAuth.get_access_token = self._set, self._tok
        connection.DB_PATH = self._db
        shutil.rmtree(self.tmp, ignore_errors=True)

    def job(self, i, done=True, with_thumb=True, thumb_status=None):
        v = self.tmp / f"clip{i}.mp4"
        v.write_bytes(b"x")
        if with_thumb:
            ClipSidecar.thumb_path(v).write_bytes(b"\xff\xd8\xffx")
        jid = PublishRepository.add_job(str(v), f"T{i}", "", [], "public")
        if done:
            PublishRepository.update_job(jid, status="done", remote_id=f"VID{i}", message="Terunggah (public).",
                                         **({"thumb_status": thumb_status} if thumb_status else {}))
        return jid

    def test_candidates(self):
        a = self.job(1)
        self.job(2, with_thumb=False)              # tidak ada file thumbnail
        self.job(3, thumb_status="ok")             # sudah terkirim
        self.job(4, done=False)                    # belum terunggah
        ids = [j["id"] for j in pq.thumb_candidates(PublishRepository.list_jobs())]
        self.assertEqual(ids, [a])
        self.assertEqual(pq.thumb_candidates(PublishRepository.list_jobs(), [999]), [])

    def test_send_updates_db_and_respects_limit(self):
        ids = [self.job(i) for i in range(1, 6)]
        res = pq.send_thumbnails(None, {}, limit=3)
        self.assertEqual((res["sent"], res["skipped_limit"]), (3, 2))
        rows = {j["id"]: j for j in PublishRepository.list_jobs()}
        ok = [j for j in rows.values() if j["thumb_status"] == "ok"]
        self.assertEqual(len(ok), 3)
        self.assertTrue(all("🖼 Thumbnail terkirim." in j["message"] for j in ok))
        self.assertEqual(sum(1 for j in rows.values() if j["thumb_status"] is None), 2)
        res = pq.send_thumbnails(None, {}, limit=10)             # yang sudah ok tidak dikirim ulang
        self.assertEqual(res["sent"], 2)
        self.assertEqual(len(self.calls), 5)

    def test_forbidden_stops_whole_batch(self):
        for i in range(1, 5):
            self.job(i)

        def boom(vid):
            raise yu.YouTubeError(yu.THUMB_FORBIDDEN, reason="forbidden")
        self.behaviour = boom
        res = pq.send_thumbnails(None, {}, limit=10)
        self.assertEqual(len(self.calls), 1)                     # berhenti di yang pertama
        self.assertIn("verify", res["stopped"])
        j = PublishRepository.list_jobs()[0]
        self.assertEqual(j["thumb_status"], "failed")

    def test_quota_stops_batch(self):
        for i in range(1, 4):
            self.job(i)

        def boom(vid):
            raise yu.YouTubeError("Kuota harian YouTube API habis.", reason="quotaExceeded")
        self.behaviour = boom
        res = pq.send_thumbnails(None, {}, limit=10)
        self.assertEqual(len(self.calls), 1)
        self.assertIn("Kuota", res["stopped"])


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.store = {}
        self._l, self._s = pq.SettingsManager.load_settings, pq.SettingsManager.save_settings
        pq.SettingsManager.load_settings = staticmethod(lambda: dict(self.store))
        pq.SettingsManager.save_settings = staticmethod(lambda d: self.store.update(d))

    def tearDown(self):
        pq.SettingsManager.load_settings, pq.SettingsManager.save_settings = self._l, self._s

    def test_budget_rules(self):
        d = "2026-11-26"
        self.assertEqual(pq.backfill_budget({}, d), pq.BACKFILL_DAILY)
        self.assertEqual(pq.backfill_budget({"thumb_backfill_enabled": False}, d), 0)
        self.assertEqual(pq.backfill_budget({"youtube_set_thumbnail": False}, d), 0)
        self.assertEqual(pq.backfill_budget({"thumb_backfill": {"day": d, "count": 30, "blocked": ""}}, d), pq.BACKFILL_DAILY - 30)
        self.assertEqual(pq.backfill_budget({"thumb_backfill": {"day": d, "count": 999, "blocked": ""}}, d), 0)
        self.assertEqual(pq.backfill_budget({"thumb_backfill": {"day": d, "count": 1, "blocked": "kuota"}}, d), 0)
        # hari baru: jatah dan blokir direset
        self.assertEqual(pq.backfill_budget({"thumb_backfill": {"day": "2026-11-25", "count": 999, "blocked": "x"}}, d), pq.BACKFILL_DAILY)

    def test_record_accumulates_and_blocks(self):
        d = "2026-11-26"
        pq.record_backfill({"sent": 10, "failed": 2, "stopped": ""}, d)
        pq.record_backfill({"sent": 5, "failed": 0, "stopped": ""}, d)
        self.assertEqual(self.store["thumb_backfill"]["count"], 17)
        self.assertEqual(pq.backfill_budget(self.store, d), pq.BACKFILL_DAILY - 17)
        pq.record_backfill({"sent": 0, "failed": 1, "stopped": "Channel belum boleh memakai thumbnail kustom."}, d)
        self.assertEqual(pq.backfill_budget(self.store, d), 0)
        self.assertEqual(pq.backfill_budget(self.store, "2026-11-27"), pq.BACKFILL_DAILY)    # besok dicoba lagi
        pq.record_backfill({"sent": 0, "failed": 0, "stopped": "Dibatalkan."}, "2026-11-27")  # batal manual bukan blokir
        self.assertEqual(pq.backfill_budget(self.store, "2026-11-27"), pq.BACKFILL_DAILY)


if __name__ == "__main__":
    unittest.main()
