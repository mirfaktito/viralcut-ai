import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

import numpy as np

from app.core import whisper_info as wi

try:                                    # lingkungan tanpa PySide6 (CI/sandbox): tiruan minimal agar worker bisa diuji
    import PySide6.QtCore  # noqa: F401
except ImportError:
    class _Sig:
        def __init__(self):
            self.cbs = []
        def connect(self, f):
            self.cbs.append(f)
        def emit(self, *a):
            for f in list(self.cbs):
                f(*a)

    class _SigDesc:
        def __set_name__(self, owner, name):
            self.name = "_sig_" + name
        def __get__(self, obj, owner=None):
            if obj is None:
                return self
            if self.name not in obj.__dict__:
                obj.__dict__[self.name] = _Sig()
            return obj.__dict__[self.name]

    class _QThread:
        def __init__(self, *a, **k):
            pass
    qtcore = types.ModuleType("PySide6.QtCore")
    qtcore.QThread = _QThread
    qtcore.Signal = lambda *a, **k: _SigDesc()
    pkg = types.ModuleType("PySide6")
    pkg.QtCore = qtcore
    sys.modules.setdefault("PySide6", pkg)
    sys.modules.setdefault("PySide6.QtCore", qtcore)


class PureTests(unittest.TestCase):
    def test_format(self):
        self.assertEqual(wi.format_hms(65), "1:05")
        self.assertEqual(wi.format_hms(3725), "1:02:05")
        self.assertEqual(wi.format_mb(500 * 1024 * 1024), "500 MB")
        self.assertEqual(wi.format_mb(3 * 1024 ** 3), "3.00 GB")

    def test_family_and_estimate(self):
        self.assertEqual(wi.family("large-v3"), "large")
        self.assertEqual(wi.family("small"), "small")
        cpu = wi.estimate_seconds("large", "cpu", 3600, 8)
        gpu = wi.estimate_seconds("large", "cuda", 3600, 8)
        self.assertGreater(cpu, gpu * 10)
        self.assertGreater(wi.estimate_seconds("large", "cpu", 3600, 2), cpu)    # thread sedikit -> lebih lambat

    def test_advice(self):
        self.assertIn("small", wi.advice("large", "cpu", 5400, 8))
        self.assertEqual(wi.advice("large", "cuda", 5400), "")
        self.assertEqual(wi.advice("base", "cpu", 600), "")

    def test_choose_device(self):
        d = wi.choose_device("small", cuda_count=0)
        self.assertEqual(d["device"], "cpu")
        d = wi.choose_device("large", cuda_count=1, supported=["float16", "int8_float16"], gpu={"name": "X", "vram_mb": 4096})
        self.assertEqual((d["device"], d["compute_type"]), ("cuda", "int8_float16"))
        d = wi.choose_device("large", cuda_count=1, supported=["float16"], gpu={"name": "X", "vram_mb": 12000})
        self.assertEqual(d["compute_type"], "float16")
        self.assertEqual(wi.choose_device("large", pref="cpu", cuda_count=1)["device"], "cpu")

    def test_tracker_and_detail(self):
        now = [0.0]
        tr = wi.SpeedTracker(600, clock=lambda: now[0])
        self.assertIsNone(tr.eta())
        now[0] = 60.0
        tr.update(120.0, 40)
        self.assertAlmostEqual(tr.speed, 2.0)
        self.assertAlmostEqual(tr.eta(), 240.0)
        self.assertAlmostEqual(tr.percent, 20.0)
        txt = wi.build_detail(3, 3, "Mentranskripsi audio", "small", "CPU 8 thread (int8)", 600, tr)
        self.assertIn("2.00x real-time", txt)
        self.assertIn("4:00", txt)
        now[0] = 400.0                                  # lama tanpa kalimat baru -> peringatan macet
        self.assertIn("Belum ada kalimat baru", wi.build_detail(3, 3, "x", "m", "d", 600, tr))
        dl = wi.build_detail(1, 3, "Mengunduh", "large", "CPU", download={"got": 1 << 30, "need": 3 << 30, "speed": 2 << 20})
        self.assertIn("33%", dl)

    def test_model_cache_detection(self):
        with tempfile.TemporaryDirectory() as d:
            os.environ["HF_HUB_CACHE"] = d
            try:
                self.assertFalse(wi.is_cached("tiny"))
                snap = wi.model_dir("tiny") / "snapshots" / "abc"
                snap.mkdir(parents=True)
                (snap / "model.bin").write_bytes(b"x" * 100)
                self.assertTrue(wi.is_cached("tiny"))
                self.assertGreaterEqual(wi.dir_bytes(wi.model_dir("tiny")), 100)
            finally:
                os.environ.pop("HF_HUB_CACHE", None)


class FakeSeg:
    def __init__(self, i, s, e):
        self.id, self.start, self.end, self.text = i, s, e, f" kalimat {i} "
        self.words = [types.SimpleNamespace(word="kata", start=s, end=e)]


