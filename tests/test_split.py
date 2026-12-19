import unittest
from ownerchef.split import layout, frame_rows

class SplitTests(unittest.TestCase):
    def test_narrow_fallback_and_right_pane_width(self):
        self.assertEqual(layout(65,24),0)
        self.assertEqual(layout(120,12),0)
        split=layout(120,30)
        self.assertGreaterEqual(split,28)
        self.assertGreaterEqual(120-split,45)

    def test_half_blocks_preserve_both_pixel_rows(self):
        self.assertEqual(frame_rows(bytes([255,0,255,0, 0,255,255,0]),4,2),
                         ["▀▄█ "])
        with self.assertRaises(ValueError):
            frame_rows(b"\x00",4,2)
