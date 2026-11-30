import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app.core import model_download as md

FILES = {"config.json": b'{"a":1}', "model.bin": bytes(range(256)) * 4000, "tokenizer.json": b"{}", "vocabulary.txt": b"a\nb\n"}


class H(BaseHTTPRequestHandler):
    stall_once = {"model.bin": True}
    hits = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/api/models/"):
            body = json.dumps([{"type": "file", "path": n, "size": len(b), **({"lfs": {"size": len(b)}} if n == "model.bin" else {})}
                               for n, b in FILES.items()] + [{"type": "file", "path": "README.md", "size": 5}]).encode()
            self.send_response(200); self.end_headers(); self.wfile.write(body); return
        name = self.path.rsplit("/", 1)[-1]
        data = FILES.get(name)
        if data is None:
            self.send_response(404); self.end_headers(); return
        H.hits.append((name, self.headers.get("Range")))
        start = 0
        rng = self.headers.get("Range")
        if rng:
            start = int(rng.split("=")[1].split("-")[0])
        self.send_response(206 if rng else 200)
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        self.send_header("Content-Length", str(len(data) - start))
        self.end_headers()
        if name == "model.bin" and H.stall_once.get(name):          # kirim separuh lalu macet (simulasi unduhan menggantung)
            H.stall_once[name] = False
            half = len(data) // 2
            self.wfile.write(data[start:half]); self.wfile.flush()
            time.sleep(3)
            return
        self.wfile.write(data[start:])


class DownloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.ep = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        H.stall_once = {"model.bin": True}
        H.hits = []
        self.dest = Path(tempfile.mkdtemp()) / "m"

    def test_list_files_filters_readme(self):
        names = [n for n, _ in md.list_files("x/y", self.ep)]
        self.assertIn("model.bin", names)
        self.assertNotIn("README.md", names)
        self.assertEqual(dict(md.list_files("x/y", self.ep))["model.bin"], len(FILES["model.bin"]))

    def test_download_with_stall_resumes_from_last_byte(self):
        seen = []
        out = md.download_repo("x/y", self.dest, seen.append, endpoints=[self.ep], stall_seconds=1.0, retries=3)
        self.assertEqual((out / "model.bin").read_bytes(), FILES["model.bin"])         # isi utuh walau sempat macet
        self.assertFalse(list(out.glob("*.part")))
        ranges = [r for n, r in H.hits if n == "model.bin"]
        self.assertGreaterEqual(len(ranges), 2)
        self.assertTrue(ranges[1] and ranges[1].startswith("bytes=") and not ranges[1].startswith("bytes=0-"))   # dilanjutkan
        self.assertTrue(any("Mencoba lagi" in d["note"] for d in seen))
        self.assertEqual(seen[-1]["got"], sum(len(b) for b in FILES.values()))

    def test_fallback_endpoint_when_first_is_dead(self):
        H.stall_once = {}
        out = md.download_repo("x/y", self.dest, endpoints=["http://127.0.0.1:1", self.ep], stall_seconds=1.0, retries=1)
        self.assertTrue((out / "model.bin").exists())

    def test_all_endpoints_fail(self):
        with self.assertRaises(md.DownloadError) as cm:
            md.download_repo("x/y", self.dest, endpoints=["http://127.0.0.1:1"], stall_seconds=1.0, retries=1)
        self.assertIn("127.0.0.1:1", str(cm.exception))

    def test_cancel(self):
        H.stall_once = {}
        with self.assertRaises(md.Cancelled):
            md.download_repo("x/y", self.dest, endpoints=[self.ep], cancel=lambda: True)


if __name__ == "__main__":
    unittest.main()
