"""Props that move (docs/design.md "Props that move"): a layout block's keys and holds (rig.object_at and its browser twin
rig3d.objectAt), picking things up, carrying them and putting them down, and what that does to the guides, the holdout mattes
and the background plates. Offline: the queue is paused, no model turn ever starts."""

import io
import json
import math
import os
import random
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import sys

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_mcp import StudioCase  # noqa: E402

from animator import compose, guide, model, prompts, rig, scenes, sees, server  # noqa: E402
from animator.studio import StudioError  # noqa: E402

NODE = shutil.which("node")
STAND = rig.preset("stand")["joints"]
VIEWS = ("front", "side", "back", "three_quarter_bust")


def png(color=(180, 120, 90), size=(64, 96)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", size, color + (255,)).save(buf, "PNG")
    return buf.getvalue()


def walker(keys=None, body=None):
    """A cast member who stands at the origin at frame 0 and at x = 4 at frame 40 (facing +x), arms by the sides."""
    return {"id": "c1", "name": "Mara", "body": body or {"height_m": 1.7}, "layer_id": "l1",
            "keys": keys or [{"f": 0, "root": {"pos": [0, 0, 0], "yaw": 90}, "joints": STAND, "ease": "linear"},
                             {"f": 40, "root": {"pos": [4, 0, 0], "yaw": 90}, "joints": STAND, "ease": "linear"}]}


def block(**extra):
    return {"id": "o1", "name": "Cup", "shape": "cylinder", "pos": [1.0, 0.9, 0.5], "size": [0.1, 0.12, 0.1], "rot_y": 20,
            "color": "#d8d2c4", **extra}


def shot_of(*objects, cast=None):
    return {"id": "s", "width": 640, "height": 360, "duration": 120, "fps": 24, "cast": [cast or walker()], "objects": list(objects),
            "layers": [], "camera3d": {"keys": [{"f": 0, "pos": [0.5, 1.8, 6.0], "target": [1.0, 0.9, 0.3], "fov": 38, "ease": "linear"}]}}


def matrix_close(a, b, places=9):
    for r in range(3):
        for c in range(3):
            assert abs(a[r][c] - b[r][c]) < 10 ** -places, (a, b)


class ObjectMotionTest(unittest.TestCase):
    """rig.object_at: where a block is at any frame."""

    def test_a_block_that_stands_still_is_itself(self):
        cup = block()
        shot = shot_of(cup)
        self.assertIs(rig.object_at(shot, cup, 17), cup)
        self.assertIs(rig.objects_at(shot, 5), shot["objects"])
        self.assertFalse(rig.is_animated(cup))
        self.assertEqual(rig.block_matrix(cup), rig.rot_y(20))   # a block that never moves turns about the vertical as it always did

    def test_keys_move_a_block_like_a_camera(self):
        keys = [{"f": 10, "pos": [0, 0, 0], "rot": [0, 0, 0], "ease": "linear"}, {"f": 30, "pos": [2, 1, -2], "rot": [0, 90, 20], "ease": "linear"}]
        cup = block(keys=keys)
        shot = shot_of(cup)
        for f, t in ((0, 0.0), (10, 0.0), (15, 0.25), (20, 0.5), (30, 1.0), (99, 1.0)):   # before the first key the first holds, after the last the last
            o = rig.object_at(shot, cup, f)
            for a, b in zip(o["pos"], [2 * t, t, -2 * t]):
                self.assertAlmostEqual(a, b, places=9)
            for a, b in zip(o["rot"], [0, 90 * t, 20 * t]):
                self.assertAlmostEqual(a, b, places=9)
            self.assertEqual(o["rot_y"], o["rot"][1])
            self.assertNotIn("held", o)
        # the ease of the earlier key shapes its segment; "hold" keeps the value until the next key
        eased = block(keys=[{**keys[0], "ease": "ease_in"}, keys[1]])
        self.assertAlmostEqual(rig.object_at(shot, eased, 20)["pos"][0], 2 * 0.25, places=9)
        held = block(keys=[{**keys[0], "ease": "hold"}, keys[1]])
        self.assertEqual(rig.object_at(shot, held, 29)["pos"], [0, 0, 0])
        self.assertEqual(rig.object_at(shot, held, 30)["pos"], [2, 1, -2])
        # a key with only rot_y (what the old field meant) is a turn about the vertical; one without a pos keeps the block's own
        yawed = block(keys=[{"f": 0, "rot_y": 0}, {"f": 10, "rot_y": 100}])
        o = rig.object_at(shot, yawed, 5)
        self.assertEqual((o["pos"], o["rot"]), ([1.0, 0.9, 0.5], [0.0, 50.0, 0.0]))

    def test_a_hold_makes_the_block_follow_a_joint(self):
        hold = {"cast_id": "c1", "joint": "r_hand", "from": 10, "to": 30, "offset": [0.02, -0.03, 0.05], "rot": [10, 20, 30]}
        cup = block(holds=[hold])
        shot = shot_of(cup)
        for f in (10, 17.5, 30):
            o = rig.object_at(shot, cup, f)
            j = rig.solve(rig.evaluate(shot["cast"][0]["keys"], f), shot["cast"][0]["body"])["r_hand"]
            d = rig._apply(j["rot"], hold["offset"])
            for a, b in zip(o["pos"], [j["pos"][i] + d[i] for i in range(3)]):
                self.assertAlmostEqual(a, b, places=9)
            matrix_close(rig.block_matrix(o), rig._mul(j["rot"], rig.euler_matrix(hold["rot"])))
            self.assertEqual(o["held"], {"cast_id": "c1", "joint": "r_hand", "from": 10, "to": 30})
        self.assertNotIn("held", rig.object_at(shot, cup, 9))
        self.assertNotIn("held", rig.object_at(shot, cup, 31))

    def test_a_block_let_go_stays_where_it_was_let_go(self):
        hold = {"cast_id": "c1", "joint": "r_hand", "from": 10, "to": 20, "offset": [0, 0, 0], "rot": [0, 0, 0]}
        cup = block(holds=[hold])
        shot = shot_of(cup)
        before = rig.object_at(shot, cup, 0)
        self.assertEqual((before["pos"], before["rot"]), ([1.0, 0.9, 0.5], [0.0, 20.0, 0.0]))   # until picked up it stands where it was set
        let_go = rig.object_at(shot, cup, 20)
        for f in (21, 30, 40, 100):                                                              # the character walks on; the block does not
            o = rig.object_at(shot, cup, f)
            self.assertEqual((o["pos"], o["rot"]), (let_go["pos"], let_go["rot"]))
            self.assertNotIn("held", o)
        # a key after the hold takes it from where it was let go
        keyed = block(holds=[hold], keys=[{"f": 60, "pos": [3, 0, 3], "rot": [0, 0, 0], "ease": "linear"}])
        shot = shot_of(keyed)
        mid = rig.object_at(shot, keyed, 40)
        for a, b, c in zip(mid["pos"], let_go["pos"], [3, 0, 3]):
            self.assertAlmostEqual(a, b + (c - b) * 0.5, places=9)
        self.assertEqual(rig.object_at(shot, keyed, 60)["pos"], [3, 0, 3])
        # no motion towards where a hold takes it: with keys A at 0 and B at 100 and a hold from 40, it stays at A until picked up
        two = block(holds=[{**hold, "from": 40, "to": 60}], keys=[{"f": 0, "pos": [0, 0, 0], "rot": [0, 0, 0], "ease": "linear"},
                                                                 {"f": 100, "pos": [5, 0, 0], "rot": [0, 0, 0], "ease": "linear"}])
        shot = shot_of(two)
        self.assertEqual(rig.object_at(shot, two, 39)["pos"], [0, 0, 0])
        released = rig.object_at(shot, two, 60)["pos"]
        end = rig.object_at(shot, two, 100)["pos"]
        self.assertEqual(end, [5, 0, 0])
        self.assertAlmostEqual(rig.object_at(shot, two, 80)["pos"][0], released[0] + (5 - released[0]) * 0.5, places=9)

    def test_a_hold_whose_holder_is_gone_is_ignored(self):
        cup = block(holds=[{"cast_id": "nobody", "joint": "r_hand", "from": 5, "to": None, "offset": [0, 0, 0], "rot": [0, 0, 0]}])
        o = rig.object_at(shot_of(cup), cup, 30)
        self.assertEqual(o["pos"], [1.0, 0.9, 0.5])

    def test_euler_matrices_round_trip(self):
        rnd = random.Random(3)
        for _ in range(60):
            r = [rnd.uniform(-85, 85), rnd.uniform(-180, 180), rnd.uniform(-180, 180)]
            matrix_close(rig.euler_matrix(rig.matrix_euler(rig.euler_matrix(r))), rig.euler_matrix(r), places=9)
        self.assertEqual(rig.euler_matrix([0, 33, 0]), rig.rot_y(33))
        matrix_close(rig.euler_matrix(rig.matrix_euler(rig.euler_matrix([90, 40, 0]))), rig.euler_matrix([90, 40, 0]))   # at x = 90 (gimbal)

    def test_scene_frames_shift_keys_and_holds(self):
        cup = block(keys=[{"f": 30, "pos": [0, 0, 0], "rot": [0, 0, 0]}], holds=[{"cast_id": "c1", "joint": "l_hand", "from": 50, "to": None, "offset": [0, 0, 0], "rot": [0, 0, 0]},
                                                                               {"cast_id": "c1", "joint": "l_hand", "from": 70, "to": 90, "offset": [0, 0, 0], "rot": [0, 0, 0]}])
        shifted = scenes._shift_objects([cup], -20)[0]
        self.assertEqual([k["f"] for k in shifted["keys"]], [10])
        self.assertEqual([(h["from"], h["to"]) for h in shifted["holds"]], [(30, None), (50, 70)])
        self.assertEqual(scenes._shift_objects([shifted], 20)[0], cup)
        self.assertEqual(cup["keys"][0]["f"], 30)   # the stored block is untouched


class MatteAndDepthTest(unittest.TestCase):
    """The holdout matte and the depth sort see a block where it is at the frame."""

    def test_the_matte_follows_the_block(self):
        crate = {"id": "o1", "name": "Crate", "shape": "box", "pos": [-1.0, 0, 0], "size": [0.6, 0.6, 0.6], "rot_y": 0,
                 "keys": [{"f": 0, "pos": [-1.0, 0, 0], "rot": [0, 0, 0], "ease": "linear"}, {"f": 40, "pos": [1.0, 0, 0], "rot": [0, 0, 0], "ease": "linear"}]}
        shot = shot_of(crate)
        centers = []
        for f in (0, 40):
            mask = np.asarray(compose.block_matte(shot, rig.objects_at(shot, f), f, 320, 180))
            ys, xs = np.nonzero(mask > 127)
            self.assertGreater(len(xs), 100)
            centers.append(xs.mean())
        self.assertGreater(centers[1] - centers[0], 40)   # it moved right across the frame

    def test_a_tilted_block_is_seen_tilted(self):
        upright = {"id": "o1", "name": "Plank", "shape": "box", "pos": [0, 0, 0], "size": [0.2, 1.2, 0.2], "rot_y": 0}
        lying = {**upright, "keys": [{"f": 0, "pos": [0, 0.1, 0], "rot": [0, 0, 90], "ease": "linear"}]}
        shot = shot_of(upright)
        a = np.asarray(compose.block_matte(shot, rig.objects_at(shot, 0), 0, 320, 180)) > 127
        shot = shot_of(lying)
        b = np.asarray(compose.block_matte(shot, rig.objects_at(shot, 0), 0, 320, 180)) > 127
        ya, xa = np.nonzero(a)
        yb, xb = np.nonzero(b)
        self.assertGreater(ya.max() - ya.min(), 2 * (xa.max() - xa.min()))   # standing: taller than wide
        self.assertGreater(xb.max() - xb.min(), 2 * (yb.max() - yb.min()))   # lying: wider than tall

    def test_depth_keys_use_the_block_at_the_frame(self):
        crate = {"id": "o1", "name": "Crate", "shape": "box", "pos": [0, 0, 0], "size": [0.6, 0.6, 0.6], "rot_y": 0,
                 "keys": [{"f": 0, "pos": [0, 0, 0], "rot": [0, 0, 0], "ease": "linear"}, {"f": 40, "pos": [0, 0, 3], "rot": [0, 0, 0], "ease": "linear"}]}
        shot = {**shot_of(crate), "layers": [{"id": "ly", "kind": "image", "object_id": "o1"}]}
        near, far = compose.depth_keys(shot, 40)["ly"][0], compose.depth_keys(shot, 0)["ly"][0]
        self.assertLess(near, far - 2.5)   # three meters toward the camera, three meters nearer


@unittest.skipUnless(NODE, "node is not installed")
class BrowserParityTest(unittest.TestCase):
    """web/js/rig3d.js objectAt and compositor-matte.js see blocks as animator/rig.py and compose.py do (AGENTS.md: both sides together)."""

    SCRIPT = r"""
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const R = await import(pathToFileURL(process.env.RIG3D).href);
const M = await import(pathToFileURL(process.env.MATTE).href);
const spec = JSON.parse(readFileSync(0, 'utf8'));
await R.loadRig({ get: async () => spec.rig });
const out = { at: [], masks: [], depth: [] };
for (const { shot, frames } of spec.cases) {
  for (const f of frames) {
    out.at.push(shot.objects.map((ob) => { const o = R.objectAt(shot, ob, f); return { pos: o.pos, rot: o.rot || null, held: o.held || null, m: R.blockMatrix(o) }; }));
  }
}
const D = await import(pathToFileURL(process.env.PLATE).href);
for (const { shot, frames } of spec.cases) {
  for (const f of frames) out.depth.push(Object.fromEntries(D.depthKeys(R.rigDef(), shot, f)));
}
for (const { shot, f, ow, oh, grow, ids } of spec.masks) {
  const objs = R.objectsAt(shot, f).filter((o) => ids.includes(o.id));
  const mask = M.blockMask(M.matteBlocks(objs, grow), R.cameraAt(shot, f), shot.width, shot.height, ow, oh);
  out.masks.push({ w: mask.w, h: mask.h, data: Array.from(mask.data) });
}
process.stdout.write(JSON.stringify(out));
"""

    def cases(self):
        rnd = random.Random(21)
        joints = ["l_hand", "r_hand", "head", "chest", "pelvis", "l_wrist", "r_ankle"]
        cases = []
        for _ in range(12):
            cast = walker(body=rnd.choice([{"height_m": 1.7}, {"height_m": 0.9, "preset": "penguin"}, {"height_m": 1.2, "preset": "chibi"}]))
            keys = [{"f": 0, "root": {"pos": [0, 0, 0], "yaw": 0}, "joints": {}, "ease": "linear"}]
            for f in (15, 30, 50):
                keys.append({"f": f, "root": {"pos": [rnd.uniform(-2, 2), 0, rnd.uniform(-2, 2)], "yaw": rnd.uniform(-180, 180)},
                             "joints": {j: [rnd.uniform(-40, 60), rnd.uniform(-30, 30), rnd.uniform(-20, 40)] for j in ("r_shoulder", "r_elbow", "spine", "head")},
                             "ease": rnd.choice(["linear", "ease_in", "ease_out", "ease_in_out", "hold"])})
            cast["keys"] = keys
            objs = []
            for i in range(3):
                ob = block(id=f"o{i}", shape=rnd.choice(["box", "cylinder", "sphere"]), pos=[rnd.uniform(-2, 2), rnd.uniform(0, 1), rnd.uniform(-1, 1)],
                           size=[rnd.uniform(.1, 1), rnd.uniform(.1, 1), rnd.uniform(.1, 1)], rot_y=rnd.uniform(-180, 180))
                if i:
                    ob["keys"] = [{"f": f, "pos": [rnd.uniform(-3, 3), rnd.uniform(0, 2), rnd.uniform(-3, 3)],
                                   **({"rot": [rnd.uniform(-90, 90), rnd.uniform(-180, 180), rnd.uniform(-90, 90)]} if rnd.random() < .7 else {"rot_y": rnd.uniform(-90, 90)}),
                                   "ease": rnd.choice(["linear", "ease_in", "ease_out", "ease_in_out", "hold"])} for f in sorted(rnd.sample(range(0, 70, 5), rnd.choice([1, 2, 3])))]
                if i == 2 or rnd.random() < .4:
                    a = rnd.randrange(0, 40)
                    hold = {"cast_id": "c1", "joint": rnd.choice(joints), "from": a, "to": rnd.choice([None, a + rnd.randrange(3, 30)]),
                            "offset": [rnd.uniform(-.1, .1) for _ in range(3)], "rot": [rnd.uniform(-90, 90), rnd.uniform(-180, 180), rnd.uniform(-90, 90)]}
                    if hold["to"] is not None and rnd.random() < .5:   # set down exactly there
                        hold["land"] = {"pos": [rnd.uniform(-2, 2), rnd.uniform(0, 1), rnd.uniform(-2, 2)], "rot": [0.0, rnd.uniform(-180, 180), 0.0]}
                    ob["holds"] = [hold]
                objs.append(ob)
            shot = shot_of(*objs, cast=cast)
            shot["layers"] = [{"id": "cel", "kind": "cel", "cast_id": "c1"}] + [{"id": f"img{i}", "kind": "image", "object_id": o["id"]}
                                                                              for i, o in enumerate(objs)]
            cases.append({"shot": shot, "frames": [0, 3, 12.5, 20, 33, 45, 60, 90]})
        return cases

    def run_node(self, spec):
        env = dict(os.environ, RIG3D=str(ROOT / "web" / "js" / "rig3d.js"), MATTE=str(ROOT / "web" / "js" / "compositor-matte.js"),
                   PLATE=str(ROOT / "web" / "js" / "compositor-plate.js"))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", self.SCRIPT], input=json.dumps(spec), env=env,
                             capture_output=True, text=True, timeout=240)
        self.assertEqual(run.returncode, 0, run.stderr[:800])
        return json.loads(run.stdout)

    def test_object_at_matches_python(self):
        cases = self.cases()
        rig_json = json.loads(json.dumps(server._rig(None, {}, {}, {}, "user")))
        masks = []
        rnd = random.Random(5)
        for case in cases[:6]:
            shot = case["shot"]
            for f in (0, 20, 45):
                masks.append({"shot": shot, "f": f, "ow": 160, "oh": 90, "grow": rnd.choice([0, 0, 0.05]), "ids": ["o0", "o1", "o2"]})
        got = self.run_node({"rig": rig_json, "cases": cases, "masks": masks})
        i = 0
        for case in cases:
            shot = case["shot"]
            for f in case["frames"]:
                for ob, g in zip(shot["objects"], got["at"][i]):
                    want = rig.object_at(shot, ob, f)
                    for a, b in zip(want["pos"], g["pos"]):
                        self.assertAlmostEqual(a, b, places=9, msg=(ob["id"], f))
                    matrix_close(rig.block_matrix(want), g["m"], places=9)
                    if want.get("rot") is not None:
                        for a, b in zip(want["rot"], g["rot"]):
                            self.assertAlmostEqual(a, b, places=7)
                    self.assertEqual(want.get("held"), g["held"], (ob["id"], f))
                i += 1
        # the depth sort stacks cut-outs by where their blocks are at the frame
        i = 0
        for case in cases:
            for f in case["frames"]:
                want = compose.depth_keys(case["shot"], f)
                self.assertEqual(set(want), set(got["depth"][i]))
                for k, (depth, tie) in want.items():
                    self.assertAlmostEqual(depth, got["depth"][i][k][0], places=9, msg=(k, f))
                    self.assertEqual(tie, got["depth"][i][k][1])
                i += 1
        held = sum(1 for case in cases for f in case["frames"] for ob in case["shot"]["objects"] if rig.object_at(case["shot"], ob, f).get("held"))
        landed = sum(1 for case in cases for ob in case["shot"]["objects"] for h in ob.get("holds", []) if h.get("land"))
        self.assertGreater(held, 15)     # (the cases do hold blocks, and set some down exactly)
        self.assertGreater(landed, 2)
        # the holdout's ray-cast grid is the one compose.py smooths up, for blocks that move, hold and tilt
        wrong, total, moved = 0, 0, 0
        for m, g in zip(masks, got["masks"]):
            shot = m["shot"]
            objs = rig.objects_at(shot, m["f"])
            mw, mh, hit = compose.block_grid(shot, objs, m["f"], m["ow"], m["oh"], m["grow"])
            self.assertEqual((g["w"], g["h"]), (mw, mh))
            data = np.array(g["data"], np.uint8).reshape(mh, mw) > 0
            wrong += int((data != hit).sum())
            total += data.size
            moved += int(hit.any())
        self.assertGreater(moved, 6)   # (the cases do put blocks in front of the camera)
        self.assertLess(wrong / total, 0.0005, (wrong, total))


