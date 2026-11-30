"""Uji banyak channel YouTube (v1.13.0): penyimpanan akun, migrasi token lama, token per channel, alur connect,
pembuatan job per (klip x channel). Tanpa jaringan: HTTP & browser dipalsukan.
python -m unittest tests.test_multi_channel -v"""
import json
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core import publish_queue, youtube_uploader as yu
from app.core.youtube_accounts import AccountStore
from app.database.connection import init_db
from app.database.repository import PublishRepository


class FakeHttp:
    """Pengganti yu._http: mencatat permintaan dan membalas sesuai URL."""
    def __init__(self):
        self.calls = []
        self.channel = ("UC_AAA", "Channel A")
        self.refresh_error = {}                       # refresh_token -> kode error
        self.counter = 0

    def __call__(self, method, url, headers=None, data=None, timeout=120.0):
        body = urllib.parse.parse_qs((data or b"").decode()) if data else {}
        self.calls.append((method, url, body))
        if url == yu.TOKEN_URL:
            if body.get("grant_type") == ["authorization_code"]:
                self.counter += 1
                return 200, {}, json.dumps({"access_token": f"AT{self.counter}", "refresh_token": f"RT{self.counter}",
                                            "expires_in": 3600}).encode()
            rt = body["refresh_token"][0]
            if rt in self.refresh_error:
                return 400, {}, json.dumps({"error": self.refresh_error[rt]}).encode()
            return 200, {}, json.dumps({"access_token": f"NEW-{rt}-{body['client_id'][0]}", "expires_in": 3600}).encode()
        if url.startswith(yu.CHANNELS_URL):
            return 200, {}, json.dumps({"items": [{"id": self.channel[0], "snippet": {"title": self.channel[1]}}]}).encode()
        return 200, {}, b"{}"


class BaseCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mc_test_"))
        self._paths = (AccountStore.path, AccountStore.legacy_path)
        AccountStore.path = self.tmp / "youtube_accounts.json"
        AccountStore.legacy_path = self.tmp / "youtube_token.json"
        self.http = FakeHttp()
        self._orig_http = yu._http
        yu._http = self.http

    def tearDown(self):
        yu._http = self._orig_http
        AccountStore.path, AccountStore.legacy_path = self._paths
        shutil.rmtree(self.tmp, ignore_errors=True)


class AccountStoreTests(BaseCase):
    def test_add_update_remove_and_default(self):
        a = AccountStore.add(label="A", refresh_token="r1", channel_id="UC1")
        b = AccountStore.add(label="B", refresh_token="r2", channel_id="UC2")
        self.assertEqual(AccountStore.default()["id"], a["id"])
        AccountStore.update(a["id"], refresh_token="")
        self.assertEqual(AccountStore.default()["id"], b["id"], "default = akun terhubung pertama")
        self.assertEqual(AccountStore.find_by_channel("UC2")["id"], b["id"])
        self.assertTrue(AccountStore.remove(a["id"]))
        self.assertIsNone(AccountStore.get(a["id"]))
        self.assertFalse(AccountStore.remove("tidak-ada"))

    def test_unique_label(self):
        AccountStore.add(label="Utama")
        self.assertEqual(AccountStore.unique_label("Utama"), "Utama (2)")
        self.assertEqual(AccountStore.unique_label("Lain"), "Lain")

    def test_migrate_legacy_token_once(self):
        AccountStore.legacy_path.write_text(json.dumps({"refresh_token": "OLD", "access_token": "x", "expires_at": 1}))
        acc = AccountStore.migrate_legacy({"youtube_client_id": "cid", "youtube_client_secret": "sec"})
        self.assertEqual((acc["label"], acc["refresh_token"], acc["client_id"]), ("Channel utama", "OLD", "cid"))
        self.assertIsNone(AccountStore.migrate_legacy({}), "tidak boleh migrasi dua kali")
        self.assertEqual(len(AccountStore.list()), 1)
        self.assertTrue(AccountStore.legacy_path.exists(), "file lama tidak dihapus")

    def test_migrate_skips_without_refresh_token(self):
        AccountStore.legacy_path.write_text(json.dumps({"access_token": "x"}))
        self.assertIsNone(AccountStore.migrate_legacy({}))
        self.assertEqual(AccountStore.list(), [])


