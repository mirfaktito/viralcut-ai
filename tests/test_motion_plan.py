import unittest
from app.core import motion_plan as mp


def words(n=100):
    out, t = [], 100.0
    for i in range(n):
        raw = "uang" if i % 17 == 5 else ("5000" if i % 23 == 7 else f"kata{i}")
        if i % 12 == 11:
            raw += "."
        out.append({"raw": raw, "start": t, "end": t + 0.3})
        t += 0.3 + (0.55 if i % 12 == 11 else 0.1)
    return out, t


class MotionPlanTests(unittest.TestCase):
    def test_plan_basic_invariants(self):
        w, end = words()
        p = mp.plan(w, 100.0, end, "normal")
        dur = end - 100.0
        self.assertTrue(p["angles"] and p["punches"])
        for s in p["angles"] + p["punches"]:
            self.assertGreaterEqual(s["start"], mp.SAFE_START - 0.01)      # hook tidak diganggu
            self.assertLessEqual(s["end"], dur - mp.SAFE_END + 0.01)       # detik terakhir tenang
        for a, b in zip(p["angles"], p["angles"][1:]):
            self.assertLess(a["end"], b["start"])
        for pu in p["punches"]:                                            # punch tidak menimpa sudut
            for a in p["angles"]:
                self.assertTrue(pu["end"] < a["start"] or pu["start"] > a["end"])

    def test_cuts_land_in_pauses(self):
        w, end = words()
        p = mp.plan(w, 100.0, end, "normal", punch_on=False)
        pauses = mp.pause_points(w, 100.0, end - 100.0)
        for a in p["angles"]:
            for edge in (a["start"], a["end"]):
                if edge < end - 100.0 - mp.SAFE_END - 0.01:
                    self.assertTrue(any(abs(edge - q) < 0.01 for q in pauses))

    def test_short_clip_or_no_words(self):
        w, _ = words()
        self.assertEqual(mp.plan(w, 100.0, 105.0)["angles"], [])
        p = mp.plan([], 0.0, 30.0)
        self.assertEqual(p["punches"], [])
        self.assertEqual(mp.build_filter({"angles": [], "punches": []}), "")

    def test_style_strength_order(self):
        w, end = words()
        n = {s: len(mp.plan(w, 100.0, end, s)["angles"]) for s in ("subtle", "dynamic")}
        self.assertLessEqual(n["subtle"], n["dynamic"])

    def test_filter_shape_and_cap(self):
        w, end = words()
        flt = mp.build_filter(mp.plan(w, 100.0, end, "dynamic"))
        self.assertIn("eval=frame", flt)
        self.assertIn("crop=1080:1920", flt)
        self.assertIn("min(1.380,", flt)
        self.assertEqual(flt.count("'") % 2, 0)

    def test_unknown_style_falls_back(self):
        w, end = words()
        self.assertEqual(mp.plan(w, 100.0, end, "xyz")["style"], "normal")


if __name__ == "__main__":
    unittest.main()