class CarryCase(unittest.TestCase):
    """Mara and a cup on a counter, a table across the room. The studio's own acting tools do everything below."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.s = s = server.build(cls.tmp.name, start_engine=False)
        s.update_settings({"queue_paused": True})
        cls.mara = s.create_asset("character", "Mara", "a courier with a green scarf", body={"height_m": 1.68})
        for v in VIEWS:
            s.import_view(cls.mara["id"], v, png())
        cls.cup_item = s.create_asset("prop", "Cup", "a white ceramic cup")
        p = s.create_project("Props")
        cls.shot = s.create_shot(p["id"], "Fetch", "Mara fetches a cup from the counter and sets it on the table", duration=240)
        sid = cls.sid = cls.shot["id"]
        cls.m = s.add_cast(sid, cls.mara["id"], pos=[-2.2, 0, 1.4], yaw=90)
        cls.counter = s.add_object(sid, "Counter", "box", pos=[0, 0, 0.9], size=[2.4, 0.9, 0.6])
        cls.cup = s.add_object(sid, "Cup", "cylinder", pos=[-0.3, 0.9, 0.9], size=[0.09, 0.11, 0.09], color="#ff00ff",
                               asset_id=cls.cup_item["id"])
        cls.table = s.add_object(sid, "Table", "box", pos=[2.2, 0, -0.6], size=[1.0, 0.75, 0.7])
        s.set_camera3d_key(sid, 0, pos=[0.6, 1.9, 6.2], target=[0.2, 0.9, 0.3], fov=38)
        cls.cid = cls.m["id"]
        s.walk(sid, cls.cid, 0, 60, [-0.35, 1.45])
        s.turn(sid, cls.cid, 60, 72, yaw=180)
        cls.picked = s.pick_up(sid, cls.cid, cls.cup["id"], 90)
        cls.walked = s.walk(sid, cls.cid, 104, 172, [2.2, 0.05])
        s.turn(sid, cls.cid, 172, 184, yaw=180)
        cls.put = s.put_down(sid, cls.cid, 204, onto=cls.table["id"])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def shot_now(self):
        return self.s.shot(self.sid)

    def cup_now(self, shot=None):
        shot = shot or self.shot_now()
        return next(o for o in shot["objects"] if o["id"] == self.cup["id"])


class PickUpAndPutDownTest(CarryCase):
    def test_the_answer_says_what_happened_in_words(self):
        r = self.picked
        self.assertEqual((r["holds_from"], r["side"], r["name"]), (90, "r", "Cup"))
        self.assertLess(r["reach_miss_cm"], 1.5)
        self.assertIn("bending forward", r["bent_over"])
        self.assertEqual(r["keys"], [82, 90, 96])
        self.assertIn("right hand", r["note"])
        self.assertEqual(self.walked["keys"] > 10, True)
        self.assertEqual((self.put["released_at"], self.put["on"]), (204, "Table"))
        self.assertLess(self.put["off_the_spot_cm"], 1.5)

    def test_the_cup_stays_on_the_counter_until_it_is_picked_up(self):
        shot = self.shot_now()
        cup = self.cup_now(shot)
        for f in (0, 40, 89):
            o = rig.object_at(shot, cup, f)
            self.assertEqual(o["pos"], [-0.3, 0.9, 0.9])
            self.assertNotIn("held", o)

    def test_the_hand_takes_the_cup_where_it_stands_and_the_cup_goes_with_the_hand(self):
        shot = self.shot_now()
        cup = self.cup_now(shot)
        o = rig.object_at(shot, cup, 90)
        self.assertEqual(o["held"]["joint"], "r_hand")
        for a, b in zip(o["pos"], [-0.3, 0.9, 0.9]):
            self.assertAlmostEqual(a, b, delta=0.015)   # it does not jump when the hand takes it
        hold = cup["holds"][0]
        # while it is carried it keeps its place in the hand: the same offset in the hand's own frame, whatever the arm and legs do
        for f in range(90, 205, 7):
            member = shot["cast"][0]
            j = rig.solve(rig.evaluate(member["keys"], f), member["body"])["r_hand"]
            at = rig.object_at(shot, cup, f)
            d = [at["pos"][i] - j["pos"][i] for i in range(3)]
            local = [sum(j["rot"][r][c] * d[r] for r in range(3)) for c in range(3)]
            for a, b in zip(local, hold["offset"]):
                self.assertAlmostEqual(a, b, places=6)
        # carried in front of the chest, not out at arm's length or through the body
        for f in (100, 130, 160):
            member = shot["cast"][0]
            w = rig.solve(rig.evaluate(member["keys"], f), member["body"])
            at = rig.object_at(shot, cup, f)
            self.assertLess(math.dist(at["pos"], w["pelvis"]["pos"]), 0.85)
            self.assertGreater(at["pos"][1], w["pelvis"]["pos"][1] - 0.05)

    def test_the_cup_rides_along_when_she_walks(self):
        shot = self.shot_now()
        cup = self.cup_now(shot)
        a, b = rig.object_at(shot, cup, 106)["pos"], rig.object_at(shot, cup, 170)["pos"]
        self.assertGreater(math.dist([a[0], a[2]], [b[0], b[2]]), 2.0)   # she walked about three meters; so did the cup
        # her carrying arm stays in its carry pose through the walk, the other arm swings
        member = shot["cast"][0]
        carried = cup["holds"][0]["carry"]
        for k in member["keys"]:
            if 110 <= k["f"] <= 165:
                for name, v in carried.items():
                    for x, y in zip(k["joints"][name], v):
                        self.assertAlmostEqual(x, y, delta=0.5)
                self.assertEqual(rig.hand_shape(k["hands"]["r"]), rig.hand_shape("grip"))
        swing = [k["joints"]["l_shoulder"][0] for k in member["keys"] if 110 <= k["f"] <= 165]
        self.assertGreater(max(swing) - min(swing), 15)

    def test_it_is_set_on_the_table_and_stays_there(self):
        shot = self.shot_now()
        cup = self.cup_now(shot)
        self.assertEqual(cup["holds"][0]["to"], 204)
        top = self.table["pos"][1] + self.table["size"][1]
        for f in (205, 215, 239):                                   # (the hand brings it to frame 204; after that it rests where it was set)
            o = rig.object_at(shot, cup, f)
            self.assertAlmostEqual(o["pos"][1], top, places=6)      # exactly on the top, not in it and not above it
            self.assertEqual(o["rot"][0], 0.0)                      # upright
            self.assertEqual(o["rot"][2], 0.0)
            self.assertGreater(o["pos"][0], 1.75)
            self.assertLess(o["pos"][0], 2.65)                      # inside the table's top
            self.assertLess(abs(o["pos"][2] + 0.6), 0.35)
            self.assertNotIn("held", o)
        self.assertEqual(rig.object_at(shot, cup, 205)["pos"], rig.object_at(shot, cup, 239)["pos"])
        held = rig.object_at(shot, cup, 204)                        # the last frame in her hand is where the hand has brought it
        self.assertEqual(held["held"]["to"], 204)
        for a, b in zip(held["pos"], rig.object_at(shot, cup, 205)["pos"]):
            self.assertAlmostEqual(a, b, delta=0.012)
        # her arm goes back to rest afterwards
        member = shot["cast"][0]
        last = rig.evaluate(member["keys"], 230)
        self.assertEqual([round(c) for c in last["joints"]["r_elbow"]], [8, 0, 0])

    def test_the_whole_thing_stays_within_the_human_range(self):
        member = self.shot_now()["cast"][0]
        for f in range(0, 240, 3):
            self.assertEqual(rig.violations(rig.evaluate(member["keys"], f)), [], f)
            low = rig.lowest_point(rig.evaluate(member["keys"], f), member["body"])
            self.assertGreater(low, -0.02, f)   # never through the floor
            self.assertLess(low, 0.05, f)       # and never off it

    def test_what_she_holds_is_in_her_pose_guide(self):
        s, shot = self.s, self.shot_now()
        member = shot["cast"][0]
        f = 130
        self.assertEqual([o["id"] for o in guide.held_by(shot, member, f)], [self.cup["id"]])
        self.assertEqual(guide.held_by(shot, member, 80), [])
        size = (640, 360)
        p = rig.solve(rig.evaluate(member["keys"], f), member["body"])["pelvis"]["pos"]
        near = {**shot, "camera3d": {"keys": [{"f": 0, "pos": [p[0] + 0.9, 1.5, p[2] + 2.2], "target": [p[0], 1.0, p[2]], "fov": 40, "ease": "linear"}]}}
        at = rig.object_at(near, self.cup_now(near), f)
        x, y, _z = rig.project(rig.camera_at(near, f), rig.block_center(at), *size)
        img = np.asarray(guide.render_pose_guide(near, f, size=size, cast_ids=[member["id"]], occlude=False).convert("RGB")).astype(int)
        box = img[max(0, int(y) - 14):int(y) + 14, max(0, int(x) - 14):int(x) + 14]
        magenta = (box[..., 0] > 120) & (box[..., 2] > 120) & (box[..., 1] < 0.7 * np.minimum(box[..., 0], box[..., 2]))
        self.assertGreater(int(magenta.sum()), 10)   # the cup's own color is there, in her hand
        # the same frame with the cup left standing on the counter has no such pixels at her hand
        still = {**near, "objects": [{k: v for k, v in o.items() if k != "holds"} if o["id"] == self.cup["id"] else o for o in near["objects"]]}
        img2 = np.asarray(guide.render_pose_guide(still, f, size=size, cast_ids=[member["id"]], occlude=False).convert("RGB")).astype(int)
        box2 = img2[max(0, int(y) - 14):int(y) + 14, max(0, int(x) - 14):int(x) + 14]
        self.assertEqual(int(((box2[..., 0] > 120) & (box2[..., 2] > 120) & (box2[..., 1] < 0.7 * np.minimum(box2[..., 0], box2[..., 2]))).sum()), 0)

    def test_the_drawing_prompt_says_what_is_held_and_attaches_its_design(self):
        s = self.s
        for v in model_views("prop"):
            s.import_view(self.cup_item["id"], v, png((250, 250, 245)))
        layer = self.m["layer_id"]
        job = s.request_key(self.sid, layer, 130)
        got = s.job_inputs(job["id"])
        self.assertIn("HELD: in this frame the character holds the Cup (a cylinder) in the right hand", got["prompt"])
        kinds = [i["kind"] for i in got["images"]]
        self.assertIn("held_design", kinds)
        held = got["images"][kinds.index("held_design")]
        self.assertIn("Design of the held Cup", held["label"])
        self.assertIn("What the character holds", [p["title"] for p in got["parts"]])
        # a frame where her hands are empty says nothing of the kind
        before = s.job_inputs(s.request_key(self.sid, layer, 40)["id"])
        self.assertNotIn("HELD:", before["prompt"])
        self.assertNotIn("held_design", [i["kind"] for i in before["images"]])


def model_views(kind):
    from animator import model
    return model.view_keys(kind)


class ActingToolsTest(unittest.TestCase):
    """The tools' own rules and refusals, on a small fixture."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = s = server.build(self.tmp.name, start_engine=False)
        mara = s.create_asset("character", "Mara", "a courier")
        p = s.create_project("P")
        self.sid = s.create_shot(p["id"], "S", "", duration=120)["id"]
        self.m = s.add_cast(self.sid, mara["id"], pos=[0, 0, 1.4], yaw=180)
        self.cup = s.add_object(self.sid, "Cup", "cylinder", pos=[-0.15, 0.9, 0.95], size=[0.09, 0.11, 0.09])
        self.far = s.add_object(self.sid, "Barrel", "cylinder", pos=[4, 0, -3], size=[0.6, 0.9, 0.6])

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_block_out_of_reach_is_refused_with_advice(self):
        with self.assertRaises(StudioError) as e:
            self.s.pick_up(self.sid, self.m["id"], self.far["id"], 20)
        self.assertIn("cannot reach", str(e.exception))
        self.assertIn("Walk them closer first", str(e.exception))
        self.assertNotIn("holds", [o for o in self.s.shot(self.sid)["objects"] if o["id"] == self.far["id"]][0])
        with self.assertRaises(StudioError):
            self.s.pick_up(self.sid, self.m["id"], self.cup["id"], 0)   # the reach comes first: frame 1 at the earliest
        with self.assertRaises(StudioError):
            self.s.pick_up(self.sid, self.m["id"], self.cup["id"], 10, side="x")

    def test_putting_down_needs_something_in_the_hand(self):
        with self.assertRaises(StudioError) as e:
            self.s.put_down(self.sid, self.m["id"], 30)
        self.assertIn("pick something up first", str(e.exception))

    def test_keys_a_hold_and_what_may_be_changed_by_hand(self):
        s, sid, cup = self.s, self.sid, self.cup
        s.set_object_key(sid, cup["id"], 40, pos=[1, 0.9, 0.95])
        keys = [k for k in s.shot(sid)["objects"][0]["keys"]]
        self.assertEqual([(k["f"], k["pos"]) for k in keys], [(0, [-0.15, 0.9, 0.95]), (40, [1.0, 0.9, 0.95])])   # frame 0 keeps where it stood
        o = rig.object_at(s.shot(sid), s.shot(sid)["objects"][0], 20)
        self.assertAlmostEqual(o["pos"][0], 0.425, places=3)
        with self.assertRaises(StudioError):
            s.update_object(sid, cup["id"], {"pos": [0, 0, 0]})   # where it stands is the keys' to say
        with self.assertRaises(StudioError):
            s.fit_object(sid, cup["id"], 0, [[100, 200], [200, 200]])
        s.update_object(sid, cup["id"], {"name": "Mug", "color": "#ffffff"})   # name and look are still its own
        s.delete_object_key(sid, cup["id"], 40)
        s.delete_object_key(sid, cup["id"], 0)
        self.assertNotIn("keys", s.shot(sid)["objects"][0])
        with self.assertRaises(StudioError):
            s.delete_object_key(sid, cup["id"], 7)
        with self.assertRaises(StudioError):
            s.set_object_key(sid, cup["id"], 5, pos=[0, 0], ease="bouncy")

    def test_let_go_in_mid_air_and_take_a_hold_away(self):
        s, sid = self.s, self.sid
        s.pick_up(sid, self.m["id"], self.cup["id"], 20)
        with self.assertRaises(StudioError):
            s.set_object_key(sid, self.cup["id"], 40, pos=[0, 0, 0])   # not while she holds it
        at = rig.object_at(s.shot(sid), s.shot(sid)["objects"][0], 50)["pos"]
        r = s.release_object(sid, self.cup["id"], 50)
        self.assertEqual((r["released_at"], r["holder"]), (50, "Mara"))
        self.assertEqual([round(c, 3) for c in r["stays_at"]], [round(c, 3) for c in at])
        shot = s.shot(sid)
        self.assertEqual(shot["objects"][0]["holds"][0]["to"], 50)
        self.assertEqual(rig.object_at(shot, shot["objects"][0], 99)["pos"], rig.object_at(shot, shot["objects"][0], 51)["pos"])
        with self.assertRaises(StudioError):
            s.release_object(sid, self.cup["id"], 80)
        s.delete_hold(sid, self.cup["id"], 20)
        self.assertNotIn("holds", s.shot(sid)["objects"][0])
        with self.assertRaises(StudioError):
            s.delete_hold(sid, self.cup["id"], 20)

    def test_someone_else_takes_it_from_her_hand_and_removing_her_drops_it(self):
        s, sid = self.s, self.sid
        sam = s.add_cast(sid, s.create_asset("character", "Sam", "a clerk")["id"], pos=[0.0, 0, 0.75], yaw=0)
        s.pick_up(sid, self.m["id"], self.cup["id"], 20)
        out = s.pick_up(sid, sam["id"], self.cup["id"], 60)
        self.assertEqual(out["took_it_from"], "Mara")
        holds = s.shot(sid)["objects"][0]["holds"]
        self.assertEqual([(h["cast_id"], h["from"], h["to"]) for h in holds], [(self.m["id"], 20, 60), (sam["id"], 60, None)])
        self.assertEqual(rig.object_at(s.shot(sid), s.shot(sid)["objects"][0], 61)["held"]["cast_id"], sam["id"])
        s.remove_cast(sid, sam["id"])
        self.assertEqual([h["cast_id"] for h in s.shot(sid)["objects"][0]["holds"]], [self.m["id"]])

    def test_what_a_person_changes_needs_a_reason_and_is_recorded(self):
        for method, path in (("PUT", f"/api/shots/s/objects/o/keys"), ("DELETE", "/api/shots/s/objects/o/keys/5"), ("POST", "/api/shots/s/objects/o/release"),
                             ("DELETE", "/api/shots/s/objects/o/holds/5"), ("POST", "/api/shots/s/cast/c/pick-up"), ("POST", "/api/shots/s/cast/c/put-down")):
            self.assertTrue(server.is_edit(method, path), path)
        s = self.s
        s.set_why("the cup should slide to her")
        s.set_object_key(self.sid, self.cup["id"], 30, pos=[0.5, 0.9, 0.95], by="user")
        acts = s.recent_actions()
        self.assertTrue(any("Keyed" in a["message"] and a["why"] == "the cup should slide to her" for a in acts))

    def test_the_routes_reach_the_studio(self):
        s, sid = self.s, self.sid
        key = server._obj_key(s, {"id": sid, "oid": self.cup["id"]}, {}, {"f": 30, "pos": [1, 0.9, 1], "rot_y": 45}, "claude")
        self.assertEqual((key["f"], key["rot"]), (30, [0.0, 45.0, 0.0]))
        server._obj_key_del(s, {"id": sid, "oid": self.cup["id"], "f": "30"}, {}, {}, "claude")
        server._obj_key_del(s, {"id": sid, "oid": self.cup["id"], "f": "0"}, {}, {}, "claude")
        r = server._pick_up(s, {"id": sid, "cid": self.m["id"]}, {}, {"object_id": self.cup["id"], "f": 20}, "claude")
        self.assertEqual(r["holds_from"], 20)
        r = server._obj_release(s, {"id": sid, "oid": self.cup["id"]}, {}, {"f": 60}, "claude")
        self.assertEqual(r["released_at"], 60)
        server._obj_hold_del(s, {"id": sid, "oid": self.cup["id"], "start": "20"}, {}, {}, "claude")
        summary = s.shot_summary(sid)
        self.assertNotIn("moves", summary["objects"][0])
        s.set_object_key(sid, self.cup["id"], 10, pos=[0, 0.9, 1.0])
        self.assertIn("moves between frames", s.shot_summary(sid)["objects"][0]["moves"])


