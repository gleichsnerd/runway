"""Worker interval evidence, not a scheduler or authorization source."""
import unittest


class Pickup(unittest.TestCase):
    def test_only_strictly_overlapping_bound_intervals(self):
        import rc7_overlap
        first = (1, 'a', 'review', 10, 20, 'done')
        second = (2, 'b', 'review', 19, 30, 'done')
        self.assertEqual(rc7_overlap.pairs([second, first]), [(1, 2)])
        for other in ((2, 'b', 'review', 20, 30, 'done'),
                      (2, 'a', 'review', 19, 30, 'done'),
                      (2, 'b', 'dev', 19, 30, 'done'),
                      (2, 'b', 'review', 19, None, 'running'),
                      (2, 'b', 'review', 19, 30, 'blocked')):
            self.assertEqual(rc7_overlap.pairs([first, other]), [])

    def test_zero_duration_inside_another_run_is_not_overlap(self):
        import rc7_overlap
        outer = (1, 'a', 'review', 10, 30, 'done')
        empty = (2, 'b', 'review', 20, 20, 'done')
        self.assertEqual(rc7_overlap.pairs([outer, empty]), [])

    def test_ambiguous_evidence_is_not_a_match(self):
        import rc7_overlap
        first = (1, 'a', 'review', 10, 20, 'done')
        for invalid in ((1, 'b', 'review', 11, 21, 'done'),
                        (2, 'b', 'review', 11, 10, 'done'),
                        (2, 'b', 'review', 11, None, 'done'),
                        (2, 'b', '', 11, 20, 'done')):
            with self.assertRaises(ValueError):
                rc7_overlap.pairs([first, invalid])
