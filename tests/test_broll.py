import json
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from app.core import broll as b


def make_words(sentences, start=0.0):
    out, t = [], start
    for sent in sentences:
        toks = sent.split()
        for i, tok in enumerate(toks):
            out.append({"raw": tok + ("." if i == len(toks) - 1 else ""), "start": t, "end": t + 0.3})
            t += 0.35
        t += 0.4
    return out, t


SENT = ["Halo semuanya selamat datang di video kita hari ini",
        "Banyak orang kehilangan uang karena salah investasi saham",
        "Padahal caranya sederhana kalau kita mau belajar sedikit saja",
        "Di kota besar harga rumah naik terus setiap tahun sekarang",
        "Itulah kenapa kamu harus mulai dari sekarang juga ya",
        "Jadi pelajari dulu sebelum mengambil keputusan besar nanti",
        "Terima kasih sudah menonton sampai akhir video ini bersama"]


class PlanTests(unittest.TestCase):
    def test_keywords(self):
        self.assertIn("money cash", b.keyword_hits("Banyak uang di sini"))
        self.assertEqual(b.keyword_hits("Kenapa orang malas ya"), [])
        self.assertIn("investing stock market", b.keyword_hits("investasinya menguntungkan"))

    def test_moments_rules(self):
        w, end = make_words(SENT)
        ms = b.plan_moments(w, 0.0, end, 3, 2.4)
        self.assertTrue(ms)
        for m in ms:
            self.assertGreaterEqual(m["start"], b.SAFE_START)
            self.assertLessEqual(m["start"] + m["duration"], end - b.SAFE_END)
            self.assertTrue(m["query"])
        for a, c in zip(ms, ms[1:]):
            self.assertGreaterEqual(c["start"], a["start"] + a["duration"] + b.MIN_GAP - 1e-6)

    def test_short_clip_and_empty(self):
        w, end = make_words(SENT[:2])
        self.assertEqual(b.plan_moments(w, 0.0, end, 3), [])
        self.assertEqual(b.plan_moments([], 0.0, 40.0), [])

    def test_llm_queries(self):
        self.assertEqual(b.parse_llm_queries('x {"1": "Money!!", "2": "", "9": "bad one"} y', 3), {1: "money"})
        ms = [{"text": "a", "query": ""}, {"text": "b", "query": "old"}]
        got = b.refine_queries(ms, lambda m: '{"1": "city traffic"}')
        self.assertEqual([m["query"] for m in got], ["city traffic", "old"])
        got = b.refine_queries(ms, lambda m: (_ for _ in ()).throw(RuntimeError("x")))   # AI gagal -> kueri kamus
        self.assertEqual([m["query"] for m in got], ["old"])

    def test_pick_file_and_overlap(self):
        v = {"duration": 10, "video_files": [{"width": 360, "height": 640, "link": "a", "file_type": "video/mp4"},
                                             {"width": 1080, "height": 1920, "link": "b", "file_type": "video/mp4"},
                                             {"width": 2160, "height": 3840, "link": "c", "file_type": "video/mp4"}]}
        self.assertEqual(b.pick_file(v, 2.4)["link"], "b")
        self.assertIsNone(b.pick_file(dict(v, duration=2.0), 2.4))
        segs = [{"start": 5, "end": 8}, {"start": 20, "end": 24}]
        self.assertEqual(b.drop_overlapping(segs, [(6, 8.4)]), [{"start": 20, "end": 24}])

    def test_graph(self):
        g, extra, label = b.build_graph("crop=1:1", [{"path": "/x/a.mp4", "start": 5.0, "duration": 2.4}], "ass=subs.ass")
        self.assertIn("overlay=enable='between(t,5.000,7.400)'", g)
        self.assertTrue(g.endswith("[v1]ass=subs.ass[vout]"))
        self.assertEqual(label, "[vout]")
        self.assertEqual(extra[:2], ["-t", "2.400"])