class BackgroundTest(CarryCase):
    """A block that moves or is held is not painted into a background plate; the job says so in plain words."""

    def layout_of(self, got):
        n = next(i["n"] for i in got["images"] if i["kind"] == "layout")
        return np.asarray(Image.open(self.s.store.blob_path(got["images"][n - 1]["blob"])).convert("RGB"))

    def test_the_plate_leaves_out_what_moves(self):
        s = self.s
        job = s.request_background(self.sid, frame=0)
        got = s.job_inputs(job["id"])
        self.assertTrue(got["preview"])
        # what the model is told, and what the person is told
        self.assertIn("These things move in this shot", got["prompt"])
        self.assertIn("Cup", got["prompt"].split("These things move in this shot")[1].split("\n\n")[0])
        self.assertEqual(len(got["left_out"]), 1)
        self.assertIn("“Cup” is held by Mara (right hand) from frame 90 to 204", got["left_out"][0])
        self.assertIn("Left out of the layout guide", got["note"])
        self.assertIn("draw_prop", got["note"])
        self.assertIn("Things that move (left out of the background)", [p["title"] for p in got["parts"]])
        # the layout guide has the counter and the table, and not the cup: it is the guide of a set without a cup
        with_cup_left_out = self.layout_of(got)
        s2 = s.shot(self.sid)
        no_cup = {**s2, "objects": [o for o in s2["objects"] if o["id"] != self.cup["id"]]}
        for o in no_cup["objects"]:
            self.assertFalse(rig.is_animated(o))
        frozen_size = tuple(s.settings()["gen_size"])
        self.assertEqual(with_cup_left_out.shape[:2], (frozen_size[1], frozen_size[0]))
        # (the cup standing still at frame 0 would be in the guide: take the holds away and look)
        still = {**s2, "objects": [{k: v for k, v in o.items() if k != "holds"} for o in s2["objects"]]}
        s.store.put("shots", {**s.store.get("shots", self.sid), "objects": still["objects"]})
        try:
            other = s.job_inputs(s.request_background(self.sid, frame=0)["id"])
            self.assertEqual(other["left_out"], [])
            self.assertNotIn("These things move", other["prompt"])
            self.assertGreater(int((self.layout_of(other).astype(int) != with_cup_left_out.astype(int)).any(axis=2).sum()), 20)   # the cup shows
        finally:
            s.store.put("shots", {**s.store.get("shots", self.sid), "objects": s2["objects"]})

    def test_a_set_piece_drawn_on_its_own_layer_is_left_out_too(self):
        """A still block drawn as its own cut-out (draw_prop) must not be painted into the plate as well, whatever the shot's
        action words say about it (the quality reel's pillar came back painted in, under its own cut-out)."""
        s = self.s
        shot = s.store.get("shots", self.sid)
        table = next(o for o in shot["objects"] if o["name"] == "Table")
        layers = list(shot["layers"])
        shot["layers"] = layers + [model.new_layer("image", "Table", fit="none", step=0, object_id=table["id"])]
        s.store.put("shots", shot)
        try:
            got = s.job_inputs(s.request_background(self.sid, frame=0)["id"])
            part = got["prompt"].split("These set pieces are drawn separately")[1].split("\n\n")[0]
            self.assertIn("Table", part)
            self.assertNotIn("Counter", part)
            self.assertIn("Set pieces on their own layers (left out of the background)", [p["title"] for p in got["parts"]])
        finally:
            shot = s.store.get("shots", self.sid)
            shot["layers"] = layers
            s.store.put("shots", shot)
        self.assertNotIn("These set pieces are drawn separately", s.job_inputs(s.request_background(self.sid, frame=0)["id"])["prompt"])

    def test_blocks_that_stand_still_are_still_in_it(self):
        s = self.s
        got = s.job_inputs(s.request_background(self.sid, frame=0)["id"])
        lay = self.layout_of(got).astype(int)
        shot = s.shot(self.sid)
        only_still = {**shot, "objects": [o for o in shot["objects"] if not rig.is_animated(o)]}
        self.assertEqual({o["name"] for o in only_still["objects"]}, {"Counter", "Table"})
        self.assertGreater(int((np.abs(lay - lay[0, 0]) > 20).any(axis=2).sum()), 1000)   # something is drawn: the counter and the table

    def test_only_what_moves_while_the_plate_is_on_screen_and_in_its_view_is_left_out(self):
        """A scene holds every set its cuts visit, so a plate names only what moves in the frames it covers and can see: a block
        keyed once stands still, the cup (held from frame 90) is still on the counter in frames 0-60, and a cart moving behind
        the camera is not mentioned; a cart moving in view is."""
        s, sid = self.s, self.sid
        before = s.store.get("shots", sid)
        try:
            lamp = s.add_object(sid, "Lamp", "box", pos=[1.2, 0, 0.2], size=[0.3, 1.6, 0.3])
            s.set_object_key(sid, lamp["id"], 0, pos=[1.2, 0, 0.3])   # (one key: a first key elsewhere adds one at frame 0)
            self.assertEqual(len(s.store.get("shots", sid)["objects"][-1]["keys"]), 1)
            behind = s.add_object(sid, "Cart behind", "box", pos=[0, 0, 40], size=[1, 1, 1])
            seen = s.add_object(sid, "Cart in view", "box", pos=[-1.5, 0, -2.5], size=[0.8, 0.8, 0.8])
            for o in (behind, seen):
                s.set_object_key(sid, o["id"], 0, pos=o["pos"])
                s.set_object_key(sid, o["id"], 60, pos=[o["pos"][0] + 2.0, 0, o["pos"][2]])
            got = s.job_inputs(s.request_background(sid, frame=0, mapped=True, cover=[0, 60])["id"])
            named = got["prompt"].split("These things move in this shot")[1].split("\n\n")[0] if "These things move" in got["prompt"] else ""
            self.assertIn("Cart in view", named)
            for quiet in ("Lamp", "Cart behind", "Cup"):
                self.assertNotIn(quiet, named)
            self.assertEqual(len(got["left_out"]), 1)
            # the cup and the lamp are in the guide (standing still here); over the whole shot the cup moves and is left out
            whole = s.job_inputs(s.request_background(sid, frame=0)["id"])
            self.assertIn("Cup", whole["prompt"].split("These things move in this shot")[1].split("\n\n")[0])
            self.assertGreater(int((self.layout_of(got).astype(int) != self.layout_of(whole).astype(int)).any(axis=2).sum()), 0)
        finally:
            s.store.put("shots", before)

    def test_a_prop_can_still_be_its_own_layer(self):
        # draw_prop for a block that moves is asked at a frame, and then looks where the block is at that frame
        s = self.s
        shot = s.shot(self.sid)
        cup = self.cup_now(shot)
        box = guide.block_bounds(shot, cup, 130, shot["width"], shot["height"])
        box0 = guide.block_bounds(shot, cup, 0, shot["width"], shot["height"])
        self.assertNotEqual([round(c) for c in box], [round(c) for c in box0])


