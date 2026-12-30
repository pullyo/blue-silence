import re
import unittest
from ownerchef.visual import mascot

class MascotPreviewTest(unittest.TestCase):
    def test_fixed_pixels(self):
        for state in mascot.STATES:
            for phase in (0, 1):
                r=mascot.pixels(state,phase)
                self.assertEqual(len(r),mascot.HEIGHT)
                self.assertTrue(all(len(row)==mascot.WIDTH for row in r))
                self.assertTrue(set("".join(r))<=set(mascot.PALETTE))
    def test_actual_ansi_cell_size(self):
        for state in mascot.STATES:
            for compact, tiny, width, height in ((True, True, 8, 6), (True, False, 12, 10), (False, False, 22, 18)):
                r=mascot.terminal_rows(state, compact=compact, tiny=tiny)
                self.assertEqual(len(r),height//2)
                for row in r:
                    self.assertTrue(row.endswith("\x1b[0m"))
                    self.assertEqual(len(re.sub(r"\x1b\[[0-9;]+m","",row)),width)
    def test_default_is_original_size(self):
        self.assertEqual(mascot.terminal_rows(), mascot.terminal_rows(compact=False, tiny=False))
        self.assertEqual(len(mascot.terminal_rows()), mascot.HEIGHT // 2)
    def test_compact_pixels(self):
        for state in mascot.STATES:
            r=mascot.compact_pixels(state)
            self.assertEqual(len(r),10)
            self.assertTrue(all(len(row)==12 for row in r))
            self.assertTrue(set("".join(r))<=set(mascot.PALETTE))
        self.assertNotEqual(mascot.compact_pixels("working",0),mascot.compact_pixels("working",1))
    def test_tiny(self):
        for state in mascot.STATES:
            r=mascot.tiny_pixels(state)
            self.assertEqual(len(r),6)
            self.assertTrue(all(len(row)==8 for row in r))
            self.assertTrue(set("".join(r))<=set(mascot.PALETTE))
        self.assertNotEqual(mascot.tiny_pixels("working",0),mascot.tiny_pixels("working",1))
    def test_no_color(self):
        for state in mascot.STATES:
            self.assertNotIn("\x1b","".join(mascot.terminal_rows(state,color=False)))
        self.assertNotEqual(mascot.pixels("working",0),mascot.pixels("working",1))
