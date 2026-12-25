import unittest

from floor_shader import sprite
from test_floor_view import STYLES


def glyphs(frame):
    return tuple(''.join(glyph for glyph, _ in row) for row in frame)


class FloorShaderTest(unittest.TestCase):
    def test_exact_printable_bounds_and_distinct_hats(self):
        for compact, width, height in ((False, 7, 5), (True, 5, 3)):
            hats = set()
            for index in range(6):
                for state in ('working', 'waiting', 'idle', 'offline', 'unknown'):
                    for facing in (-1, 1):
                        frame = sprite(index, state, 3, walking=True, facing=facing, compact=compact)
                        self.assertIsInstance(frame, tuple)
                        self.assertEqual(len(frame), height)
                        for row in frame:
                            self.assertIsInstance(row, tuple)
                            self.assertEqual(len(row), width)
                            self.assertTrue(all(len(g) == 1 and ' ' <= g <= '~' and s in STYLES for g, s in row))
                hats.add(glyphs(sprite(index, 'idle', 0, walking=False, facing=1, compact=compact))[0])
            self.assertEqual(len(hats), 6)

    def test_walk_moves_feet_turns_and_changes_surface_lighting(self):
        for compact in (False, True):
            def at(tick, facing=1):
                return sprite(0, 'working', tick, walking=True, facing=facing, compact=compact)

            leg = -1 if compact else -2
            self.assertEqual(len({glyphs(at(tick))[leg] for tick in range(4)}), 4)
            self.assertNotEqual(glyphs(at(0)), glyphs(at(0, -1)))
            self.assertEqual(glyphs(at(0))[0], glyphs(at(2))[0])
            self.assertNotEqual(at(0)[0], at(2)[0])

    def test_idle_blinks_and_offline_stays_still(self):
        def at(state, tick, walking=False):
            return sprite(0, state, tick, walking=walking, facing=1, compact=False)

        self.assertIn('o.o', glyphs(at('idle', 0))[1])
        self.assertIn('-.-', glyphs(at('idle', 18))[1])
        self.assertEqual(at('offline', 0), at('offline', 9, walking=True))
        self.assertIn('x.x', glyphs(at('offline', 0))[1])
        self.assertIn('?.?', glyphs(at('unknown', 0))[1])