class SeesTest(unittest.TestCase):
    def test_the_new_pictures_and_paragraphs_are_explained(self):
        d = sees.describe_image("Design of the held Cup, front view — draw it in the hand exactly like this")
        self.assertEqual((d["kind"], d["name"]), ("held_design", "Design of what is held, front view"))
        self.assertIn("holds in this frame", d["why"])
        self.assertIn("held_design", sees.kind_names())
        text = prompts.cel_drawing({"name": "Mara"}, {"name": "S", "fps": 24}, 5, [], mode="key",
                                   holding=["the Cup (a cylinder) in the right hand"])
        titles = [p["title"] for p in sees.prompt_parts(text)]
        self.assertIn("What the character holds", titles)
        self.assertNotIn("HELD:", prompts.cel_drawing({"name": "Mara"}, {"name": "S", "fps": 24}, 5, [], mode="key"))


class SceneTest(CarryCase):
    """The action of a scene is in scene frames: a shot that starts later sees the same block at the same moment."""

    def test_a_shot_cut_from_later_sees_the_cup_where_the_first_does(self):
        s = self.s
        sc = s.scene_from_shot(self.sid)
        cam = sc["cameras"][0]["id"]
        out = s.set_cuts(sc["id"], [{"camera_id": cam, "start": 0, "end": 120}, {"camera_id": cam, "start": 120, "end": 240}])
        first, second = (s.shot(i) for i in out["shots"])
        self.assertEqual(second["scene"]["start"], 120)
        cup1, cup2 = (next(o for o in x["objects"] if o["id"] == self.cup["id"]) for x in (first, second))
        self.assertEqual((cup2["holds"][0]["from"], cup2["holds"][0]["to"]), (90 - 120, 204 - 120))   # picked up before this shot starts
        for f in (0, 30, 60, 84, 100, 119):   # it is where the first shot has it at the same moment of the scene, in hand and on the table
            a, b = rig.object_at(second, cup2, f), rig.object_at(first, cup1, f + 120)
            for x, y in zip(a["pos"], b["pos"]):
                self.assertAlmostEqual(x, y, places=9)
            self.assertEqual(bool(a.get("held")), bool(b.get("held")))
        # letting go from the second shot writes the frame back in scene frames
        s.release_object(second["id"], self.cup["id"], 30)
        stored = next(o for o in s.scene(sc["id"])["objects"] if o["id"] == self.cup["id"])
        self.assertEqual((stored["holds"][0]["from"], stored["holds"][0]["to"]), (90, 150))
        self.assertNotIn("land", stored["holds"][0])


