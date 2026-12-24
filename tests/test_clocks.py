"""Exact time: rates, frame snapping, placement of a source moment, spans. Pure arithmetic."""

from fractions import Fraction
import random
import unittest

from cutbridge import clocks

RATES = ("24000/1001", "24", "25", "30000/1001", "30", "50", "60000/1001", "60")


class ClockTests(unittest.TestCase):
    def test_rates_are_read_from_every_form_tools_report(self):
        for value, expected in ((29.97, Fraction(30000, 1001)), (29.97002997002997, Fraction(30000, 1001)), ("30000/1001", Fraction(30000, 1001)),
                                (23.976, Fraction(24000, 1001)), (59.94, Fraction(60000, 1001)), (30, 30), (25.0, 25), ("12.5", Fraction(25, 2)), (24, 24), (60.0, 60)):
            with self.subTest(value=value):
                self.assertEqual(clocks.rate(value), expected)
        for wrong in (0, -1):
            with self.assertRaises(ValueError):
                clocks.rate(wrong)

    def test_decimal_seconds_are_exact(self):
        self.assertEqual(clocks.exact(2.36), Fraction(59, 25))
        self.assertEqual(clocks.text(2.36), "59/25")
        with self.assertRaises(ValueError):
            clocks.exact(True)

    def test_the_reference_placement(self):
        start = clocks.aligned_start(18.50, 2.36)
        self.assertEqual(start, Fraction(1614, 100))
        snap = clocks.snap(start, 30)
        self.assertEqual(snap.frame, 484)
        self.assertEqual(snap.told(30), {"frame": 484, "seconds": 484 / 30, "residual_ms": -6.6667, "residual_frames": -0.2})

    def test_placement_with_an_in_point_and_a_speed(self):
        for source_in, speed in ((0, 1), (0.5, 1), (0, 0.5), (0.5, 2), (1.25, "0.75")):
            with self.subTest(source_in=source_in, speed=speed):
                start = clocks.aligned_start(18.5, 2.36, source_in, speed)
                self.assertEqual(clocks.source_at(18.5, start, source_in, speed), Fraction(59, 25))
        with self.assertRaises(ValueError):
            clocks.aligned_start(1, 1, 0, 0)

    def test_snapping_never_drifts_and_never_misses_by_more_than_half_a_frame(self):
        rng = random.Random(7)
        for fps in RATES:
            rate = clocks.rate(fps)
            for _ in range(300):
                frame = rng.randrange(0, 10_000_000)
                self.assertEqual(clocks.snap(clocks.frame_time(frame, fps), fps), (frame, Fraction(frame) / rate, 0))
                snap = clocks.snap(Fraction(rng.randrange(0, 10**9), 9973), fps)
                self.assertLessEqual(abs(snap.residual), 1 / rate / 2)

    def test_ticks_round_as_vegas_does(self):
        self.assertEqual(clocks.ticks(1), 10_000_000)
        self.assertEqual(clocks.ticks(Fraction(1, 20_000_000)), 1)
        self.assertEqual(clocks.from_ticks(clocks.ticks("16.14")), Fraction(1614, 100))

    def test_spans(self):
        self.assertIsNone(clocks.overlap((0, 1), (1, 2)), "a span that only touches the excluded end is outside")
        self.assertEqual(clocks.merge([(3, 4), (0, 1), (1, 2)]), [(0, 2), (3, 4)])
        self.assertEqual(clocks.merge([(0, 1), (1.4, 2)], gap=0.5), [(0, 2)])
        self.assertEqual(clocks.subtract((0, 10), [(2, 3), (8, 12), (-1, 1)]), [(1, 2), (3, 8)])
        self.assertEqual(clocks.length([(0, 2), (1, 3), (5, 6)]), 4)

    def test_the_curves_are_the_ones_vegas_draws(self):
        # Left edge of a pan from 0 to 1200 px at a quarter, half and three quarters of the way, read from VEGAS snapshots (2026-12-23).
        native = {"linear": (298, 599, 893), "smooth": (185, 599, 1006), "slow": (73, 298, 675), "fast": (524, 893, 1119), "sharp": (524, 599, 675), "hold": (-3, -3, -3)}
        for curve, seen in native.items():
            for t, value in zip((0.25, 0.5, 0.75), seen):
                with self.subTest(curve=curve, t=t):
                    self.assertAlmostEqual(clocks.eased(0, 1200, curve, t), value, delta=8)   # one 8-bit level of the test picture is 7.5 px

    def test_a_ramp_consumes_the_integral_of_its_speed(self):
        for curve in clocks.EASE:
            points = [(0, 1.0, curve), (2, 0.25, curve), (4, 1.0, "linear")]
            for time in (0, 0.5, 1.3, 2, 3.1, 4, 5.5):
                with self.subTest(curve=curve, time=time):
                    steps = 20000
                    width = time / steps

                    def speed(at):
                        if at >= 4:
                            return 1.0
                        first, second, start = (1.0, 0.25, 0) if at < 2 else (0.25, 1.0, 2)
                        return clocks.eased(first, second, curve, (at - start) / 2)
                    summed = sum(speed((index + 0.5) * width) for index in range(steps)) * width
                    self.assertAlmostEqual(clocks.consumed(points, time), summed, delta=2e-3)


if __name__ == "__main__":
    unittest.main()
