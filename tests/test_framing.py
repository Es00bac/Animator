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


class ActionRigTest(unittest.TestCase):
    def test_flip_accumulates_and_later_keys_follow(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(tmp, start_engine=False)
            shot = s.create_shot(s.create_project("P")["id"], "Flip", duration=72)
            cast = s.add_cast(shot["id"], s.create_asset("character", "Rin")["id"], pos=[0, 0, 4])
            s.walk(shot["id"], cast["id"], 0, 20, [0, 1.5], run=True)
            s.set_pose_key(shot["id"], cast["id"], 60, root={"pos": [0, 0, -4]})
            s.jump(shot["id"], cast["id"], 20, 44, [0, -2.5], height=1.4, flips=1)
            keys = s.shot(shot["id"])["cast"][0]["keys"]
            mid = rig.evaluate(keys, 32)["root"]
            self.assertGreater(mid["pos"][1], 1.0)                         # airborne
            self.assertTrue(90 < mid["pitch"] < 270)                       # upside down mid-flip
            self.assertAlmostEqual(rig.evaluate(keys, 44)["root"]["pitch"], 360)
            self.assertAlmostEqual(rig.evaluate(keys, 60)["root"]["pitch"], 360)  # the later key turned with it
            w = rig.solve(rig.evaluate(keys, 32), s.shot(shot["id"])["cast"][0]["body"])
            self.assertLess(w["head"]["pos"][1], w["pelvis"]["pos"][1])   # head below pelvis at the top of the flip
            s.engine.stop()

    def test_labeled_guide_survives_a_neighbour_behind_the_camera(self):
        """A neighbouring drawing's pose can sit behind the camera of the frame being drawn (a chasing camera that has
        passed it): its motion arrows are left out instead of failing the drawing's preparation."""
        member = {"id": "c", "body": {}, "keys": [{"f": 0, "root": {"pos": [0, 0, 12]}, "joints": {}},
                                                  {"f": 10, "root": {"pos": [0, 0, 0]}, "joints": {}}]}
        shot = {"width": 320, "height": 180, "fps": 24, "duration": 12, "cast": [member], "objects": [],
                "camera3d": {"keys": [{"f": 0, "pos": [0, 1.5, 6], "target": [0, 1, 0], "fov": 40}]}}
        img = guide.render_pose_labeled(shot, 10, member, (320, 180), motion_from=[0])
        self.assertEqual(img.size, (320, 180))

    def test_camera_tracks_and_rolls(self):
        shot = {"cast": [{"id": "c", "body": {}, "keys": [{"f": 0, "root": {"pos": [0, 0, 0]}, "joints": {}},
                                                          {"f": 10, "root": {"pos": [3, 0, 0]}, "joints": {}}]}],
                "camera3d": {"keys": [{"f": 0, "pos": [0, 1.5, 6], "look_at": {"cast_id": "c", "joint": "chest"},
                                       "roll": 20, "fov": 40}]},
                "width": 1920, "height": 1080}
        for f in (0, 5, 10):
            cam = rig.camera_at(shot, f)
            chest = rig.solve(rig.evaluate(shot["cast"][0]["keys"], f), {})["chest"]["pos"]
            x, y, _ = rig.project(cam, chest, 1920, 1080)
            self.assertAlmostEqual(x, 960, delta=1)  # the subject stays centered while it moves
            self.assertAlmostEqual(y, 540, delta=1)
        cam = rig.camera_at(shot, 0)
        left, right = rig.project(cam, [-1, 1.3, 0], 1920, 1080), rig.project(cam, [1, 1.3, 0], 1920, 1080)
        self.assertGreater(right[1], left[1])  # positive roll tilts the picture clockwise
