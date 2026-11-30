"""Uji penghapusan film hasil unduhan setelah render (v1.13.0). python -m unittest tests.test_review_cleanup -v"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.review.film_analyzer import analysis_cache_path
from app.core.review.review_engine import cleanup_downloaded_source, is_in_downloads


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="cleanup_"))
        self.dl = self.root / "downloads"
        self.dl.mkdir()
        self.mine = self.root / "film_saya"
        self.mine.mkdir()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _film(self, folder: Path) -> Path:
        f = folder / "Film_abc123XYZ_1.mp4"
        f.write_bytes(b"x" * 5000)
        cache = analysis_cache_path(str(f))
        cache.parent.mkdir(exist_ok=True)
        cache.write_text("{}", encoding="utf-8")
        tr = f.parent / "transcripts" / (f.stem + "_transcript.json")
        tr.write_text("{}", encoding="utf-8")
        return f

    def test_deletes_download_and_cache_but_keeps_transcript(self):
        f = self._film(self.dl)
        res = cleanup_downloaded_source(str(f), self.dl)
        self.assertTrue(res["deleted"], res)
        self.assertGreaterEqual(res["freed_bytes"], 5000)
        self.assertFalse(f.exists())
        self.assertFalse(analysis_cache_path(str(f)).exists())
        self.assertTrue((self.dl / "transcripts" / (f.stem + "_transcript.json")).exists())

    def test_never_deletes_users_own_file(self):
        f = self._film(self.mine)
        res = cleanup_downloaded_source(str(f), self.dl)
        self.assertFalse(res["deleted"])
        self.assertTrue(f.exists())
        self.assertTrue(analysis_cache_path(str(f)).exists())

    def test_path_traversal_is_not_treated_as_download(self):
        f = self._film(self.mine)
        sneaky = self.dl / ".." / "film_saya" / f.name
        self.assertFalse(is_in_downloads(str(sneaky), self.dl))
        self.assertFalse(cleanup_downloaded_source(str(sneaky), self.dl)["deleted"])
        self.assertTrue(f.exists())

    def test_missing_file_is_not_an_error(self):
        res = cleanup_downloaded_source(str(self.dl / "sudah_hilang.mp4"), self.dl)
        self.assertEqual(res["error"], "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