class TokenTests(BaseCase):
    def test_each_account_refreshes_with_its_own_credentials(self):
        a = AccountStore.add(label="A", refresh_token="RA", client_id="CID-A", client_secret="S-A")
        b = AccountStore.add(label="B", refresh_token="RB", client_id="CID-B", client_secret="S-B")
        ta = yu.YouTubeAuth.get_access_token("GLOBAL", "G", account_id=a["id"])
        tb = yu.YouTubeAuth.get_access_token("GLOBAL", "G", account_id=b["id"])
        self.assertEqual(ta, "NEW-RA-CID-A")
        self.assertEqual(tb, "NEW-RB-CID-B")
        n_calls = len(self.http.calls)
        self.assertEqual(yu.YouTubeAuth.get_access_token("GLOBAL", "G", account_id=a["id"]), ta)
        self.assertEqual(len(self.http.calls), n_calls, "token masih berlaku -> tidak refresh lagi")

    def test_account_without_own_credentials_uses_global(self):
        a = AccountStore.add(label="A", refresh_token="RA")
        self.assertEqual(yu.YouTubeAuth.get_access_token("GCID", "GS", account_id=a["id"]), "NEW-RA-GCID")

    def test_invalid_grant_disconnects_only_that_account(self):
        a = AccountStore.add(label="A", refresh_token="RA")
        b = AccountStore.add(label="B", refresh_token="RB")
        self.http.refresh_error["RA"] = "invalid_grant"
        with self.assertRaises(yu.YouTubeError) as cm:
            yu.YouTubeAuth.get_access_token("c", "s", account_id=a["id"])
        self.assertIn("A", str(cm.exception))
        self.assertFalse(yu.YouTubeAuth.is_connected(a["id"]))
        self.assertTrue(yu.YouTubeAuth.is_connected(b["id"]))
        self.assertTrue(yu.YouTubeAuth.is_connected())

    def test_deleted_channel_gives_clear_error(self):
        with self.assertRaises(yu.YouTubeError) as cm:
            yu.YouTubeAuth.get_access_token("c", "s", account_id="sudah-dihapus")
        self.assertIn("dihapus", str(cm.exception))

    def test_disconnect_removes_only_selected(self):
        a = AccountStore.add(label="A", refresh_token="RA")
        b = AccountStore.add(label="B", refresh_token="RB")
        yu.YouTubeAuth.disconnect(a["id"])
        self.assertEqual([x["id"] for x in AccountStore.list()], [b["id"]])
        self.assertTrue(any(u == yu.REVOKE_URL for _, u, _ in self.http.calls))


class UploadRoutingTests(BaseCase):
    def test_upload_job_uses_token_of_the_jobs_channel(self):
        a = AccountStore.add(label="Kanal A", refresh_token="RA", client_id="CA", client_secret="SA")
        b = AccountStore.add(label="Kanal B", refresh_token="RB", client_id="CB", client_secret="SB")
        seen = {}
        orig = yu.upload_video

        def fake_upload(path, body, get_token, **k):
            seen["token"] = get_token(False)
            return {"id": "VID123", "status": {"privacyStatus": "private"}}
        yu.upload_video = fake_upload
        try:
            res = yu.upload_job({"file_path": "x.mp4", "title": "T", "description": "d", "tags": [],
                                 "privacy": "private", "account_id": b["id"]}, {})
        finally:
            yu.upload_video = orig
        self.assertEqual(seen["token"], "NEW-RB-CB")
        self.assertEqual(res["channel"], "Kanal B")
        self.assertEqual(res["url"], "https://www.youtube.com/watch?v=VID123")
        _ = a

    def test_job_for_deleted_channel_fails_before_upload(self):
        AccountStore.add(label="A", refresh_token="RA")
        with self.assertRaises(yu.YouTubeError):
            yu.upload_job({"file_path": "x.mp4", "title": "T", "account_id": "hilang"}, {})


