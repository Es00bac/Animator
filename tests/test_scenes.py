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

    def test_a_change_to_a_shots_own_layers_leaves_the_scene_unwritten(self):
        """An episode scene is a megabyte of pose keys: showing or hiding a layer of one cut must not write it again (nor put
        out of date what every cut keeps under its revision); a change to the action does write it."""
        sc = self.s.scene_from_shot(self.shot["id"])
        rev = self.s.store.rev("scenes", sc["id"])
        layer = self.s.shot(self.shot["id"])["layers"][0]
        self.s.update_layer(self.shot["id"], layer["id"], {"visible": False})
        self.assertEqual(self.s.store.rev("scenes", sc["id"]), rev)
        self.assertFalse(next(l for l in self.s.shot(self.shot["id"])["layers"] if l["id"] == layer["id"])["visible"])
        self.s.set_pose_key(self.shot["id"], self.cast["id"], 6, joints={"neck": [20, 0, 0]})
        self.assertGreater(self.s.store.rev("scenes", sc["id"]), rev)
        self.assertEqual(rig.evaluate(self.s.scene(sc["id"])["cast"][0]["keys"], 6)["joints"]["neck"][0], 20.0)

    def test_many_pose_keys_in_one_write_are_the_keys_one_call_each_would_make(self):
        """A staging tool puts a whole performance at once: the same keys as a call per key, with one scene write."""
        sc = self.s.scene_from_shot(self.shot["id"])
        sid, cid = self.shot["id"], self.cast["id"]
        batch = [{"f": 5, "joints": {"neck": [10, 0, 0]}}, {"f": 9, "root": {"yaw": 30}, "ease": "linear"},
                 {"f": 5, "joints": {"l_elbow": [40, 0, 0]}}, {"f": 12, "joints": {"spine": [5, 0, 0]}, "replace": True}]
        keep = [dict(k) for k in self.s.shot(sid)["cast"][0]["keys"]]
        for k in batch:
            self.s.set_pose_key(sid, cid, k["f"], k.get("joints"), k.get("root"), None, k.get("ease"), bool(k.get("replace")))
        one_by_one = self.s.shot(sid)["cast"][0]["keys"]
        self.s.set_pose_keys(sid, cid, [{"f": k["f"], "root": k["root"], "joints": k["joints"], "replace": True,
                                         "ease": k.get("ease")} for k in keep], clear=[0, 47])
        rev = self.s.store.rev("scenes", sc["id"])
        out = self.s.set_pose_keys(sid, cid, batch)
        self.assertEqual(self.s.store.rev("scenes", sc["id"]), rev + 1)               # one write
        self.assertEqual(out["keys"], 4)
        self.assertEqual(self.s.shot(sid)["cast"][0]["keys"], one_by_one)
        out = self.s.set_pose_keys(sid, cid, [{"f": 20, "joints": {"neck": [0, 0, 0]}}], clear=[10, 30])
        self.assertGreater(out["removed"], 0)
        self.assertEqual([k["f"] for k in self.s.shot(sid)["cast"][0]["keys"] if 10 <= k["f"] <= 30], [20])
        for bad in ([], [{"joints": {}}], [{"f": 1, "joints": {"tail": [1, 0, 0]}}], [{"f": 1, "ease": "wobble"}]):
            with self.assertRaises(Exception):
                self.s.set_pose_keys(sid, cid, bad)

    def test_a_view_shares_nothing_with_the_shot_or_the_stored_scene(self):
        """resolve uses the scene it has just read without copying it (an episode scene is a megabyte of pose keys): what a
        caller does to the view never reaches the shot it passed or the next view."""
        sc = self.s.scene_from_shot(self.shot["id"])
        self.s.add_object(self.shot["id"], "Crate", "box", [1, 0, -2], [0.5, 0.5, 0.5])
        shot = self.s.store.get("shots", self.shot["id"])
        kept = repr(shot)
        view = scenes.resolve(self.s.store, shot)
        view["cast"][0]["keys"][0]["f"] = 999
        view["cast"][0]["keys"][0]["root"] = None
        view["objects"][0]["pos"][0] = 99.0
        view["camera3d"]["keys"][0]["pos"][0] = 99.0
        view["layers"].clear()
        self.assertEqual(repr(shot), kept)
        again = scenes.resolve(self.s.store, shot)
        self.assertEqual(again["cast"][0]["keys"][0]["f"], 0)
        self.assertIsNotNone(again["cast"][0]["keys"][0].get("root"))
        self.assertEqual(again["objects"][0]["pos"][0], 1.0)
        self.assertNotEqual(again["camera3d"]["keys"][0]["pos"][0], 99.0)
        self.assertTrue(again["layers"])
        self.assertEqual(self.s.scene(sc["id"])["cast"][0]["keys"][0]["f"], 0)


