import unittest

from cutbridge.ducking import MAX_POINTS, envelope
from cutbridge.schemas import ToolError


def points(speech, **options):
    duck = {"speech": [{"start": start, "end": end} for start, end in speech], **options}
    result, info = envelope(duck)
    return [(point["time"], point["volume_db"]) for point in result], info


class DuckingTests(unittest.TestCase):
    def test_the_reference_passages_give_the_reference_envelope(self):
        result, info = points([(2.0, 3.5), (3.8, 4.0), (10, 12)])
        self.assertEqual(result, [(0, 0), (1.85, 0), (2.0, -12), (4.2, -12), (5.0, 0), (9.85, 0), (10, -12), (12.2, -12), (13.0, 0)])
        self.assertEqual(info, {"intervals": 2, "points": 9})

    def test_passages_closer_than_attack_hold_and_release_stay_ducked_between_them(self):
        # gap 1.0 is under attack + hold + release (1.15): one passage, no release point between them
        result, info = points([(2, 3), (4, 5)])
        self.assertEqual(info["intervals"], 1)
        self.assertEqual(result, [(0, 0), (1.85, 0), (2, -12), (5.2, -12), (6.0, 0)])
        # gap 1.5 is over it: two passages, each with its own release and attack
        result, info = points([(2, 3), (4.5, 5)])
        self.assertEqual(info["intervals"], 2)
        self.assertIn((4.0, 0), result)
        self.assertIn((4.35, 0), result)
        times = [time for time, _ in result]
        self.assertEqual(times, sorted(set(times)))

    def test_a_passage_at_zero_has_no_attack_before_it(self):
        result, _ = points([(0, 1)])
        self.assertEqual(result, [(0, -12), (1.2, -12), (2.0, 0)])

    def test_within_cuts_the_speech_and_the_music_still_comes_back(self):
        result, _ = points([(3, 7)], within={"start": 5, "end": 6.5})   # a clip that starts and ends inside a sentence
        self.assertEqual(result, [(0, 0), (4.85, 0), (5, -12), (6.7, -12), (7.5, 0)])
        for speech in ([(3, 7)], [(2, 3)], [(0, 100)]):
            result, _ = points(speech, within={"start": 0, "end": 3.5})
            self.assertEqual(result[-1][1], 0)   # VEGAS holds the last point: it must never be the ducked level

    def test_a_passage_right_after_zero_has_a_shorter_attack(self):
        result, _ = points([(0.05, 1)])
        self.assertEqual(result, [(0, 0), (0.05, -12), (1.2, -12), (2.0, 0)])

    def test_shift_maps_file_seconds_to_the_timeline(self):
        shifted, _ = points([(1, 2)], shift=10)
        plain, _ = points([(11, 12)])
        self.assertEqual(shifted, plain)

    def test_speech_outside_the_span_is_refused(self):
        with self.assertRaisesRegex(ToolError, "No speech falls inside"):
            points([(1, 2)], shift=-100)

    def test_more_than_the_envelope_limit_is_refused(self):
        speech = [(index * 2.0, index * 2.0 + 0.5) for index in range(200)]
        with self.assertRaisesRegex(ToolError, f"max {MAX_POINTS}"):
            points(speech)


if __name__ == "__main__":
    unittest.main()