class McpPropsTest(StudioCase):
    """The three tools reach the studio through the MCP server, with answers an agent can read."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        s = cls.studio
        mara = s.create_asset("character", "Mara", "a courier")
        p = s.create_project("P")
        cls.sid = s.create_shot(p["id"], "S", "", duration=160)["id"]
        cls.cid = s.add_cast(cls.sid, mara["id"], pos=[0, 0, 1.4], yaw=180)["id"]
        cls.cup = s.add_object(cls.sid, "Cup", "cylinder", pos=[-0.15, 0.9, 0.95], size=[0.09, 0.11, 0.09])["id"]
        cls.table = s.add_object(cls.sid, "Table", "box", pos=[0.2, 0, 0.5], size=[0.8, 0.75, 0.5])["id"]

    def test_pick_up_put_down_and_object_key(self):
        c = self.mcp
        tools = {t["name"]: t for t in c.rpc("tools/list")["result"]["tools"]}
        for name in ("object_key", "pick_up", "put_down"):
            self.assertLess(len(tools[name]["description"]), 300, name)   # the manual is paid for on every turn
        out = c.data("pick_up", shot_id=self.sid, cast_id=self.cid, object_id=self.cup, frame=30)
        self.assertEqual((out["holds_from"], out["side"]), (30, "l"))
        err = c.call("object_key", shot_id=self.sid, object_id=self.cup, frame=40, pos=[0, 0, 0])   # not while she holds it
        self.assertTrue(err["isError"])
        self.assertIn("hand", err["content"][0]["text"])
        out = c.data("put_down", shot_id=self.sid, cast_id=self.cid, frame=80, onto=self.table)
        self.assertEqual((out["released_at"], out["on"]), (80, "Table"))
        self.assertLess(out["off_the_spot_cm"], 1.5)
        key = c.data("object_key", shot_id=self.sid, object_id=self.cup, frame=120, pos=[0.2, 0.75, 0.2], rot_y=90)
        self.assertEqual((key["f"], key["rot"]), (120, [0.0, 90.0, 0.0]))
        shot = self.studio.shot(self.sid)
        cup = next(o for o in shot["objects"] if o["id"] == self.cup)
        self.assertEqual((cup["holds"][0]["from"], cup["holds"][0]["to"]), (30, 80))        # in her hand from the grasp to the set-down
        self.assertAlmostEqual(rig.object_at(shot, cup, 100)["pos"][1], 0.75, places=6)   # on the table from frame 80
        self.assertEqual(rig.object_at(shot, cup, 140)["rot"], [0.0, 90.0, 0.0])           # turned by the key
        nothing = c.call("put_down", shot_id=self.sid, cast_id=self.cid, frame=150)
        self.assertTrue(nothing["isError"])
        self.assertIn("pick something up first", nothing["content"][0]["text"])


@unittest.skipUnless(NODE, "node is not installed")
class InterfaceTest(unittest.TestCase):
    """What the browser decides about props that move, offline under node: the words, the timeline's row (geometry, hit
    testing, tooltips), the viewport's actions (which routes they call) and the layout stand-in's addresses."""

    SCRIPT = r"""
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';
const dir = process.env.JS + '/';
const load = (n) => import(pathToFileURL(dir + n).href);
const P = await load('props.js');
const TM = await load('timeline-model.js');
const SL = await load('stage-layout.js');
const { createActions } = await load('viewport-actions.js');

