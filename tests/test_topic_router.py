"""Uji pengarah topik per channel. python -m unittest tests.test_topic_router -v"""
import json
import shutil
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core import publish_queue, topic_router as tr
from app.core.metadata_generator import MetadataGenerator
from app.database import connection
from app.database.repository import PublishRepository

PROFILES = [tr.Profile("A", "Inspiranesia", ["uang", "investasi", "saham", "crypto"]),
            tr.Profile("B", "Kertas Tiket", ["gim", "game", "zelda", "final fantasy"])]


def clip(path, title, desc="", tags=None):
    return {"path": path, "title": title, "description": desc, "tags": tags or []}


class KeywordTests(unittest.TestCase):
    def test_parse_keywords(self):
        self.assertEqual(tr.parse_keywords(" Uang, investasi;Saham\ncrypto, uang , x"), ["uang", "investasi", "saham", "crypto"])

    def test_prefix_match_allows_suffix_but_not_midword(self):
        self.assertEqual(tr.keyword_hits("Investasinya aman? ", ["investasi"]), ["investasi"])
        self.assertEqual(tr.keyword_hits("Tabungan nasional", ["gunan"]), [], "tidak cocok di tengah kata")
        self.assertEqual(tr.keyword_hits("Final Fantasy VII", ["final fantasy"]), ["final fantasy"])

    def test_route_offline(self):
        clips = [clip("1", "Strategi investasi saham untuk pemula"), clip("2", "Rahasia Zelda yang jarang diketahui"),
                 clip("3", "Cara memasak nasi goreng enak")]
        r = tr.route_offline(clips, PROFILES)
        self.assertEqual(r["1"]["account_id"], "A")
        self.assertEqual(r["2"]["account_id"], "B")
        self.assertIsNone(r["3"]["account_id"])
        self.assertTrue(r["3"]["ambiguous"])
        self.assertFalse(r["1"]["ambiguous"])

    def test_tie_is_balanced_and_flagged(self):
        both = [clip(str(i), "uang dan game bersamaan") for i in range(4)]
        r = tr.route_offline(both, PROFILES)
        got = sorted(v["account_id"] for v in r.values())
        self.assertEqual(got, ["A", "A", "B", "B"])
        self.assertTrue(all(v["ambiguous"] for v in r.values()))

    def test_profiles_only_for_filled_topics(self):
        accs = [{"id": "A", "label": "A"}, {"id": "B", "label": "B"}]
        p = tr.build_profiles(accs, {"A": {"topics": "uang, saham"}, "B": {"topics": " "}})
        self.assertEqual([x.id for x in p], ["A"])

    def test_suggest_keywords(self):
        titles = ["Investasi saham pemula", "Strategi saham jangka panjang", "Investasi aman untuk pemula"]
        s = tr.suggest_keywords(titles)
        self.assertIn("saham", s)
        self.assertIn("investasi", s)
        self.assertNotIn("untuk", s)


class LlmTests(unittest.TestCase):
    def test_parse_answer(self):
        self.assertEqual(tr.parse_llm_answer('{"channel": "b", "alasan": "x"}', 2), "B")
        self.assertEqual(tr.parse_llm_answer('Jawaban: {"channel":"none"}', 2), tr.NONE)
        self.assertIsNone(tr.parse_llm_answer('{"channel":"Z"}', 2))
        self.assertIsNone(tr.parse_llm_answer("bukan json", 2))

    def test_refine_only_asks_ambiguous_and_caches(self):
        clips = [clip("1", "Strategi investasi saham"), clip("2", "Review konsol terbaru tanpa kata kunci")]
        routes = tr.route_offline(clips, PROFILES)
        calls = []

        def ask(msgs):
            calls.append(msgs)
            return '{"channel": "B"}'
        cache = {}
        tr.refine_with_llm(clips, routes, PROFILES, ask, cache, "m")
        self.assertEqual(len(calls), 1, "hanya klip yang tak cocok yang ditanyakan")
        self.assertEqual(routes["2"]["account_id"], "B")
        self.assertEqual(routes["2"]["method"], "AI")
        self.assertEqual(routes["1"]["account_id"], "A")
        routes2 = tr.route_offline(clips, PROFILES)
        tr.refine_with_llm(clips, routes2, PROFILES, ask, cache, "m")
        self.assertEqual(len(calls), 1, "jawaban dipakai dari cache")
        self.assertEqual(routes2["2"]["account_id"], "B")

    def test_llm_failure_keeps_keyword_result(self):
        clips = [clip(str(i), "judul tanpa kata kunci") for i in range(6)]
        routes = tr.route_offline(clips, PROFILES)
        n = []

        def boom(msgs):
            n.append(1)
            raise RuntimeError("Ollama mati")
        tr.refine_with_llm(clips, routes, PROFILES, boom, {}, "m")
        self.assertLessEqual(len(n), 3, "berhenti cepat bila LLM jelas tidak tersedia")
        self.assertTrue(all(v["account_id"] is None for v in routes.values()))

    def test_real_chat_path_against_fake_openai_server(self):
        """MetadataGenerator._chat (jalur yang dipakai Ollama lewat /v1) memakai server tiruan."""
        seen = {}

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen["path"], seen["model"] = self.path, body["model"]
                out = json.dumps({"choices": [{"message": {"content": '{"channel": "A", "alasan": "tes"}'}, "finish_reason": "stop"}]})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(out.encode())

            def log_message(self, *a):
                pass
        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            settings = {"llm_base_url": f"http://127.0.0.1:{srv.server_port}/v1", "llm_model": "qwen2.5:3b", "llm_api_key": ""}
            clips = [clip("1", "tanpa kata kunci sama sekali")]
            routes = tr.route_offline(clips, PROFILES)
            ask = lambda m: MetadataGenerator._chat(settings, m, max_tokens=120, timeout=10, temperature=0.1)
            tr.refine_with_llm(clips, routes, PROFILES, ask, {}, "qwen2.5:3b")
        finally:
            srv.shutdown()
        self.assertEqual(seen["path"], "/v1/chat/completions")
        self.assertEqual(routes["1"]["account_id"], "A")