class FakePexels(BaseHTTPRequestHandler):
    video_file = None
    wide_file = None
    key_ok = "goodkey"

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/v1/videos/search"):
            if self.headers.get("Authorization") != self.key_ok:
                self.send_response(401); self.end_headers(); return
            host = f"http://127.0.0.1:{self.server.server_port}"
            body = {"videos": [{"id": 7, "duration": 6, "url": "https://pexels.test/v/7", "user": {"name": "Tester"},
                                "video_files": [{"width": 720, "height": 1280, "link": host + "/file.mp4", "file_type": "video/mp4"}]}]}
            data = json.dumps(body).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(data)
        elif self.path.startswith("/api/videos/"):
            if "key=goodkey" not in self.path:
                self.send_response(400); self.end_headers(); return
            host = f"http://127.0.0.1:{self.server.server_port}"
            body = {"hits": [{"id": 11, "duration": 8, "pageURL": "https://pixabay.test/v/11", "user": "PixUser",
                              "videos": {"large": {"url": "", "width": 0, "height": 0, "size": 0},
                                         "small": {"url": host + "/wide.mp4", "width": 1280, "height": 720, "size": 1}}}]}
            data = json.dumps(body).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(data)
        elif self.path.startswith("/wide.mp4"):
            data = FakePexels.wide_file.read_bytes()
            self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
        elif self.path == "/file.mp4":
            data = FakePexels.video_file.read_bytes()
            self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
        else:
            self.send_response(404); self.end_headers()


class PexelsFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        FakePexels.video_file = cls.tmp / "red.mp4"
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                        "color=c=red:s=720x1280:r=30:d=6", str(FakePexels.video_file)], check=True)
        FakePexels.wide_file = cls.tmp / "wide.mp4"
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                        "color=c=green:s=1280x720:r=30:d=8", str(FakePexels.wide_file)], check=True)
        cls.srv = HTTPServer(("127.0.0.1", 0), FakePexels)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.api = f"http://127.0.0.1:{cls.srv.server_port}/v1/videos/search"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def test_key_check(self):
        self.assertIn("valid", b.test_key("goodkey", self.api))
        self.assertIn("ditolak", b.test_key("bad", self.api))
        self.assertIn("❌", b.test_key("x", "http://127.0.0.1:1/none"))

    def test_prepare_downloads_caches_and_never_raises(self):
        w, end = make_words(SENT)
        s = {"pexels_api_key": "goodkey", "pexels_api_url": self.api, "broll_max": 3}
        msgs = []
        items = b.prepare(w, 0.0, end, s, progress=msgs.append, cache_dir=self.tmp / "cache")
        self.assertTrue(items)
        self.assertTrue(Path(items[0]["path"]).exists())
        self.assertEqual(items[0]["author"], "Tester")
        self.assertEqual(len({i["id"] for i in items}), len(items))          # tidak memakai video yang sama dua kali di satu klip
        bad = b.prepare(w, 0.0, end, dict(s, pexels_api_key="bad"), progress=msgs.append, cache_dir=self.tmp / "c2")
        self.assertEqual(bad, [])
        self.assertTrue(any("ditolak" in m for m in msgs))
        self.assertEqual(b.prepare(w, 0.0, end, {"pexels_api_key": ""}), [])

    def test_pixabay_flow_and_landscape_render(self):
        papi = f"http://127.0.0.1:{self.srv.server_port}/api/videos/"
        self.assertIn("valid", b.test_key("goodkey", papi, "pixabay"))
        self.assertIn("ditolak", b.test_key("bad", papi, "pixabay"))
        w, end = make_words(SENT)
        s = {"broll_provider": "pixabay", "pixabay_api_key": "goodkey", "pixabay_api_url": papi}
        items = b.prepare(w, 0.0, end, s, cache_dir=self.tmp / "pc")
        self.assertTrue(items)
        self.assertTrue(items[0]["landscape"])
        self.assertEqual(items[0]["author"], "PixUser")
        from app.core.ffmpeg_engine import FFmpegEngine
        src = self.tmp / "src2.mp4"
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=blue:s=1080x1920:r=30:d=12",
                        "-f", "lavfi", "-i", "sine=d=12", "-shortest", str(src)], check=True)
        out = self.tmp / "o3.mp4"
        FFmpegEngine.cut_video(str(src), str(out), 0.0, 10.0, vertical_crop=False, burn_subtitle=False,
                               crop_filter="crop=1080:1920:0:0", encoder_mode="cpu",
                               broll=[{"path": items[0]["path"], "start": 4.0, "duration": 2.4, "landscape": True}])

        def px(t, y):                                    # warna di tengah layar (video utuh) dan di tepi atas (latar blur)
            raw = self.tmp / "p.raw"
            subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", str(t), "-i", str(out), "-frames:v", "1",
                            "-vf", f"crop=2:2:540:{y}", "-pix_fmt", "rgb24", "-f", "rawvideo", str(raw)], check=True)
            return tuple(raw.read_bytes()[:3])
        r, g, bl = px(5.0, 960)
        self.assertGreater(g, 100)                       # tengah: video hijau
        r, g, bl = px(5.0, 20)
        self.assertGreater(g, 100)                       # latar blur juga hijau (bukan hitam / biru)
        r, g, bl = px(1.0, 960)
        self.assertGreater(bl, 150)                      # di luar jendela: video utama biru

    def test_folder_provider(self):
        folder = self.tmp / "stock"
        (folder / "kota").mkdir(parents=True)
        import shutil
        shutil.copy(FakePexels.wide_file, folder / "money_stack.mp4")
        shutil.copy(FakePexels.wide_file, folder / "kota" / "jalan_raya.mp4")
        self.assertIn("2 video", b.test_key(str(folder), provider="folder"))
        hits = b.search_folder("money cash", str(folder), 2.4)
        self.assertEqual(Path(hits[0]["path"]).name, "money_stack.mp4")
        hits = b.search_folder("city traffic", str(folder), 2.4)          # padanan Indonesia: kota / jalan
        self.assertTrue(hits and "kota" in hits[0]["path"])
        self.assertEqual(b.search_folder("rocket launch", str(folder), 2.4), [])
        w, end = make_words(SENT)
        items = b.prepare(w, 0.0, end, {"broll_provider": "folder", "broll_folder": str(folder)}, cache_dir=self.tmp / "fc")
        self.assertTrue(items)
        self.assertTrue(Path(items[0]["path"]).exists())
        self.assertFalse(b.provider_ready({"broll_provider": "folder", "broll_folder": ""}))
        self.assertFalse(b.provider_ready({"broll_provider": "pixabay", "pexels_api_key": "x"}))

    def test_real_render_overlay(self):
        from app.core.ffmpeg_engine import FFmpegEngine
        src = self.tmp / "src.mp4"
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=blue:s=1080x1920:r=30:d=20",
                        "-f", "lavfi", "-i", "sine=d=20", "-shortest", str(src)], check=True)
        items = [{"path": str(FakePexels.video_file), "start": 5.0, "duration": 2.4}]
        out = self.tmp / "o.mp4"
        FFmpegEngine.cut_video(str(src), str(out), 0.0, 12.0, vertical_crop=False, burn_subtitle=False,
                               crop_filter="crop=1080:1920:0:0", encoder_mode="cpu", broll=items)

        def px(t):
            png = self.tmp / f"f{t}.png"
            subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", str(t), "-i", str(out), "-frames:v", "1",
                            "-vf", "scale=1:1", "-pix_fmt", "rgb24", "-f", "rawvideo", str(png)], check=True)
            return tuple(png.read_bytes()[:3])
        r, g, bl = px(6.0)
        self.assertGreater(r, 150)                       # di dalam jendela B-roll: merah
        r, g, bl = px(2.0)
        self.assertGreater(bl, 150)                      # di luar: biru (video utama)
        r, g, bl = px(9.0)
        self.assertGreater(bl, 150)
        dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)],
                                   capture_output=True, text=True).stdout)
        self.assertAlmostEqual(dur, 12.0, delta=0.3)     # durasi tidak berubah
        # B-roll rusak -> klip tetap jadi tanpa B-roll
        bad = [{"path": str(self.tmp / "corrupt.mp4"), "start": 5.0, "duration": 2.4}]
        (self.tmp / "corrupt.mp4").write_bytes(b"not a video" * 2000)
        out2 = self.tmp / "o2.mp4"
        FFmpegEngine.cut_video(str(src), str(out2), 0.0, 12.0, vertical_crop=False, burn_subtitle=False,
                               crop_filter="crop=1080:1920:0:0", encoder_mode="cpu", broll=bad)
        self.assertTrue(out2.exists())


if __name__ == "__main__":
    unittest.main()