const hold = { cast_id: 'c1', joint: 'r_hand', from: 10, to: 20, offset: [0, 0, 0], rot: [0, 0, 0] };
const open = { cast_id: 'c1', joint: 'l_hand', from: 40, to: null, offset: [0, 0, 0], rot: [0, 0, 0] };
const cup = { id: 'o2', name: 'Cup', shape: 'cylinder', pos: [0, 1, 0], size: [0.1, 0.1, 0.1], color: '#d8d2c4', keys: [{ f: 0, pos: [0, 1, 0], ease: 'ease_in_out' }, { f: 30, pos: [1, 1, 0], rot: [0, 90, 0] }], holds: [hold] };
const counter = { id: 'o1', name: 'Counter', shape: 'box', pos: [0, 0, 0], size: [1, 1, 1] };
const shot = { id: 'sht_1', name: 'S', duration: 60, fps: 24, width: 1920, height: 1080, layers: [], camera: { keys: [] },
  camera3d: { keys: [{ f: 0, pos: [0, 1.4, 6], target: [0, 1, 0], fov: 35, ease: 'linear' }] }, cast: [{ id: 'c1', name: 'Mara', keys: [] }], objects: [counter, cup] };

// 1. The words
{
  assert.equal(P.limbWords('r_hand'), 'right hand'); assert.equal(P.limbWords('l_hand'), 'left hand'); assert.equal(P.limbWords('chest'), 'chest');
  assert.equal(P.holdWords(shot, hold), 'held by Mara (right hand) from 10 to 20');
  assert.equal(P.holdWords(shot, open), 'held by Mara (left hand) from 40 until it is put down');
  assert.equal(P.holdWords({ cast: [] }, hold), 'held by someone (right hand) from 10 to 20');
  assert.equal(P.holdAt(cup, 15), hold); assert.equal(P.holdAt(cup, 21), null); assert.equal(P.holdAt(cup, 9), null);
  assert.equal(P.holdAt({ holds: [open] }, 59), open);
  assert.equal(P.holdAt({ holds: [hold, { ...hold, from: 15, to: 18 }] }, 16).from, 15, 'the latest hold that covers the frame');
  assert.deepEqual(P.heldBy(shot, 'c1', 15).map((x) => x.ob.id), ['o2']); assert.deepEqual(P.heldBy(shot, 'c1', 25), []); assert.deepEqual(P.heldBy(shot, 'zz', 15), []);
  assert.equal(P.movesWords(shot, cup, 15), 'Held by Mara (right hand) from 10 to 20');
  assert.equal(P.movesWords(shot, cup, 25), 'Moves between frame 0 and frame 30 (2 keys)');
  assert.equal(P.movesWords(shot, counter, 5), 'Stands still');
  assert.equal(P.movesWords(shot, { ...counter, holds: [open] }, 5), 'Picked up at frame 40, and stays in the hand');
  assert.equal(P.keyWords(cup.keys[1]), 'frame 30: at 1, 1, 0 m, turned 90°');
  assert.ok(P.isAnimated(cup) && !P.isAnimated(counter));
  assert.deepEqual(P.rowItems(cup).map((x) => [x.kind, x.f]), [['key', 0], ['hold', 10], ['key', 30]]);
}

