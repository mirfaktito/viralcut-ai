"""Uji unggah TikTok (server tiruan, tanpa jaringan sungguhan).  python -m unittest tests.test_tiktok -v"""
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core import publish_queue as pq, tiktok_uploader as tu
from app.core.youtube_accounts import AccountStore
from app.database import connection
from app.database.repository import PublishRepository


class Fake(BaseHTTPRequestHandler):
    state = {}

    def log_message(self, *a):
        pass

    def _send(self, status, obj):
        b = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        self._send(200, {"data": {"user": {"open_id": "OPEN1", "display_name": "Dina Kreator"}}, "error": {"code": "ok"}})

    def do_PUT(self):
        n = int(self.headers["Content-Length"])
        self.rfile.read(n)
        F = Fake.state
        F["puts"].append((self.headers["Content-Range"], n, self.headers["Content-Type"]))
        self._send(201 if self.headers["Content-Range"].endswith(str(F["size"])) and
                   int(self.headers["Content-Range"].split("-")[1].split("/")[0]) + 1 == F["size"] else 206, {})

    def do_POST(self):
        F = Fake.state
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n)
        path = self.path
        F["calls"].append((path, self.headers.get("Authorization"), raw))
        if path.startswith("/v2/oauth/token"):
            q = urllib.parse.parse_qs(raw.decode())
            F["token_q"] = q
            idx = len([c for c in F["calls"] if c[0].startswith("/v2/oauth/token")])
            return self._send(200, {"access_token": f"AT{idx}", "refresh_token": f"RT{idx}", "expires_in": 86400,
                                    "refresh_expires_in": 31536000, "open_id": "OPEN1"})
        body = json.loads(raw or b"{}")
        if path.startswith("/v2/post/publish/creator_info"):
            return self._send(200, {"data": {"privacy_level_options": F.get("options", ["SELF_ONLY", "PUBLIC_TO_EVERYONE"]),
                                             "max_video_post_duration_sec": 600}, "error": {"code": "ok"}})
        if "init" in path:
            if F.get("init_errors"):
                code = F["init_errors"].pop(0)
                return self._send(403, {"data": {}, "error": {"code": code, "message": "no"}})
            F["init_body"] = body
            F["init_path"] = path
            return self._send(200, {"data": {"publish_id": "v_pub_1", "upload_url": F["upload_url"]}, "error": {"code": "ok"}})
        if path.startswith("/v2/post/publish/status"):
            seq = F["statuses"]
            st = seq.pop(0) if len(seq) > 1 else seq[0]
            return self._send(200, {"data": st, "error": {"code": "ok"}})
        self._send(404, {})


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{cls.srv.server_port}"
        cls.base = base
        cls._orig = {k: getattr(tu, k) for k in ("TOKEN_URL", "USERINFO_URL", "CREATOR_URL", "INIT_DIRECT_URL",
                                                 "INIT_INBOX_URL", "STATUS_URL", "REVOKE_URL")}
        tu.TOKEN_URL = base + "/v2/oauth/token/"
        tu.USERINFO_URL = base + "/v2/user/info/"
        tu.CREATOR_URL = base + "/v2/post/publish/creator_info/query/"
        tu.INIT_DIRECT_URL = base + "/v2/post/publish/video/init/"
        tu.INIT_INBOX_URL = base + "/v2/post/publish/inbox/video/init/"
        tu.STATUS_URL = base + "/v2/post/publish/status/fetch/"
        tu.REVOKE_URL = base + "/v2/oauth/revoke/"

    @classmethod
    def tearDownClass(cls):
        for k, v in cls._orig.items():
            setattr(tu, k, v)
        cls.srv.shutdown()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tt_"))
        self._paths = (AccountStore.path, AccountStore.legacy_path, connection.DB_PATH)
        AccountStore.path = self.tmp / "accounts.json"
        AccountStore.legacy_path = self.tmp / "legacy.json"
        connection.DB_PATH = self.tmp / "t.db"
        connection.init_db()
        self.video = self.tmp / "klip.mp4"
        self.video.write_bytes(b"\0" * (25 * 1024 * 1024))
        Fake.state = {"puts": [], "calls": [], "size": self.video.stat().st_size, "statuses": [{"status": "PUBLISH_COMPLETE",
                      "publicaly_available_post_id": [7123]}], "upload_url": self.base + "/upload/abc?x=1"}
        self.acc = AccountStore.add(platform="tiktok", mode="direct", label="🎵 Dina", client_id="CK", client_secret="CS",
                                    access_token="AT0", refresh_token="RT0", expires_at=time.time() + 5000,
                                    refresh_expires_at=time.time() + 99999, channel_id="OPEN1", channel_title="dina")

    def tearDown(self):
        AccountStore.path, AccountStore.legacy_path, connection.DB_PATH = self._paths
        shutil.rmtree(self.tmp, ignore_errors=True)

    def job(self, **kw):
        d = {"file_path": str(self.video), "title": "Review seru", "tags": ["film", "#review"], "privacy": "public",
             "account_id": self.acc["id"]}
        d.update(kw)
        return d

    def run_upload(self, job):
        return tu.upload_job(job, {}, sleep=lambda s: None)