class ConnectFlowTests(BaseCase):
    def _connect(self, **kw):
        """Jalankan connect() dengan 'browser' palsu yang langsung memanggil redirect URI."""
        def on_url(url):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            redirect, state = q["redirect_uri"][0], q["state"][0]
            threading.Thread(target=lambda: urllib.request.urlopen(f"{redirect}/?code=CODE&state={state}", timeout=10).read(),
                             daemon=True).start()
        return yu.YouTubeAuth.connect("cid", "sec", timeout=20, open_browser=False, on_url=on_url, **kw)

    def test_connect_adds_channel_with_name_and_scopes(self):
        acc = self._connect()
        self.assertEqual(acc["channel_title"], "Channel A")
        self.assertEqual(acc["label"], "Channel A")
        self.assertTrue(acc["connected"])
        self.assertNotIn("refresh_token", acc, "view publik tidak boleh membawa rahasia")
        self.assertIn("youtube.readonly", yu.SCOPE)
        self.assertEqual(len(AccountStore.list()), 1)

    def test_same_channel_updates_instead_of_duplicating_and_other_channel_adds(self):
        self._connect()
        self._connect()
        self.assertEqual(len(AccountStore.list()), 1)
        self.http.channel = ("UC_BBB", "Channel B")
        self._connect(label="Kanal Kedua")
        accs = AccountStore.list()
        self.assertEqual(sorted(a["label"] for a in accs), ["Channel A", "Kanal Kedua"])

    def test_label_clash_gets_suffix(self):
        self._connect(label="Utama")
        self.http.channel = ("UC_CCC", "Lain")
        self._connect(label="Utama")
        self.assertEqual(sorted(a["label"] for a in AccountStore.list()), ["Utama", "Utama (2)"])


