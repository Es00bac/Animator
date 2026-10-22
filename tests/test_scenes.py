"""Scenes: one action, several cameras, a cut list; linked shots read and write the scene's action."""
import tempfile
import unittest
from pathlib import Path

from animator import rig, scenes, server


class SceneTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = server.build(Path(self.tmp.name) / "data", start_engine=False)
        self.p = self.s.create_project("Film")
        self.shot = self.s.create_shot(self.p["id"], "Chase", duration=48)
        bob = self.s.create_asset("character", "Bob", "runner")
        self.cast = self.s.add_cast(self.shot["id"], bob["id"], pos=[0, 0, 0])
        self.s.walk(self.shot["id"], self.cast["id"], 0, 47, [0, -6])

    def tearDown(self):
        self.s.engine.stop()
        self.tmp.cleanup()

    def test_shot_to_scene_keeps_everything(self):
        before = self.s.shot(self.shot["id"])
        sc = self.s.scene_from_shot(self.shot["id"])
        after = self.s.shot(self.shot["id"])
        self.assertEqual([m["id"] for m in after["cast"]], [m["id"] for m in before["cast"]])
        self.assertEqual(after["cast"][0]["layer_id"], before["cast"][0]["layer_id"])
        f = 20
        a = rig.evaluate(before["cast"][0]["keys"], f)["root"]["pos"]
        b = rig.evaluate(after["cast"][0]["keys"], f)["root"]["pos"]
        self.assertEqual([round(x, 6) for x in a], [round(x, 6) for x in b])
        self.assertEqual(rig.camera_at(after, f), rig.camera_at(before, f))
        self.assertEqual(len(sc["cameras"]), 1)

    def test_cuts_make_shots_on_two_cameras_from_one_action(self):
        sc = self.s.scene_from_shot(self.shot["id"])
        camA = sc["cameras"][0]["id"]
        camB = self.s.add_camera(sc["id"], "Side")["id"]
        self.s.set_scene_camera_key(sc["id"], camB, 0, pos=[6, 1.5, -3], target=[0, 1, -3], fov=40)
        out = self.s.set_cuts(sc["id"], [{"camera_id": camA, "start": 0, "end": 24},
                                         {"camera_id": camB, "start": 24, "end": 48}])
        first, second = out["shots"]
        self.assertEqual(first, self.shot["id"])                      # the original shot is kept as cut 1
        s2 = self.s.shot(second)
        self.assertEqual(s2["duration"], 24)
        self.assertTrue(s2["cast"][0]["layer_id"])                    # a cel layer was made for the cast member
        # Shot frame 0 of cut 2 is scene frame 24: the same pose as frame 24 of the original shot's view.
        full = self.s.shot(first)
        p_full = rig.evaluate(full["cast"][0]["keys"], 24)["root"]["pos"]
        p_cut = rig.evaluate(s2["cast"][0]["keys"], 0)["root"]["pos"]
        self.assertEqual([round(x, 6) for x in p_full], [round(x, 6) for x in p_cut])
        self.assertEqual(rig.camera_at(s2, 0)["pos"], [6.0, 1.5, -3.0])
        self.assertEqual(self.s.project(self.p["id"])["shots"], [first, second])

    def test_editing_one_shot_edits_the_scene_for_all(self):
        sc = self.s.scene_from_shot(self.shot["id"])
        camA = sc["cameras"][0]["id"]
        out = self.s.set_cuts(sc["id"], [{"camera_id": camA, "start": 0, "end": 24},
                                         {"camera_id": camA, "start": 24, "end": 48}])
        s2 = out["shots"][1]
        self.s.set_pose_key(s2, self.cast["id"], 6, joints={"neck": [30, 0, 0]})    # shot frame 6 = scene frame 30
        sc = self.s.scene(sc["id"])
        self.assertIn(30, [k["f"] for k in sc["cast"][0]["keys"]])
        first = self.s.shot(out["shots"][0])
        self.assertEqual(rig.evaluate(first["cast"][0]["keys"], 30)["joints"]["neck"][0], 30.0)
        # A block placed from one shot exists in every shot of the scene.
        self.s.add_object(s2, "Crate", "box", [1, 0, -2], [0.5, 0.5, 0.5])
        self.assertEqual([o["name"] for o in first["objects"] + self.s.shot(out["shots"][0])["objects"]][-1], "Crate")
        # A member added in one shot gets a layer in the other.
        ann = self.s.create_asset("character", "Ann", "friend")
        self.s.add_cast(s2, ann["id"], pos=[1, 0, 0])
        names = [l["name"] for l in self.s.shot(out["shots"][0])["layers"]]
        self.assertIn("Ann", names)
        self.assertTrue(all(scenes.link(self.s.store.get("shots", x)) for x in out["shots"]))