class HelperTests(unittest.TestCase):
    def test_pkce_is_hex_sha256(self):
        v, c = tu.make_pkce()
        self.assertTrue(43 <= len(v) <= 128)
        self.assertEqual(len(c), 64)
        int(c, 16)

    def test_chunks(self):
        self.assertEqual(tu.plan_chunks(3 * 1024 * 1024), (3 * 1024 * 1024, 1))
        c, n = tu.plan_chunks(25 * 1024 * 1024)
        self.assertEqual((c, n), (10 * 1024 * 1024, 2))

    def test_caption(self):
        self.assertEqual(tu.build_caption("Halo  dunia", ["film", "#film", "a b"]), "Halo dunia #film #ab")
        self.assertLessEqual(len(tu.build_caption("x " * 3000)), 2000)

    def test_privacy(self):
        self.assertEqual(tu.pick_privacy("public", ["SELF_ONLY"])[0], "SELF_ONLY")
        self.assertEqual(tu.pick_privacy("public", None)[0], "PUBLIC_TO_EVERYONE")
        self.assertEqual(tu.pick_privacy("garbage", None)[0], "SELF_ONLY")


class UploadTests(Base):
    def test_direct_post_success(self):
        Fake.state["statuses"] = [{"status": "PROCESSING_UPLOAD"}, {"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": [7123]}]
        res = self.run_upload(self.job())
        body = Fake.state["init_body"]
        self.assertEqual(body["post_info"]["privacy_level"], "PUBLIC_TO_EVERYONE")
        self.assertEqual(body["post_info"]["title"], "Review seru #film #review")
        self.assertEqual(body["source_info"]["total_chunk_count"], 2)
        self.assertEqual(len(Fake.state["puts"]), 2)
        self.assertTrue(Fake.state["puts"][0][0].startswith("bytes 0-10485759/"))
        self.assertEqual(res["publish_id"], "v_pub_1")
        self.assertIn("7123", res["url"])
        self.assertEqual(res["privacy"], "public")

    def test_unaudited_falls_back_to_private(self):
        Fake.state["init_errors"] = ["unaudited_client_can_only_post_to_private_accounts"]
        res = self.run_upload(self.job())
        self.assertEqual(Fake.state["init_body"]["post_info"]["privacy_level"], "SELF_ONLY")
        self.assertEqual(res["privacy"], "private")
        self.assertIn("PRIVAT", res["note"])

    def test_creator_options_limit_privacy(self):
        Fake.state["options"] = ["SELF_ONLY"]
        res = self.run_upload(self.job())
        self.assertEqual(Fake.state["init_body"]["post_info"]["privacy_level"], "SELF_ONLY")
        self.assertEqual(res["privacy"], "private")

    def test_inbox_mode(self):
        AccountStore.update(self.acc["id"], mode="inbox")
        Fake.state["statuses"] = [{"status": "SEND_TO_USER_INBOX"}]
        res = self.run_upload(self.job())
        self.assertIn("inbox", Fake.state["init_path"])
        self.assertNotIn("post_info", Fake.state["init_body"])
        self.assertEqual(res["mode"], "inbox")
        self.assertIn("Kotak masuk", res["note"])

    def test_scope_not_authorized_falls_back_to_inbox(self):
        Fake.state["init_errors"] = ["scope_not_authorized"]
        Fake.state["statuses"] = [{"status": "SEND_TO_USER_INBOX"}]
        res = self.run_upload(self.job())
        self.assertEqual(res["mode"], "inbox")
        self.assertIn("DRAF", res["note"])

    def test_failed_status_raises(self):
        Fake.state["statuses"] = [{"status": "FAILED", "fail_reason": "file_format_check_failed"}]
        with self.assertRaises(tu.TikTokError) as cm:
            self.run_upload(self.job())
        self.assertIn("Format video", str(cm.exception))

    def test_expired_token_is_refreshed_and_rotated(self):
        AccountStore.update(self.acc["id"], expires_at=time.time() - 10)
        self.run_upload(self.job())
        q = Fake.state["token_q"]
        self.assertEqual(q["grant_type"], ["refresh_token"])
        self.assertEqual(q["refresh_token"], ["RT0"])
        self.assertEqual(AccountStore.get(self.acc["id"])["refresh_token"], "RT1")

    def test_youtube_account_rejected(self):
        yt = AccountStore.add(label="YT", refresh_token="x")
        with self.assertRaises(tu.TikTokError):
            self.run_upload(self.job(account_id=yt["id"]))

    def test_deleted_account(self):
        with self.assertRaises(tu.TikTokError):
            self.run_upload(self.job(account_id="gone"))