class JobCreationTests(BaseCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        super().setUp()
        self.ids = []
        self.a = AccountStore.add(label="A", refresh_token="RA")
        self.b = AccountStore.add(label="B", refresh_token="RB")
        self.clips = [{"path": str(self.tmp / f"c{i}.mp4"), "title": f"T{i}", "description": "d", "tags": []}
                      for i in range(3)]

    def tearDown(self):
        for i in self.ids:
            PublishRepository.delete_job(i)
        super().tearDown()

    def test_clip_times_channel_makes_one_job_per_pair_with_schedule_offsets(self):
        start = datetime(2026, 12, 1, 9, 0)
        res = publish_queue.create_jobs(self.clips, [self.a, self.b], "private", start, 2.0, 30)
        self.ids += res["ids"]
        self.assertEqual((res["created"], res["skipped"]), (6, 0))
        jobs = [PublishRepository.get_job(i) for i in res["ids"]]
        pairs = {(j["file_path"], j["account_label"]): j["scheduled_at"] for j in jobs}
        self.assertEqual(pairs[(self.clips[0]["path"], "A")], "2026-12-01 09:00")
        self.assertEqual(pairs[(self.clips[0]["path"], "B")], "2026-12-01 09:30")
        self.assertEqual(pairs[(self.clips[2]["path"], "A")], "2026-12-01 13:00")
        self.assertEqual({j["account_id"] for j in jobs}, {self.a["id"], self.b["id"]})

    def test_duplicates_skipped_but_new_channel_gets_its_own_job(self):
        r1 = publish_queue.create_jobs(self.clips[:1], [self.a], "private")
        r2 = publish_queue.create_jobs(self.clips[:1], [self.a, self.b], "private")
        self.ids += r1["ids"] + r2["ids"]
        self.assertEqual((r2["created"], r2["skipped"]), (1, 1))
        self.assertIsNone(PublishRepository.get_job(r2["ids"][0])["scheduled_at"])

    def test_orphan_jobs_are_assigned_to_migrated_account(self):
        orphan = PublishRepository.add_job(str(self.tmp / "old.mp4"), "Lama", "d", [], "private")
        self.ids.append(orphan)
        n = PublishRepository.assign_orphan_jobs(self.a["id"], "Channel utama")
        self.assertGreaterEqual(n, 1)
        j = PublishRepository.get_job(orphan)
        self.assertEqual((j["account_id"], j["account_label"]), (self.a["id"], "Channel utama"))


class CandidateVisibilityTests(BaseCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        super().setUp()
        self.ids = []
        self.a = AccountStore.add(label="Inspiranesia", refresh_token="RA")
        self.b = AccountStore.add(label="KertasTiket", refresh_token="RB")
        self.out = self.tmp / "out"
        self.out.mkdir()
        self.files = []
        for i in range(3):
            f = self.out / f"viral_clip_916_{i}_10s.mp4"
            f.write_bytes(b"x")
            self.files.append(str(f))
        from app.database import repository as repo
        from app.utils.settings_manager import SettingsManager
        self._patches = [(repo.ClipRepository, "get_clips", repo.ClipRepository.get_clips),
                         (SettingsManager, "get_output_dir", SettingsManager.get_output_dir)]
        repo.ClipRepository.get_clips = staticmethod(lambda project_id=None: [])
        SettingsManager.get_output_dir = staticmethod(lambda: str(self.out))

    def tearDown(self):
        for obj, name, orig in self._patches:
            setattr(obj, name, orig)
        for i in self.ids:
            PublishRepository.delete_job(i)
        super().tearDown()

    def _clip(self, path):
        return {"path": path, "title": "T", "description": "d", "tags": []}

    def test_candidate_visible_truth_table(self):
        v = publish_queue.candidate_visible
        self.assertTrue(v([], {"A"}, False))
        self.assertFalse(v(["A"], {"A"}, False), "sudah di antrean -> disembunyikan (kasus di screenshot)")
        self.assertFalse(v(["A"], {"A", "B"}, False), "tanpa opsi tampilkan, tetap disembunyikan")
        self.assertFalse(v(["A"], {"A"}, True), "opsi aktif tapi channel terpilih sudah punya klip itu")
        self.assertTrue(v(["A"], {"A", "B"}, True))
        self.assertTrue(v(["A"], {"B"}, True))
        self.assertFalse(v(["A"], set(), True))

    def test_collect_candidates_hides_fully_queued_and_reports_partial(self):
        r1 = publish_queue.create_jobs([self._clip(self.files[0])], [self.b], "private")          # klip 0: hanya KertasTiket
        r2 = publish_queue.create_jobs([self._clip(self.files[2])], [self.a, self.b], "private")  # klip 2: kedua channel
        self.ids += r1["ids"] + r2["ids"]
        got = {Path(c["path"]).name: c for c in publish_queue.collect_candidates()}
        self.assertIn(Path(self.files[1]).name, got)
        self.assertEqual(got[Path(self.files[1]).name]["queued_ids"], [])
        self.assertEqual(got[Path(self.files[0]).name]["queued_ids"], [self.b["id"]])
        self.assertNotIn(Path(self.files[2]).name, got, "sudah di antrean untuk semua channel -> tidak muncul lagi")
        # simulasi dialog: hanya KertasTiket dicentang -> klip 0 disembunyikan di kedua mode
        c0 = got[Path(self.files[0]).name]
        self.assertFalse(publish_queue.candidate_visible(c0["queued_ids"], {self.b["id"]}, False))
        self.assertFalse(publish_queue.candidate_visible(c0["queued_ids"], {self.b["id"]}, True))
        self.assertTrue(publish_queue.candidate_visible(c0["queued_ids"], {self.a["id"], self.b["id"]}, True))

    def test_queued_ids_for_manual_files(self):
        r = publish_queue.create_jobs([self._clip(self.files[0])], [self.a], "private")
        self.ids += r["ids"]
        self.assertEqual(publish_queue.queued_ids_for(self.files[0]), [self.a["id"]])
        self.assertEqual(publish_queue.queued_ids_for(self.files[1]), [])


class QueueOrderTests(BaseCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        super().setUp()
        self.ids = []
        self.acc = AccountStore.add(label="A", refresh_token="RA")

    def tearDown(self):
        for i in self.ids:
            PublishRepository.delete_job(i)
        super().tearDown()

    def _clips(self):
        # urutan tampil di dialog = terbaru dulu: part3, part2, part1 (seperti di screenshot pengguna)
        return [{"path": str(self.tmp / f"review_Film_part{n}.mp4"), "title": f"Part {n}", "description": "d", "tags": [],
                 "name": f"review_Film_part{n}.mp4"} for n in (3, 2, 1)]

    def test_natural_key(self):
        names = ["clip_10.mp4", "clip_2.mp4", "Clip_1.mp4"]
        self.assertEqual(sorted(names, key=publish_queue.natural_key), ["Clip_1.mp4", "clip_2.mp4", "clip_10.mp4"])

    def test_first_checked_gets_first_slot(self):
        shown = self._clips()
        order = publish_queue.CheckOrder()
        for n in (1, 2, 3):                                          # pengguna mencentang part1, lalu part2, lalu part3
            order.set(str(self.tmp / f"review_Film_part{n}.mp4"), True)
        picked = order.pick(shown)
        self.assertEqual([c["title"] for c in picked], ["Part 1", "Part 2", "Part 3"])
        res = publish_queue.create_jobs(picked, [self.acc], "private", datetime(2026, 12, 1, 12, 0), 3.0)
        self.ids += res["ids"]
        sched = {PublishRepository.get_job(i)["title"]: PublishRepository.get_job(i)["scheduled_at"] for i in res["ids"]}
        self.assertEqual(sched, {"Part 1": "2026-12-01 12:00", "Part 2": "2026-12-01 15:00", "Part 3": "2026-12-01 18:00"})

    def test_custom_check_order_is_respected_and_uncheck_renumbers(self):
        shown = self._clips()
        order = publish_queue.CheckOrder()
        p = lambda n: str(self.tmp / f"review_Film_part{n}.mp4")
        for n in (2, 3, 1):
            order.set(p(n), True)
        self.assertEqual([c["title"] for c in order.pick(shown)], ["Part 2", "Part 3", "Part 1"])
        self.assertEqual(order.number(p(1)), 3)
        order.set(p(3), False)
        self.assertEqual([c["title"] for c in order.pick(shown)], ["Part 2", "Part 1"])
        self.assertEqual((order.number(p(1)), order.number(p(3))), (2, 0))

    def test_select_all_uses_natural_name_order_not_display_order(self):
        shown = self._clips()                                         # tampil: 3,2,1
        order = publish_queue.CheckOrder()
        order.add_many([c["path"] for c in shown])
        self.assertEqual([c["title"] for c in order.pick(shown)], ["Part 1", "Part 2", "Part 3"])

    def test_table_order_is_upload_order_with_done_last(self):
        jobs = [{"id": 5, "status": "pending", "scheduled_at": "2026-12-01 18:00"},
                {"id": 6, "status": "pending", "scheduled_at": "2026-12-01 12:00"},
                {"id": 7, "status": "pending", "scheduled_at": None},
                {"id": 8, "status": "failed", "scheduled_at": None},
                {"id": 2, "status": "done", "scheduled_at": "2026-11-01 09:00"},
                {"id": 3, "status": "done", "scheduled_at": None}]
        self.assertEqual([j["id"] for j in sorted(jobs, key=publish_queue.queue_sort_key)], [6, 5, 7, 8, 3, 2])


if __name__ == "__main__":
    unittest.main(verbosity=2)
