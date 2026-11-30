"""Uji jadwal pintar, statistik views, dan migrasi DB. Tanpa jaringan/Qt.
python -m unittest tests.test_smart_publish -v"""
import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config
from app.core import publish_queue, publish_smart as ps, youtube_stats as ys, youtube_uploader as yu
from app.database import connection
from app.database.repository import PublishRepository


class PureTests(unittest.TestCase):
    def test_parse_slots(self):
        self.assertEqual(ps.parse_slots("18:30, 7, 12.00  25:00 9:75"), ["07:00", "12:00", "18:30"])
        self.assertEqual(ps.parse_slots(""), [])

    def test_pick_slots_spread(self):
        self.assertEqual(ps.pick_slots(["07:00", "12:00", "18:00", "21:00"], 2), ["07:00", "21:00"])
        self.assertEqual(ps.pick_slots(["12:00", "18:00"], 5), ["12:00", "18:00"])

    def test_plan_respects_max_per_day_and_start(self):
        start = datetime(2026, 11, 24, 15, 0)
        t = ps.plan_schedule(7, start, 3, ["12:00", "18:00", "20:00"])
        self.assertEqual(t[:2], ["2026-11-24 18:00", "2026-11-24 20:00"], "12:00 sudah lewat dari start")
        per_day = {}
        for x in t:
            per_day[x[:10]] = per_day.get(x[:10], 0) + 1
        self.assertTrue(all(n <= 3 for n in per_day.values()))
        self.assertEqual(len(t), 7)
        self.assertEqual(t, sorted(t))

    def test_plan_skips_full_days(self):
        start = datetime(2026, 11, 24, 0, 0)
        t = ps.plan_schedule(2, start, 2, ["12:00", "20:00"], {"2026-11-24": 2})
        self.assertTrue(all(x.startswith("2026-11-25") for x in t))

    def test_distribute_round_robin(self):
        pairs = ps.distribute([{"p": 1}, {"p": 2}, {"p": 3}], [{"id": "A"}, {"id": "B"}])
        self.assertEqual([a["id"] for _, a in pairs], ["A", "B", "A"])

    def test_summary(self):
        jobs = [{"status": "done", "remote_id": "a", "views": 10, "title": "x", "scheduled_at": "2026-11-24 12:00"},
                {"status": "done", "remote_id": "b", "views": 500, "title": "y", "scheduled_at": "2026-11-24 20:00"},
                {"status": "done", "remote_id": "c", "views": 5, "title": "z", "scheduled_at": "2026-11-25 12:00"},
                {"status": "done", "remote_id": "d", "views": 1, "title": "w", "scheduled_at": "2026-11-25 20:00"},
                {"status": "pending", "views": None}]
        s = ps.performance_summary(jobs)
        self.assertEqual(s["n"], 4)
        self.assertEqual(s["best"][0]["title"], "y")
        self.assertEqual(s["by_hour"][0][0], 20)
        self.assertIn("views", ps.format_summary(s))
        self.assertIn("Belum ada", ps.format_summary(ps.performance_summary([])))

    def test_parse_statistics(self):
        body = {"items": [{"id": "a", "statistics": {"viewCount": "12", "likeCount": "3"}}, {"id": "b", "statistics": {}}]}
        self.assertEqual(ys.parse_statistics(body), {"a": {"views": 12, "likes": 3, "comments": 0},
                                                     "b": {"views": 0, "likes": 0, "comments": 0}})


class DbCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="smart_test_"))
        self._db = connection.DB_PATH
        connection.DB_PATH = self.tmp / "t.db"
        connection.init_db()

    def tearDown(self):
        connection.DB_PATH = self._db
        shutil.rmtree(self.tmp, ignore_errors=True)

    def clips(self, n):
        out = []
        for i in range(n):
            p = self.tmp / f"clip{i}.mp4"
            p.write_bytes(b"x")
            out.append({"path": str(p), "title": f"T{i}", "description": "", "tags": []})
        return out

    def test_smart_create_jobs_distribute_and_limit(self):
        accs = [{"id": "A", "label": "A"}, {"id": "B", "label": "B"}]
        opts = {"max_per_day": 2, "slots": ["12:00", "20:00"], "distribute": True}
        res = publish_queue.create_jobs(self.clips(6), accs, "private", datetime(2026, 11, 24, 0, 0), smart=opts)
        self.assertEqual(res["created"], 6, "6 klip -> 6 job (bukan 12)")
        jobs = PublishRepository.list_jobs()
        for acc in ("A", "B"):
            days = {}
            for j in jobs:
                if j["account_id"] == acc:
                    days[j["scheduled_at"][:10]] = days.get(j["scheduled_at"][:10], 0) + 1
            self.assertEqual(sorted(days.values()), [1, 2], f"channel {acc}: 3 klip, maks 2/hari")
        self.assertEqual(len({j["file_path"] for j in jobs}), 6, "tiap klip hanya di satu channel")

    def test_smart_respects_existing_queue_and_dedup(self):
        accs = [{"id": "A", "label": "A"}]
        opts = {"max_per_day": 2, "slots": ["12:00", "20:00"], "distribute": False}
        c = self.clips(3)
        publish_queue.create_jobs(c[:2], accs, "private", datetime(2026, 11, 24, 0, 0), smart=opts)
        res = publish_queue.create_jobs(c, accs, "private", datetime(2026, 11, 24, 0, 0), smart=opts)
        self.assertEqual((res["created"], res["skipped"]), (1, 2))
        last = max(j["scheduled_at"] for j in PublishRepository.list_jobs())
        self.assertTrue(last.startswith("2026-11-25"), "hari pertama sudah penuh -> pindah ke besok")

    def test_classic_mode_unchanged(self):
        accs = [{"id": "A", "label": "A"}, {"id": "B", "label": "B"}]
        res = publish_queue.create_jobs(self.clips(2), accs, "private", datetime(2026, 11, 24, 10, 0), 24.0, 30.0)
        self.assertEqual(res["created"], 4)

    def test_stats_columns_and_refresh(self):
        jid = PublishRepository.add_job(str(self.tmp / "v.mp4"), "T", "", [], account_id="A")
        PublishRepository.update_job(jid, status="done", remote_id="VID1")
        orig_http, orig_tok = yu._http, yu.YouTubeAuth.get_access_token
        yu._http = lambda m, url, headers=None, data=None, timeout=0: (
            200, {}, json.dumps({"items": [{"id": "VID1", "statistics": {"viewCount": "42", "likeCount": "5",
                                                                           "commentCount": "2"}}]}).encode())
        yu.YouTubeAuth.get_access_token = staticmethod(lambda *a, **k: "TOKEN")
        try:
            res = ys.refresh_stats({})
        finally:
            yu._http, yu.YouTubeAuth.get_access_token = orig_http, orig_tok
        self.assertEqual(res["updated"], 1)
        j = PublishRepository.get_job(jid)
        self.assertEqual((j["views"], j["likes"], j["comments"]), (42, 5, 2))


if __name__ == "__main__":
    unittest.main()


class JobsSignatureTests(unittest.TestCase):
    def test_same_data_same_signature_and_change_detected(self):
        from app.core.publish_queue import jobs_signature
        jobs = [{"id": 1, "title": "a", "status": "done", "views": 5}]
        acc = [{"id": "x", "label": "L", "channel_title": "C"}]
        self.assertEqual(jobs_signature(jobs, acc), jobs_signature([dict(jobs[0])], list(acc)))
        self.assertNotEqual(jobs_signature(jobs, acc), jobs_signature([{**jobs[0], "views": 6}], acc))
        self.assertNotEqual(jobs_signature(jobs, acc), jobs_signature(jobs, [{**acc[0], "label": "M"}]))


class ChannelFilterTests(unittest.TestCase):
    JOBS = [{"id": 1, "account_id": "a", "account_label": "@A", "status": "pending"},
            {"id": 2, "account_id": "a", "account_label": "@A", "status": "done"},
            {"id": 3, "account_id": "b", "account_label": "@B", "status": "failed"},
            {"id": 4, "account_id": "gone", "account_label": "@Lama", "status": "done"},
            {"id": 5, "account_id": "", "account_label": "", "status": "uploading"}]
    ACCS = [{"id": "b", "label": "@B"}, {"id": "a", "label": "@A"}, {"id": "c", "label": "@Kosong"}]

    def test_filter_by_channel_and_status(self):
        f = publish_queue.filter_jobs
        self.assertEqual([j["id"] for j in f(self.JOBS)], [1, 2, 3, 4, 5])
        self.assertEqual([j["id"] for j in f(self.JOBS, "a")], [1, 2])
        self.assertEqual([j["id"] for j in f(self.JOBS, "a", "done")], [2])
        self.assertEqual([j["id"] for j in f(self.JOBS, "", "pending")], [1, 5])      # 'mengunggah' ikut kelompok menunggu
        self.assertEqual([j["id"] for j in f(self.JOBS, "b", "failed")], [3])
        self.assertEqual(f(self.JOBS, "nope"), [])

    def test_channel_counts(self):
        out = publish_queue.channel_counts(self.JOBS, self.ACCS)
        self.assertEqual([(a, n) for a, _, n in out if a in ("a", "b", "c")], [("a", 2), ("b", 1), ("c", 0)])   # terurut nama, 0 tetap tampil
        labels = {a: l for a, l, _ in out}
        self.assertEqual(labels["gone"], "@Lama (dihapus)")
        self.assertIn("", labels)                                                      # job tanpa channel tetap bisa dilihat
        self.assertEqual(sum(n for _, _, n in out), len(self.JOBS))