class ActingToolsTest(unittest.TestCase):
    def test_reach_look_sit_plant(self):
        import math
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(Path(tmp) / "data", start_engine=False)
            p = s.create_project("Film")
            shot = s.create_shot(p["id"], "Kitchen", duration=24)
            bob = s.create_asset("character", "Bob", "cook")
            ann = s.create_asset("character", "Ann", "guest")
            b = s.add_cast(shot["id"], bob["id"], pos=[0, 0, 0])
            a = s.add_cast(shot["id"], ann["id"], pos=[1.5, 0, 0])
            stool = s.add_object(shot["id"], "Stool", "cylinder", [1.5, 0, 0.8], [0.4, 0.7, 0.4])
            s.pose_reach(shot["id"], b["id"], 6, "r", target=[-0.3, 1.1, 0.4])   # his right is -x, facing us
            sh = s.shot(shot["id"])
            w = rig.solve(rig.evaluate(sh["cast"][0]["keys"], 6), sh["cast"][0]["body"])
            self.assertLess(math.dist(w["r_hand"]["pos"], [-0.3, 1.1, 0.4]), 0.02)
            s.pose_look(shot["id"], b["id"], 6, other=a["id"], joint="head")
            sh = s.shot(shot["id"])
            pose = rig.evaluate(sh["cast"][0]["keys"], 6)
            w = rig.solve(pose, sh["cast"][0]["body"])
            R = w["head"]["rot"]
            fwd = [R[0][2], R[1][2], R[2][2]]
            self.assertGreater(fwd[0], 0.6)                       # Ann stands to his left on screen (+x): he looks at her
            s.pose_sit(shot["id"], a["id"], 0, object_id=stool["id"])
            sh = s.shot(shot["id"])
            m = sh["cast"][1]
            w = rig.solve(rig.evaluate(m["keys"], 0), m["body"])
            hips = (w["l_hip"]["pos"][1] + w["r_hip"]["pos"][1]) / 2
            self.assertAlmostEqual(hips, 0.7 + 0.1 * m["body"].get("height_m", 1.7) / 1.7, delta=0.03)
            self.assertLess(min(w["l_ankle"]["pos"][1], w["r_ankle"]["pos"][1]), 0.12)
            out = s.pose_plant(shot["id"], b["id"])
            self.assertTrue(out["planted"])
            sh = s.shot(shot["id"])
            for k in sh["cast"][0]["keys"]:
                self.assertAlmostEqual(rig.lowest_point(k, sh["cast"][0]["body"]), 0.0, delta=0.005)
            s.engine.stop()


class WorkspacePlanTest(unittest.TestCase):
    def test_scoped_conversation_and_floor_plan(self):
        from animator.director import DirectorManager
        from animator.studio import Forbidden
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(Path(tmp) / "data", start_engine=False)
            mgr = s.directors or DirectorManager(s)
            d = mgr.create(workspace="character")
            agent = mgr.agent_id(d)
            bob = s.create_asset("character", "Bob", "courier", by=agent)
            self.assertEqual(bob["workspace"], "character")
            with self.assertRaises(Forbidden):
                s.create_asset("prop", "Lamp", "a lamp", by=agent)
            self.assertIn("Character workspace", mgr.system_prompt(agent, mgr.get(d["id"])))
            env = s.create_asset("environment", "Diner", "a small diner")
            plan = {"size": [12, 10], "elements": [
                {"kind": "wall", "points": [[-5, -4], [5, -4], [5, 3]], "height": 2.8},
                {"kind": "block", "pos": [0, -1], "size": [3, 1.0, 0.6], "name": "Counter"},
                {"kind": "tree", "pos": [8, 2], "height": 5},
                {"kind": "road", "points": [[-6, 4], [6, 4], [6, 8], [-6, 8]]}],
                "cameras": [{"name": "Door", "pos": [0, 1.6, 4.5], "target": [0, 1.2, -2], "fov": 40}]}
            s.update_asset(env["id"], {"plan": plan})
            p = s.create_project("Film")
            shot = s.create_shot(p["id"], "In the diner", duration=24, environment_id=env["id"])
            s.add_object(shot["id"], "Hand-placed crate", "box", [1, 0, 1], [0.5, 0.5, 0.5])
            out = s.stage_plan(shot["id"])
            self.assertEqual(out["blocks"], 5)                       # 2 wall runs, the counter, trunk and crown
            again = s.stage_plan(shot["id"])                        # staging again replaces, never duplicates
            names = [o["name"] for o in s.shot(shot["id"])["objects"]]
            self.assertEqual(again["blocks"], 5)
            self.assertEqual(len(names), 6)
            self.assertIn("Hand-placed crate", names)
            wall = next(o for o in s.shot(shot["id"])["objects"] if o["name"] == "Wall 2")
            self.assertAlmostEqual(abs(wall["rot_y"]), 90, delta=0.01)    # the second run goes along z
            s.plan_camera(shot["id"], "Door", 0)
            self.assertEqual(rig.camera_at(s.shot(shot["id"]), 0)["pos"], [0.0, 1.6, 4.5])
            s.engine.stop()