class FakeModel:
    fail_cuda = False
    calls = []

    def __init__(self, path, device="cpu", compute_type="int8", cpu_threads=0):
        self.device = device
        FakeModel.calls.append((path, device, compute_type, cpu_threads))

    def transcribe(self, audio, **kw):
        FakeModel.kw = kw
        if self.device == "cuda" and FakeModel.fail_cuda:
            raise RuntimeError("Library cublas64_12.dll is not found")
        return iter([FakeSeg(i, i * 5.0, i * 5.0 + 4.0) for i in range(3)]), types.SimpleNamespace(language="id", duration=15.0)


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.environ["HF_HUB_CACHE"] = self.tmp
        fw = types.ModuleType("faster_whisper")
        fw.WhisperModel = FakeModel
        utils = types.ModuleType("faster_whisper.utils")
        utils._MODELS = {}
        self.downloaded = []

        from app.core import model_download as md
        self._md_orig = md.download_repo
        self._local_orig = wi.local_model_dir
        wi.local_model_dir = lambda m: Path(self.tmp) / "local" / m

        def fake_download(repo, dest, progress=None, cancel=None, endpoints=None, **k):
            self.downloaded.append(repo)
            if progress:
                progress({"got": 10, "need": 100, "speed": 5.0, "endpoint": "e", "file": "model.bin", "note": ""})
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "model.bin").write_bytes(b"0")
            return dest
        md.download_repo = fake_download
        self._saved = {k: sys.modules.get(k) for k in ("faster_whisper", "faster_whisper.utils")}
        sys.modules["faster_whisper"], sys.modules["faster_whisper.utils"] = fw, utils
        from app.core import transcription as tr
        self.tr = tr
        self._orig = (tr.decode_audio_ffmpeg, tr.SettingsManager.load_settings, tr.wi.choose_device)
        tr.decode_audio_ffmpeg = lambda p, sr=16000: np.zeros(16000 * 15, dtype=np.float32)
        tr.SettingsManager.load_settings = staticmethod(lambda: {})
        tr.wi.choose_device = lambda model, pref="auto", **k: {"device": "cpu", "compute_type": "int8", "label": "CPU 4 thread (int8)", "threads": 4}
        FakeModel.calls, FakeModel.fail_cuda = [], False

    def tearDown(self):
        tr = self.tr
        tr.decode_audio_ffmpeg, tr.SettingsManager.load_settings, tr.wi.choose_device = self._orig
        for k, v in self._saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        os.environ.pop("HF_HUB_CACHE", None)
        from app.core import model_download as md
        md.download_repo = self._md_orig
        wi.local_model_dir = self._local_orig

    def run_worker(self, model="small", cancel=False):
        out = str(Path(self.tmp) / "t.json")
        w = self.tr.TranscriptionWorkerThread("v.mp4", model, "id", out)
        status, details, done = [], [], []
        w.progress_signal.connect(status.append)
        w.detail_signal.connect(details.append)
        w.finished_signal.connect(lambda ok, msg: done.append((ok, msg)))
        if cancel:
            w.request_cancel()
        w.run()
        return w, status, details, done, out

    def test_downloads_when_not_cached_then_transcribes(self):
        w, status, details, done, out = self.run_worker("tiny")
        self.assertEqual(self.downloaded, ["Systran/faster-whisper-tiny"])
        self.assertTrue(done and done[0][0], done)
        import json
        data = json.loads(Path(out).read_text(encoding="utf-8"))
        self.assertEqual(len(data["segments"]), 3)
        self.assertTrue(any("Mengunduh model" in s for s in status))
        self.assertTrue(any("Mentranskripsi audio..." in s for s in status))
        self.assertFalse(FakeModel.kw["condition_on_previous_text"])      # anti-loop
        self.assertTrue(FakeModel.kw["vad_filter"])
        self.assertEqual(FakeModel.calls[0][3], 4)                         # cpu_threads dipakai

    def test_cached_model_skips_download(self):
        snap = wi.model_dir("small") / "snapshots" / "h"
        snap.mkdir(parents=True)
        (snap / "model.bin").write_bytes(b"0")
        w, status, details, done, out = self.run_worker("small")
        self.assertEqual(self.downloaded, [])
        self.assertTrue(done[0][0])

    def test_local_model_folder_is_used_without_download(self):
        loc = wi.local_model_dir("small")
        loc.mkdir(parents=True)
        (loc / "model.bin").write_bytes(b"0")
        w, status, details, done, out = self.run_worker("small")
        self.assertEqual(self.downloaded, [])
        self.assertEqual(FakeModel.calls[0][0], str(loc))
        self.assertTrue(done[0][0])

    def test_download_failure_message_has_manual_steps(self):
        from app.core import model_download as md

        def boom(*a, **k):
            raise md.DownloadError("Semua alamat gagal: x")
        md.download_repo = boom
        w, status, details, done, out = self.run_worker("small")
        self.assertFalse(done[0][0])
        self.assertIn("Cara manual", done[0][1])
        self.assertIn("faster-whisper-small", done[0][1])

    def test_cancel(self):
        w, status, details, done, out = self.run_worker("tiny", cancel=True)
        self.assertEqual(done, [(False, "Dibatalkan oleh pengguna.")])
        self.assertFalse(Path(out).exists())

    def test_gpu_failure_falls_back_to_cpu(self):
        tr = self.tr
        calls = []

        def pick(model, pref="auto", **k):
            calls.append(pref)
            if pref == "cpu":
                return {"device": "cpu", "compute_type": "int8", "label": "CPU 4 thread (int8)", "threads": 4}
            return {"device": "cuda", "compute_type": "float16", "label": "GPU X (float16)"}
        tr.wi.choose_device = pick
        FakeModel.fail_cuda = True
        snap = wi.model_dir("small") / "snapshots" / "h"
        snap.mkdir(parents=True)
        (snap / "model.bin").write_bytes(b"0")
        w, status, details, done, out = self.run_worker("small")
        self.assertTrue(done[0][0], done)
        self.assertEqual([c[1] for c in FakeModel.calls], ["cuda", "cpu"])
        self.assertTrue(any("beralih ke CPU" in s for s in status))


if __name__ == "__main__":
    unittest.main()
