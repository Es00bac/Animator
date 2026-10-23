"""Chroma keying of generated cut-outs (imaging.key_out): the key goes, the ink's antialiased edge on it becomes ink at the
coverage it had (not a dark green line round every outline), and colours inside the figure are left alone."""
import unittest

import numpy as np
from PIL import Image, ImageDraw

from animator import imaging


def figure(key=(0, 255, 0), size=(240, 240)):
    """A disc of skin with a thick black outline, drawn supersampled and reduced so the outline's edge is antialiased into
    the key; inside it a leaf-green patch and a gold patch."""
    big = Image.new("RGB", (size[0] * 4, size[1] * 4), key)
    d = ImageDraw.Draw(big)
    d.ellipse([80, 80, 880, 880], fill=(20, 20, 24))                    # the ink outline
    d.ellipse([104, 104, 856, 856], fill=(150, 120, 100))               # skin
    d.rectangle([360, 300, 520, 460], fill=(111, 191, 74))              # leaf green, inside
    d.rectangle([360, 520, 520, 680], fill=(232, 194, 90))              # gold, inside
    return big.reduce(4)


class KeyOutTest(unittest.TestCase):
    def check(self, key):
        img = figure(key)
        out = np.asarray(imaging.key_out(img, "#%02x%02x%02x" % key)).astype(int)
        a, rgb = out[..., 3], out[..., :3]
        self.assertEqual(int(a[5, 5]), 0)                                # the key is gone
        self.assertEqual(int(a[120, 120]), 255)                          # the middle stays
        high = [c for c in range(3) if key[c] > 127]
        low = [c for c in range(3) if key[c] <= 127]
        # the ring of pixels just outside the ink: where ink and key were mixed
        yy, xx = np.mgrid[0:240, 0:240]
        r = np.hypot(yy - 120 + 0.5, xx - 120 + 0.5)
        ring = (r > 98.5) & (r < 100.5) & (a > 0)
        self.assertGreater(int(ring.sum()), 100)
        tint = rgb[..., high].min(axis=2) - rgb[..., low].max(axis=2)
        self.assertLess(int(np.percentile(tint[ring], 95)), 20, "the outline's edge is ink, not a key-coloured line")
        self.assertLess(float(a[ring].mean()), 250.0, "the outline's edge keeps its antialiasing as coverage")
        # inside the figure nothing changes: a green leaf and a gold patch keep their colour and stay opaque
        for (y, x), colour in (((95, 110), (111, 191, 74)), ((150, 110), (232, 194, 90))):
            self.assertEqual(int(a[y, x]), 255)
            self.assertLessEqual(max(abs(int(rgb[y, x, c]) - colour[c]) for c in range(3)), 2)

    def test_green_key(self):
        self.check((0, 255, 0))

    def test_magenta_key(self):
        self.check((255, 0, 255))

    def test_no_edge_unmixing_keeps_the_old_behaviour(self):
        img = figure()
        old = np.asarray(imaging.key_out(img, "#00ff00", band=0)).astype(int)
        self.assertEqual(int(old[5, 5, 3]), 0)
        yy, xx = np.mgrid[0:240, 0:240]
        r = np.hypot(yy - 120 + 0.5, xx - 120 + 0.5)
        ring = (r > 98.5) & (r < 100.5) & (old[..., 3] > 0)
        tint = old[..., 1] - old[..., [0, 2]].max(axis=2)
        self.assertGreater(int(np.percentile(tint[ring], 95)), 20)   # the fringe the band removes


if __name__ == "__main__":
    unittest.main()
