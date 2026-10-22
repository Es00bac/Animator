"""Windows: character cut-outs drawn on their own canvas and placed back into the shot frame."""

import tempfile
import unittest

import numpy as np
from PIL import Image

from animator import compose, framing, guide, rig, server
from animator.store import new_id


class FramingTest(unittest.TestCase):
    def test_fit_window_picks_the_canvas_shape(self):
        tall, size = framing.fit_window([100, 50, 200, 450])
        self.assertEqual(size, (1024, 1536))
        self.assertAlmostEqual(tall[2] / tall[3], 1024 / 1536, places=3)
        self.assertLessEqual(tall[0], 100)
        self.assertGreaterEqual(tall[0] + tall[2], 200)  # the box fits inside with its margin
        self.assertEqual(framing.fit_window([0, 0, 400, 380])[1], (1024, 1024))
        self.assertEqual(framing.fit_window([0, 0, 600, 300])[1], (1536, 1024))

    def test_frame_window_covers_the_frame(self):
        x, y, w, h = framing.frame_window(1920, 1080, (1536, 1024))
        self.assertEqual((x, w), (0, 1920))
        self.assertLess(y, 0)
        self.assertAlmostEqual(w / h, 1.5)

    def test_place_into_round_trip(self):
        img = Image.new("RGBA", (100, 200), (255, 0, 0, 255))
        out = framing.place_into(img, [50, 20, 50, 100], [0, 0, 320, 180], (320, 180))
        a = np.asarray(out)
        self.assertEqual(tuple(a[70, 75]), (255, 0, 0, 255))
        self.assertEqual(a[10, 10, 3], 0)


class PlacementTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.studio = server.build(self.tmp.name, start_engine=False)
        s = self.studio
        self.shot_id = s.create_shot(s.create_project("T", width=320, height=180)["id"], "S", duration=4)["id"]
        self.cast = s.add_cast(self.shot_id, s.create_asset("character", "Bob")["id"])

    def tearDown(self):
        self.studio.engine.stop()
        self.tmp.cleanup()

    def test_compositor_places_a_cut_out_at_its_window(self):
        s = self.studio
        blob = s.store.put_blob_image(Image.new("RGBA", (100, 200), (255, 0, 0, 255)))
        s.store.put("drawings", {"id": new_id("drw"), "shot_id": self.shot_id, "layer_id": self.cast["layer_id"],
                                 "frame": 0, "status": "approved", "origin": "key", "level": 0, "blob": blob,
                                 "placement": [50, 20, 50, 100], "job_id": None, "history": []})
        a = np.asarray(compose.render_frame(s.store, s.shot(self.shot_id), 0, mode="final"))
        self.assertGreater(a[70, 75, 0], 240)  # inside the window: the drawing
        self.assertLess(a[10, 10].max(), 5)    # outside: nothing

    def test_window_guide_matches_the_frame_guide(self):
        """A mannequin rendered in a tight window lands where the full-frame render puts it."""
        shot = {**self.studio.shot(self.shot_id), "width": 1920, "height": 1080}
        box = rig.screen_bounds(shot, shot["cast"][0], 0, 1920, 1080)
        window, size = framing.fit_window(box)
        tight = guide.render_mannequins(shot, 0, size, window=window)
        back = framing.place_into(tight, window, [0, 0, 1920, 1080], (1920, 1080))
        full = guide.render_mannequins(shot, 0, (1920, 1080))
        for a, b in zip(back.getbbox(), full.getbbox()):
            self.assertLess(abs(a - b), 1080 * 0.01)
        self.assertTrue(all(box[i] - 4 <= full.getbbox()[i] for i in (0, 1)))  # screen_bounds covers the figure (outline aside)
        self.assertTrue(all(box[i] + 4 >= full.getbbox()[i] for i in (2, 3)))


if __name__ == "__main__":
    unittest.main()