// 2. The timeline: a row for a block that moves, after the cameras; none for one that stands still
{
  const M = TM.buildModel({ shot, jobs: [], drawings: [], selection: {}, scene: null });
  assert.deepEqual(M.rows.filter((r) => r.type !== 'sound').map((r) => [r.id, r.type]), [['cam2d', 'cam2d'], ['cam3d', 'cam3d'], ['obj:o2', 'object']]);   // (the sound lanes come with every shot)
  const row = M.rows[2];
  assert.equal(row.h, TM.ROW_H.obj); assert.equal(row.object, cup); assert.deepEqual(row.keys.map((k) => k.f), [0, 30]); assert.equal(row.holds.length, 1);
  const geo = new TM.Geo(); geo.duration = 60; geo.ppf = 10; geo.viewW = 800; geo.viewH = 300;
  const y = TM.RULER_H + row.y + row.h / 2;
  let hit = TM.hitTest(M, geo, geo.cx(30), y);
  assert.equal(hit.row, row); assert.equal(hit.diamond.kind, 'objkey'); assert.equal(hit.diamond.f, 30);
  hit = TM.hitTest(M, geo, geo.cx(15), y);
  assert.equal(hit.diamond, undefined); assert.equal(hit.holdBar, hold, 'inside the hold');
  hit = TM.hitTest(M, geo, geo.cx(25), y);
  assert.equal(hit.holdBar, undefined, 'after it is let go');
  const state = { shot, jobs: [], notes: [] };
  const tip = TM.describe(TM.hitTest(M, geo, geo.cx(15), y), M, state);
  assert.match(tip.title, /^Cup · frame 15/); assert.ok(tip.lines.join(' ').includes('Held by Mara (right hand) from 10 to 20'), tip.lines.join('|'));
  const keyTip = TM.describe(TM.hitTest(M, geo, geo.cx(30), y), M, state);
  assert.match(keyTip.title, /^Key of Cup · frame 30/); assert.ok(keyTip.lines[0].includes('turned 90°'));
  assert.ok(TM.describe(TM.hitTest(M, geo, geo.cx(25), y), M, state).lines.join(' ').includes('left out of background pictures'));
  const none = TM.buildModel({ shot: { ...shot, objects: [counter] }, jobs: [], drawings: [], selection: {}, scene: null });
  assert.deepEqual(none.rows.map((r) => r.type).filter((t) => t !== 'sound'), ['cam2d', 'cam3d']);
}