class ExistingJobsTests(unittest.TestCase):
    def test_report_flags_wrong_channel_and_views(self):
        jobs = [{"id": 1, "title": "Strategi investasi saham", "account_id": "A", "views": 300},
                {"id": 2, "title": "Rahasia Zelda terbaru", "account_id": "A", "views": 1500},   # game di channel keuangan
                {"id": 3, "title": "Review Final Fantasy", "account_id": "B", "views": 40},
                {"id": 4, "title": "Resep nasi goreng", "account_id": "B", "views": None}]
        routes = tr.classify_jobs(jobs, PROFILES)
        self.assertEqual(routes["2"]["account_id"], "B")
        rep = tr.topic_report(jobs, routes, {"A": "Inspiranesia", "B": "Kertas Tiket"})
        self.assertEqual(rep["total"], 4)
        self.assertEqual(rep["unmatched"], 1)
        self.assertEqual(len(rep["mismatched"]), 1)
        self.assertEqual(rep["mismatched"][0]["better"], "Kertas Tiket")
        by = {t["label"]: t for t in rep["topics"]}
        self.assertEqual(by["Kertas Tiket"]["views"], 1540)
        text = tr.format_report(rep)
        self.assertIn("lebih cocok di Kertas Tiket", text)
        self.assertIn("tidak bisa dipindah", text)


class CreateJobsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="topic_test_"))
        self._db = connection.DB_PATH
        connection.DB_PATH = self.tmp / "t.db"
        connection.init_db()

    def tearDown(self):
        connection.DB_PATH = self._db
        shutil.rmtree(self.tmp, ignore_errors=True)

    def mk(self, n, prefix="c"):
        out = []
        for i in range(n):
            p = self.tmp / f"{prefix}{i}.mp4"
            p.write_bytes(b"x")
            out.append({"path": str(p), "title": f"T{i}", "description": "", "tags": []})
        return out

    def test_assignments_classic_and_smart(self):
        accs = [{"id": "A", "label": "A"}, {"id": "B", "label": "B"}]
        clips = self.mk(4)
        assign = {clips[0]["path"]: "A", clips[1]["path"]: "B", clips[2]["path"]: "A"}   # klip 3 tidak diarahkan
        res = publish_queue.create_jobs(clips, accs, "private", datetime(2026, 11, 24, 10, 0), 24.0, 0.0, assignments=assign)
        self.assertEqual(res["created"], 3)
        jobs = {j["file_path"]: j["account_id"] for j in PublishRepository.list_jobs()}
        self.assertEqual(jobs[clips[0]["path"]], "A")
        self.assertEqual(jobs[clips[1]["path"]], "B")
        self.assertNotIn(clips[3]["path"], jobs)

        clips2 = self.mk(2, "d")
        a2 = {clips2[0]["path"]: "B", clips2[1]["path"]: "B"}
        opts = {"max_per_day": 1, "slots": ["12:00", "20:00"], "distribute": True}
        r2 = publish_queue.create_jobs(clips2, accs, "private", datetime(2026, 11, 30, 0, 0), smart=opts, assignments=a2)
        self.assertEqual(r2["created"], 2)
        days = sorted(j["scheduled_at"][:10] for j in PublishRepository.list_jobs() if j["file_path"] in a2)
        self.assertEqual(days, ["2026-11-30", "2026-12-01"], "maks 1/hari untuk channel B")

    def test_topic_column_persists(self):
        jid = PublishRepository.add_job(str(self.tmp / "z.mp4"), "T", "", [], account_id="A")
        PublishRepository.update_job(jid, topic="Inspiranesia")
        self.assertEqual(PublishRepository.get_job(jid)["topic"], "Inspiranesia")


if __name__ == "__main__":
    unittest.main()
