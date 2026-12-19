import unittest
from ownerchef.fullvideo import paint, sample, SW, SH

class FullVideoTests(unittest.TestCase):
    def test_rows_use_only_terminal_backgrounds_and_spaces(self):
        self.assertEqual(paint([b"\x00\xff",b"\xff\x00"]),
            "\x1b[1;1H\x1b[48;5;16m \x1b[48;5;231m \x1b[2;1H\x1b[48;5;231m \x1b[48;5;16m ")

    def test_cover_no_padding_and_fit_pads_if_aspect_differs(self):
        source=bytes([255])*(SW*SH)
        self.assertEqual(sample(source,120,30,False),[bytes([255])*120]*30)
        fitted=sample(source,120,30,True)
        self.assertEqual(fitted[15][0],0)
        self.assertEqual(fitted[15][60],255)
        self.assertEqual(fitted[15][-1],0)