// 3. The viewport's actions call the studio's routes and take its version of the shot afterwards
{
  const calls = [];
  const note = (m) => async (u, b) => { calls.push([m, u, b]); return { f: b?.f, name: 'Cup' }; };
  const ctx = { state: { shot: { ...shot } }, emit() {}, toast() {}, refresh: async (w) => { calls.push(['refresh', w]); }, api: { put: note('PUT'), post: note('POST'), del: note('DELETE'), patch: note('PATCH') } };
  const act = createActions(ctx);
  await act.keyObject('o2', 12, { pos: [1, 2, 3] });
  await act.deleteObjectKey('o2', 12);
  await act.releaseObject('o2', 50);
  await act.deleteHold('o2', 20);
  await act.pickUp('c1', 'o2', 40, 'l');
  await act.pickUp('c1', 'o2', 41);
  await act.putDown('c1', 80, { onto: 'o1' });
  await act.putDown('c1', 90);
  const routes = calls.filter((c) => c[0] !== 'refresh');
  assert.deepEqual(routes, [
    ['PUT', '/api/shots/sht_1/objects/o2/keys', { f: 12, pos: [1, 2, 3] }],
    ['DELETE', '/api/shots/sht_1/objects/o2/keys/12', undefined],
    ['POST', '/api/shots/sht_1/objects/o2/release', { f: 50 }],
    ['DELETE', '/api/shots/sht_1/objects/o2/holds/20', undefined],
    ['POST', '/api/shots/sht_1/cast/c1/pick-up', { object_id: 'o2', f: 40, side: 'l' }],
    ['POST', '/api/shots/sht_1/cast/c1/pick-up', { object_id: 'o2', f: 41 }],
    ['POST', '/api/shots/sht_1/cast/c1/put-down', { f: 80, onto: 'o1' }],
    ['POST', '/api/shots/sht_1/cast/c1/put-down', { f: 90 }],
  ]);
  assert.equal(calls.filter((c) => c[0] === 'refresh' && c[1] === 'shot').length, 8, 'the studio\'s version of the shot is taken after each');
  assert.equal(calls.filter((c) => c[0] === 'refresh' && c[1] === 'scene').length, 8);
}

// 4. The layout stand-in: a picture for the frame when a block moves, and a new one when the hand that holds it moves
{
  const base = { id: 's1', width: 640, height: 360, camera3d: shot.camera3d, objects: [counter], cast: [] };
  assert.ok(SL.layoutUrl(base, 17, [640, 360]).includes('f=0&'), 'still blocks, still camera: one picture');
  assert.ok(SL.layoutUrl({ ...base, objects: [cup] }, 17, [640, 360]).includes('f=17&'), 'a block that moves: one per frame');
  const held = { ...base, objects: [{ ...counter, holds: [hold] }], cast: [{ id: 'c1', keys: [{ f: 0, root: { pos: [0, 0, 0] } }] }] };
  assert.notEqual(SL.layoutHash(held), SL.layoutHash({ ...held, cast: [{ id: 'c1', keys: [{ f: 0, root: { pos: [1, 0, 0] } }] }] }));
  assert.equal(SL.layoutHash(base), SL.layoutHash({ ...base, cast: [{ id: 'c1', keys: [{ f: 0, root: { pos: [1, 0, 0] } }] }] }), 'a pose does not change a set that nothing holds');
}
console.log('ok');
"""

    def test_the_interface_decides_as_it_should(self):
        env = dict(os.environ, JS=str(ROOT / "web" / "js"))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", self.SCRIPT], env=env, capture_output=True, text=True,
                             timeout=120)
        self.assertEqual(run.returncode, 0, (run.stderr or run.stdout)[-1500:])
        self.assertIn("ok", run.stdout)


if __name__ == "__main__":
    unittest.main()
