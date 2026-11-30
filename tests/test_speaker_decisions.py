"""Uji logika pemilihan pembicara dengan data sintetis (tanpa video, tanpa OpenCV):
python -m unittest tests.test_speaker_decisions -v
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np

from app.core.speaker_tracker import (Series, SpeakerPlan, TrackerParams, av_sync, plan_from_series,
                                      speech_from_voice)

FPS = 8.0
W0, H0 = 1920, 1080
CROP_W = 606


def make_series(n, xs, speech=None, voice=None, shot_of=None, cuts=None, face_w=150.0, face_h=200.0):
    T = len(xs)
    present = np.ones((T, n), dtype=bool)
    cx = np.tile(np.array(xs, dtype=float)[:, None], (1, n))
    return Series(fps=FPS, n=n, present=present, has_act=np.ones((T, n), dtype=bool), cx=cx,
                  fw=np.full((T, n), face_w), fh=np.full((T, n), face_h), act=np.zeros((T, n)),
                  speech=np.ones(n, dtype=bool) if speech is None else speech, gated=True, voice=voice,
                  shot_of=np.zeros(n, dtype=int) if shot_of is None else shot_of, cuts=cuts or [],
                  ids=list(range(1, T + 1)))


def run_plan(series, params=None, dur=None):
    base = SpeakerPlan(mode="center", src_w=W0, src_h=H0, crop_w=CROP_W, crop_h=H0)
    return plan_from_series(base, series, params or TrackerParams(), W0, dur or series.n / FPS, None, True)


def crop_center_at(plan, t):
    return plan.x_at(t) + CROP_W / 2.0


class SpeakerDecisionTests(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(7)

    def test_follows_speaker_between_two_people(self):
        n = 160                                              # 20 detik
        s = make_series(n, [350.0, 1550.0])
        s.act[0, :80] = 2.5 + self.rng.normal(0, 0.1, 80)    # A bicara 0-10 s
        s.act[1, 80:] = 2.5 + self.rng.normal(0, 0.1, 80)    # B bicara 10-20 s
        s.act[0, 80:] = s.act[1, :80] = 0.05
        plan = run_plan(s)
        self.assertLess(abs(crop_center_at(plan, 4.0) - 350.0), 80)
        self.assertLess(abs(crop_center_at(plan, 17.0) - 1550.0), 80)
        self.assertEqual(plan.switches, 1)

    def test_audio_sync_beats_raw_motion_among_three_people(self):
        n = 240                                              # 30 detik, 3 orang
        voice = np.zeros(n)
        for a in range(0, n, 16):                            # kata-kata: energi naik turun
            voice[a:a + 10] = 0.4 + 0.6 * np.abs(np.sin(np.linspace(0, 3 * np.pi, 10)))
        s = make_series(n, [300.0, 960.0, 1620.0], speech=voice > 0.2, voice=voice)
        s.act[1] = 1.7 * voice + self.rng.normal(0, 0.08, n).clip(0)        # B: pembicara asli (mulut ikut suara)
        s.act[2] = 2.4 + self.rng.normal(0, 0.9, n).clip(-2, 2)             # C: gerak besar acak (tertawa/mengangguk)
        s.act[0] = 0.1
        s.act = np.clip(s.act, 0, None)
        sync = av_sync(s.act, s.has_act, voice, FPS)
        self.assertGreater(sync[1, 100], sync[2, 100] + 0.3)
        with_audio = run_plan(s, TrackerParams(use_audio=True, group=False))
        no_audio = run_plan(make_series(n, [300.0, 960.0, 1620.0], speech=voice > 0.2, voice=None) if False else
                            _replace_voice(s, None), TrackerParams(use_audio=False, group=False))
        self.assertLess(abs(crop_center_at(with_audio, 15.0) - 960.0), 90, "dengan sinkron suara harus memilih B")
        self.assertGreater(abs(crop_center_at(no_audio, 15.0) - 960.0), 300, "tanpa audio C yang gerak-nya besar menang")

    def test_sporadic_candidate_does_not_force_switch(self):
        n = 200
        s = make_series(n, [400.0, 1500.0])
        s.act[0] = 2.5
        s.act[1] = 0.05
        for i in range(20, n, 25):                           # B muncul sendiri-sendiri 1 sampel, tidak berturut-turut
            s.act[1, i] = 8.0
        plan = run_plan(s)
        self.assertEqual(plan.switches, 0)
        self.assertLess(abs(crop_center_at(plan, 12.0) - 400.0), 80)

    def test_silent_shot_uses_prominent_face_not_previous_shot_position(self):
        n = 160
        shot_of = np.zeros(n, dtype=int)
        shot_of[80:] = 1                                     # cut kamera pada detik 10
        speech = np.ones(n, dtype=bool)
        speech[80:] = False                                  # shot ke-2: tidak ada yang bicara
        s = make_series(n, [300.0, 1500.0], speech=speech, shot_of=shot_of, cuts=[10.0])
        s.act[0, :80] = 2.5
        s.act[1, :80] = 0.05
        s.fh[0, 80:] = 120.0                                 # shot 2: A kecil di kiri, B besar (menonjol) di kanan
        s.fh[1, 80:] = 320.0
        plan = run_plan(s)
        self.assertLess(abs(crop_center_at(plan, 5.0) - 300.0), 80)
        self.assertLess(abs(crop_center_at(plan, 14.0) - 1500.0), 90, "shot sunyi harus membingkai wajah menonjol")

    def test_group_framing_for_close_people_in_rapid_exchange(self):
        n = 240
        s = make_series(n, [820.0, 1100.0])                  # berdekatan: muat dalam satu bingkai 9:16
        for i in range(n):
            who = (i // 20) % 2                              # bergantian tiap 2,5 detik
            s.act[who, i] = 2.6
            s.act[1 - who, i] = 0.05
        grouped = run_plan(s, TrackerParams(group=True, hold_s=1.0))
        free = run_plan(s, TrackerParams(group=False, hold_s=1.0))
        ts = np.arange(8.0, 28.0, 0.25)
        spread_g = np.ptp([crop_center_at(grouped, t) for t in ts])
        spread_f = np.ptp([crop_center_at(free, t) for t in ts])
        self.assertLess(spread_g, 120, "dua orang berdekatan: bingkai stabil di tengah keduanya")
        self.assertGreater(spread_f, spread_g + 60)
        self.assertGreater(grouped.grouped_frac, 0.3)

    def test_far_apart_people_still_switch_even_with_group_on(self):
        n = 240
        s = make_series(n, [250.0, 1700.0])
        for i in range(n):
            who = (i // 40) % 2
            s.act[who, i] = 2.6
            s.act[1 - who, i] = 0.05
        plan = run_plan(s, TrackerParams(group=True, hold_s=1.0))
        self.assertLess(abs(crop_center_at(plan, 2.5) - 250.0), 90)
        self.assertLess(abs(crop_center_at(plan, 7.5) - 1700.0), 90)
        self.assertEqual(plan.grouped_frac, 0.0)

    def test_voice_activity_from_envelope(self):
        voice = np.concatenate([np.zeros(16), np.full(16, 0.8), np.zeros(16)])
        vad = speech_from_voice(voice, FPS)
        self.assertTrue(vad[24] and not vad[2] and not vad[46])


def _replace_voice(series, voice):
    from dataclasses import replace
    return replace(series, voice=voice)


if __name__ == "__main__":
    unittest.main(verbosity=2)
