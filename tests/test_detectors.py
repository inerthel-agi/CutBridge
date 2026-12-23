import unittest

from cutbridge import detectors

MOVE = 2.0


def series(length, still=(), value=0.0):
    return [0.0] + [value if index in still else MOVE for index in range(1, length)]


class DetectorTests(unittest.TestCase):
    """The rules on plain numbers; the thresholds come from the labelled files of docs/quality-check.md."""

    def test_a_hold_is_counted_from_the_frame_that_stays(self):
        self.assertEqual(detectors.holds(series(60, range(20, 40)), 30), [(19, 39)])
        self.assertEqual(detectors.holds(series(60, range(20, 33)), 30), [])             # 14 frames: under half a second
        self.assertEqual(detectors.holds(series(60, range(20, 34)), 30), [(19, 33)])     # 15 frames: half a second

    def test_a_keyframe_inside_a_long_hold_does_not_end_it_but_a_real_change_does(self):
        motion = series(120, range(10, 110))
        motion[60] = 0.3
        self.assertEqual(detectors.holds(motion, 30), [(9, 109)])
        motion[60] = 0.8
        self.assertEqual(detectors.holds(motion, 30), [(9, 59), (60, 109)])

    def test_slower_material_is_a_cadence_and_a_lone_repeat_is_not(self):
        for name, kept, pictures in (("30 in 60", {1}, 30), ("24 in 60", {1, 2, 4}, 24)):
            still = [index for index in range(1, 240) if index % (2 if name == "30 in 60" else 5) in kept]
            with self.subTest(name=name):
                spans, single = detectors.repeats(series(240, still), 60, [])
                self.assertEqual(([span[:2] for span in spans], single), ([(0, 4)], []))
                self.assertAlmostEqual(spans[0][2], pictures, delta=1)
        self.assertEqual(detectors.repeats(series(240, {100}), 60, []), ([], [100]))
        self.assertEqual(detectors.repeats(series(62, {60}), 60, [])[0], [])   # two frames of a last second are no cadence
        self.assertEqual(detectors.repeats(series(240, range(100, 160)), 60, [(99, 159)]), ([], []))   # a hold is no stutter

    def test_a_flash_comes_back_and_a_cut_or_a_fade_does_not(self):
        flat = [100.0] * 30
        self.assertEqual(detectors.flashes(flat[:10] + [220.0, 221.0] + flat[:10]), [(10, 11, 120.0)])
        self.assertEqual(detectors.flashes(flat[:10] + [20.0] + flat[:10]), [(10, 10, -80.0)])
        self.assertEqual(detectors.flashes(flat[:10] + [220.0, 221.0, 0.0] + flat[:10]), [(10, 12, 120.0)])   # white, then a black frame, at one cut
        self.assertEqual(detectors.flashes(flat[:10] + [200.0] * 10), [])
        self.assertEqual(detectors.flashes(flat[:10] + [200.0] * 4 + flat[:10]), [])      # four frames: a short shot, not a flash
        self.assertEqual(detectors.flashes([100, 130, 160, 190, 220, 190, 160, 130, 100, 100]), [])
        self.assertEqual(detectors.flashes([None, 100.0, None, 100.0]), [])
        self.assertEqual(detectors.flashes([100.0, 100.0, None, 160.0, 100.0, 100.0]), [])   # a frame that could not be measured

    def test_exposure_needs_a_whole_second(self):
        self.assertEqual(detectors.exposure([0, 0, 0, 100], [30, 30, 200, 200]), [("dark", 0, 1)])
        self.assertEqual(detectors.exposure([220, 0, 220, 230], [250] * 4), [("bright", 2, 3)])
        self.assertEqual(detectors.exposure([None, None], [None, None]), [])

    def test_borders_are_told_by_side(self):
        self.assertEqual(detectors.borders([0, 0, 319, 179], 1920, 1080), {})
        self.assertEqual(detectors.borders([0, 0, 317, 179], 1920, 1080), {})              # two of 320: the edge of a scaled picture
        self.assertEqual(detectors.borders([40, 0, 279, 179], 1920, 1080), {"left": 12.5, "right": 12.5})
        self.assertEqual(detectors.borders([0, 60, 319, 507], 1080, 1920), {"top": 10.6, "bottom": 10.6})
        self.assertEqual((detectors.borders(None, 1920, 1080), detectors.borders([319, 179, 0, 0], 1920, 1080)), ({}, {}))   # all black

    def test_a_click_is_alone_and_an_attack_is_not(self):
        flat = [0.01] * 20
        self.assertEqual(detectors.clicks(flat[:10] + [0.3] + flat[:9]), [10])
        self.assertEqual(detectors.clicks(flat[:10] + [0.3, 0.2, 0.1, 0.05] + flat[:9]), [])
        self.assertEqual(detectors.clicks(flat[:10] + [0.09] + flat[:9]), [])
        self.assertEqual(detectors.clicks([None] * 10 + [0.3] + [None] * 9), [10])

    def test_a_level_jump_is_sudden_and_audible_on_both_sides(self):
        self.assertEqual(detectors.level_jumps([-40.0] * 100 + [-15.0] * 100), [(100, 25.0)])
        self.assertEqual(detectors.level_jumps([-40.0 + k / 8 for k in range(200)]), [])    # a rise of 25 dB in 4 s
        self.assertEqual(detectors.level_jumps([-80.0] * 100 + [-15.0] * 100), [])          # out of silence
        self.assertEqual(detectors.level_jumps([-15.0] * 40), [])

    def test_the_last_window_is_padding(self):
        self.assertEqual(detectors.cut_at_end([-12.0] * 20 + [None]), -12.0)
        self.assertIsNone(detectors.cut_at_end([-12.0] * 20 + [-50.0, -60.0, -70.0, -80.0]))
        self.assertIsNone(detectors.cut_at_end([-12.0] * 5))

    def test_balance_reads_speech_only(self):
        speech, music = [-60.0] * 100 + [-20.0] * 100, [-10.0] * 100 + [-40.0] * 50 + [-22.0] * 50
        # The music comes up at 3 s, halfway through the block from 2.8 s.
        self.assertEqual(detectors.balance(speech, music), {"speech_seconds": 2.0, "median_gap_db": 4.9, "masked": [(2.8, 4.0, 2.0)]})
        self.assertIsNone(detectors.balance([-90.0] * 40, [-20.0] * 40))
        self.assertEqual([round(level, 1) for level in detectors.mix([[-20.0, -20.0], [-20.0]])], [-17.0, -20.0])


if __name__ == "__main__":
    unittest.main()