class QueueTests(Base):
    def test_run_job_dispatches_to_tiktok(self):
        jid = PublishRepository.add_job(str(self.video), "T", "d", ["a"], "private", platform="tiktok",
                                        account_id=self.acc["id"], account_label="🎵 Dina")
        orig = tu.POLL_INTERVAL
        status, msg = pq.run_job(jid, {})
        self.assertEqual(status, "done", msg)
        job = PublishRepository.get_job(jid)
        self.assertEqual(job["remote_id"], "v_pub_1")
        self.assertEqual(job["status"], "done")
        self.assertIn("TikTok", job["message"])

    def test_run_job_failure_is_recorded(self):
        Fake.state["init_errors"] = ["spam_risk_too_many_posts"]
        jid = PublishRepository.add_job(str(self.video), "T", "d", [], "private", platform="tiktok", account_id=self.acc["id"])
        status, msg = pq.run_job(jid, {})
        self.assertEqual(status, "failed")
        self.assertIn("membatasi", PublishRepository.get_job(jid)["message"])

    def test_create_jobs_sets_platform_per_account(self):
        yt = AccountStore.add(label="YT", refresh_token="x")
        clips = [{"path": str(self.video), "title": "t", "description": "", "tags": [], "project_id": None}]
        res = pq.create_jobs(clips, [AccountStore.get(yt["id"]), AccountStore.get(self.acc["id"])], "private")
        self.assertEqual(res["created"], 2)
        plats = {j["account_id"]: j["platform"] for j in PublishRepository.list_jobs()}
        self.assertEqual(plats[yt["id"]], "youtube")
        self.assertEqual(plats[self.acc["id"]], "tiktok")

    def test_tiktok_jobs_excluded_from_youtube_only_features(self):
        jid = PublishRepository.add_job(str(self.video), "T", "d", [], "private", platform="tiktok", account_id=self.acc["id"])
        PublishRepository.update_job(jid, status="done", remote_id="p1")
        from app.core.clip_sidecar import ClipSidecar
        ClipSidecar.thumb_path(str(self.video)).write_bytes(b"x")
        self.assertEqual(pq.thumb_candidates(PublishRepository.list_jobs()), [])

    def test_account_lists_are_platform_scoped(self):
        yt = AccountStore.add(label="YT", refresh_token="x")
        self.assertEqual([a["id"] for a in AccountStore.list("youtube")], [yt["id"]])
        self.assertEqual([a["id"] for a in AccountStore.list("tiktok")], [self.acc["id"]])
        self.assertEqual(AccountStore.default()["id"], yt["id"])
        self.assertEqual(len(pq.connected_accounts()), 2)


class AuthTests(Base):
    def test_connect_flow_saves_account(self):
        def fake_browser(url):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
            self.assertEqual(q["code_challenge_method"], "S256")
            self.assertEqual(len(q["code_challenge"]), 64)
            self.assertIn("video.publish", q["scope"])

            def hit():
                time.sleep(0.2)
                urllib.request.urlopen(f"{q['redirect_uri']}?code=THECODE&state={q['state']}&scopes=x", timeout=5).read()
            threading.Thread(target=hit, daemon=True).start()

        AccountStore.remove(self.acc["id"])
        pub = tu.TikTokAuth.connect("CK", "CS", "direct", port=38455, label="Dina", open_browser=False,
                                    on_url=fake_browser, timeout=10)
        self.assertEqual(Fake.state["token_q"]["code"], ["THECODE"])
        self.assertIn("code_verifier", Fake.state["token_q"])
        self.assertEqual(pub["platform"], "tiktok")
        acc = AccountStore.list("tiktok")[0]
        self.assertEqual((acc["channel_id"], acc["refresh_token"], acc["label"]), ("OPEN1", "RT1", "🎵 Dina"))
        # menghubungkan akun yang sama lagi tidak menggandakan
        tu.TikTokAuth.connect("CK", "CS", "direct", port=38455, open_browser=False, on_url=fake_browser, timeout=10)
        self.assertEqual(len(AccountStore.list("tiktok")), 1)

    def test_wrong_state_is_ignored_until_timeout(self):
        def bad(url):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
            threading.Thread(target=lambda: (time.sleep(0.2), urllib.request.urlopen(
                f"{q['redirect_uri']}?code=X&state=WRONG", timeout=5).read()) if False else None).start()
            def hit():
                time.sleep(0.2)
                try:
                    urllib.request.urlopen(f"{q['redirect_uri']}?code=X&state=WRONG", timeout=5).read()
                except Exception:
                    pass
            threading.Thread(target=hit, daemon=True).start()
        with self.assertRaises(tu.TikTokError):
            tu.TikTokAuth.connect("CK", "CS", "direct", port=38456, open_browser=False, on_url=bad, timeout=1.5)


if __name__ == "__main__":
    unittest.main()
