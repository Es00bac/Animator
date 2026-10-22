"""Per-character mannequins: body.preset / proportions / girth (docs/design.md "Character proportions"). Offline."""

import json
import math
import os
import random
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from animator import guide, guide_mesh, prompts, rig, server
from animator.studio import StudioError

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")


# The rig as it was before body shapes existed (frozen copy of rig.solve and rig.bones at e031541): default bodies must
# keep producing exactly this, bit for bit.
def _legacy_solve(pose, body=None):
    body = body or {}
    h = float(body.get("height_m", 1.7))
    build = float(body.get("build", 1.0))
    root = pose.get("root") or {}
    rpos = root.get("pos") or [0, 0, 0]
    joints = pose.get("joints") or {}
    if body.get("limits", True):
        joints = {n: rig.limit(n, v) for n, v in joints.items()}
    out = {}
    for name, parent, off, _r in rig.JOINTS:
        local = rig.local_rotation(name, joints.get(name)) if name in rig.POSABLE else rig.IDENTITY
        offset = [off[0] * h * build, off[1] * h, off[2] * h]
        if parent is None:
            base = rig._mul(rig._mul(rig.rot_y(root.get("yaw", 0)), rig.rot_x(root.get("pitch", 0))),
                            rig.rot_z(-root.get("roll", 0)))
            out[name] = {"pos": [rpos[0], rpos[1] + 0.53 * h, rpos[2]], "rot": rig._mul(base, local)}
            continue
        p = out[parent]
        delta = rig._apply(p["rot"], offset)
        out[name] = {"pos": [p["pos"][i] + delta[i] for i in range(3)], "rot": rig._mul(p["rot"], local)}
    return out


def _legacy_bones(world, body=None):
    body = body or {}
    h = float(body.get("height_m", 1.7))
    build = float(body.get("build", 1.0))
    hs = float(body.get("head_scale", 1.0))
    out = []
    for name, parent, _off, r in rig.JOINTS:
        if parent is None or r <= 0:
            continue
        out.append({"kind": "bone", "joint": name, "a": world[parent]["pos"], "b": world[name]["pos"],
                    "radius": r * h * build, "side": rig.side_of(name)})
    head = world["head"]
    lift = (hs - 1.0) * 0.075 * h
    c = rig._apply(head["rot"], [0.0 * h, 0.055 * h + lift, 0.008 * h])
    out.append({"kind": "head", "joint": "head", "center": [head["pos"][i] + c[i] for i in range(3)], "rot": head["rot"],
                "radii": [r * h * hs for r in (0.062, 0.075, 0.068)], "side": "center",
                "facing": rig._apply(head["rot"], [0, 0, 1]), "up": rig._apply(head["rot"], [0, 1, 0])})
    return out


def _poses(n=6, seed=1):
    rnd = random.Random(seed)
    out = [rig.blank_pose()]
    for name in ("stand", "crouch", "superhero_landing", "wave_right", "tuck"):
        p = rig.preset(name)
        out.append({"root": {"pos": [0.4, p["root_dy"], -1.0], "yaw": 35, "pitch": 7, "roll": -4}, "joints": p["joints"]})
    for _ in range(n):
        out.append({"root": {"pos": [rnd.uniform(-2, 2), rnd.uniform(0, 1), rnd.uniform(-2, 2)],
                             "yaw": rnd.uniform(-180, 180)},
                    "joints": {j: [rnd.uniform(-120, 120) for _ in range(3)] for j in rig.POSABLE}})
    return out


def _random_body(rnd):
    return {"height_m": rnd.uniform(0.4, 2.2), "build": rnd.uniform(0.8, 1.2), "head_scale": rnd.uniform(0.8, 1.4),
            "proportions": {k: rnd.uniform(0.15, 2.0) for k in rig.LENGTH_KEYS},
            "girth": {"torso": [rnd.uniform(0.6, 2.8) for _ in range(4)], "arm": rnd.uniform(0.5, 2.0),
                      "leg": rnd.uniform(0.5, 2.0), "foot": rnd.uniform(0.5, 2.0), "depth": rnd.uniform(0.8, 1.8),
                      "head_radii": [rnd.uniform(0.7, 2.5) for _ in range(3)]}}


SHAPED = [{"height_m": 0.9, "preset": "penguin"}, {"height_m": 0.55, "preset": "duck"}, {"height_m": 1.1, "preset": "chibi"},
          {"height_m": 0.9, "preset": "penguin", "proportions": {"thigh": 0.15, "shin": 0.15}, "girth": {"foot": 2.2}}]


class DefaultBodyTest(unittest.TestCase):
    BODIES = [None, {}, {"height_m": 1.7, "head_scale": 1.0, "build": 1.0}, {"height_m": 1.45, "head_scale": 1.35, "build": 0.9},
              {"height_m": 2.1, "build": 1.2, "head_scale": 0.85, "limits": False},
              {"height_m": 1.6, "proportions": {k: 1 for k in rig.LENGTH_KEYS}, "girth": {"torso": 1, "head_radii": [1, 1, 1]}}]

    def test_solve_and_bones_are_bit_identical_to_the_human_rig(self):
        for body in self.BODIES:
            for pose in _poses():
                new, old = rig.solve(pose, body), _legacy_solve(pose, body)
                self.assertEqual(new, old)
                self.assertEqual(rig.bones(new, body), _legacy_bones(old, body))

    def test_shape_of_the_default_body(self):
        s = rig.body_shape({"height_m": 1.6})
        self.assertTrue(s["default"])
        self.assertEqual((s["h"], s["pelvis"]), (1.6, rig.PELVIS_HEIGHT))
        self.assertEqual(rig.leg_scale({"height_m": 1.6}), 1.0)
        p = rig.preset("crouch")
        self.assertEqual(rig.stand_y(p["joints"], {"height_m": 1.6}, p["root_dy"]), p["root_dy"] * 1.6)
        self.assertEqual(rig.describe_body({"height_m": 1.6}), "")


class ShapedBodyTest(unittest.TestCase):
    def _check_rest(self, body):
        shape = rig.body_shape(body)
        h = shape["h"]
        world = rig.solve(rig.blank_pose(), body)
        # The feet stand on the floor exactly as the human's do: the lowest point of the legs at rest is -0.015 h for every
        # body (bone radius without build, which only widens).
        legs = [b for b in rig.bones(world, body) if b["joint"][2:] in ("knee", "ankle", "toe")]
        low = min(min(b["a"][1], b["b"][1]) - b["radius"] / shape["build"] for b in legs)
        self.assertAlmostEqual(low, rig.REST_LOWEST * h, places=9, msg=body)
        self.assertAlmostEqual(rig.REST_LOWEST, -0.015, places=12)
        self.assertAlmostEqual(world["l_toe"]["pos"][1], world["r_toe"]["pos"][1], places=12)
        # height_m stays the standing height (the head's top) whatever the proportions.
        head = next(b for b in rig.bones(world, {**body, "head_scale": 1.0}) if b["kind"] == "head")
        self.assertAlmostEqual(head["center"][1] + head["radii"][1], rig.STAND_TOP * body.get("height_m", 1.7), places=9)

    def test_presets_stand_on_the_floor(self):
        for body in SHAPED:
            self._check_rest(body)
            self.assertFalse(rig.body_shape(body)["default"])

    def test_random_proportions_stand_on_the_floor(self):
        rnd = random.Random(7)
        for _ in range(40):
            self._check_rest(_random_body(rnd))

    def test_presets_read_as_their_characters(self):
        pen = rig.body_shape({"height_m": 1.0, "preset": "penguin"})
        world = rig.solve(rig.blank_pose(), {"height_m": 1.0, "preset": "penguin"})
        legs = world["l_hip"]["pos"][1] - world["l_ankle"]["pos"][1]
        self.assertLess(legs, 0.2)                                        # stubby legs: the human's are 0.455
        head = next(b for b in rig.bones(world, {"height_m": 1.0, "preset": "penguin"}) if b["kind"] == "head")
        self.assertGreater(2 * head["radii"][1], 0.3)                     # a huge head
        self.assertFalse(pen["ears"])
        # Arms hang outside the belly, not inside it.
        belly = guide_mesh.SEGMENTS["chest"][0][0] * pen["h"] * max(pen["girth"]["torso"])
        self.assertGreater(world["l_shoulder"]["pos"][0] - 0.036 * pen["h"] * pen["girth"]["arm"], 0.85 * belly)
        explicit = rig.body_shape({"preset": "penguin", "proportions": {"thigh": 0.5}, "girth": {"arm": 2}})
        self.assertEqual((explicit["length"]["thigh"], explicit["length"]["shin"], explicit["girth"]["arm"]), (0.5, 0.3, 2.0))
        self.assertIn("penguin", rig.describe_body({"preset": "penguin"}))

    def test_walk_keeps_short_legs_planted(self):
        from animator import gait
        for body in SHAPED:
            for run in (False, True):
                keys = rig.walk_keys(0, 72, [0, -1], [0.8, 0], body=body, run=run)    # a pace these legs can keep
                self.assertGreater(len(keys), 4)
                lows = [rig.lowest_point(rig.evaluate(keys, f), body) for f in range(73)]
                self.assertGreater(min(lows), -0.005)                  # never through the floor
                if gait.plan(0, 72, [0, -1], [0.8, 0], body, run=run)["gait"] == "walk":
                    self.assertLess(max(lows), 0.005)                  # a walk always stands on a foot
                mine = gait.plan(0, 72, [0, -1], [0.8, 0], body, run=run)["steps"]
                human = gait.plan(0, 72, [0, -1], [0.8, 0], {"height_m": rig.body_shape(body)["h"]}, run=run)["steps"]
                self.assertGreaterEqual(mine, human)                   # shorter legs take more, shorter steps
            # Far too fast for these legs: the walk becomes a run, says why, and still never sinks into the floor.
            p = gait.plan(0, 36, [0, -2], [1.5, 1], body)
            self.assertEqual(p["gait"], "run")
            self.assertIn("too fast", p["note"])
            keys = rig.walk_keys(0, 36, [0, -2], [1.5, 1], body=body)
            self.assertGreater(min(rig.lowest_point(rig.evaluate(keys, f), body) for f in range(37)), -0.005)

    def test_jump_crouch_and_landing_touch_the_floor(self):
        for body in SHAPED:
            h = rig.body_shape(body)["h"]
            human = {"height_m": h}
            keys = rig.jump_keys(0, 30, [0, 0], [2, 0], 1.0, 0, body["height_m"], body=body)
            same = rig.jump_keys(0, 30, [0, 0], [2, 0], 1.0, 0, h)   # the human of the same skeleton scale
            for k, ref in ((keys[0], same[0]), (keys[1], same[1]), (keys[-1], same[-1])):
                self.assertAlmostEqual(rig.lowest_point(k, body), rig.lowest_point(ref, human), places=6)
                self.assertLess(rig.lowest_point(k, body), 0.03 * h)
            apex = max(keys, key=lambda k: k["root"]["pos"][1])
            self.assertGreater(rig.lowest_point(apex, body), 0.5)

    def test_flat_feet_and_reach_on_short_legs(self):
        body = {"height_m": 0.9, "preset": "penguin"}
        pose = {"root": {"pos": [0, 0, 0], "yaw": 0}, "joints": {"l_hip": [30, 0, 0], "l_knee": [50, 0, 0]}}
        ankle = rig.flat_feet(pose, body, ("l",))
        w = rig.solve({**pose, "joints": {**pose["joints"], **ankle}}, body)
        drop = w["l_ankle"]["pos"][1] - w["l_toe"]["pos"][1]
        self.assertAlmostEqual(drop, 0.03 * rig.body_shape(body)["h"] * 1.4, places=3)
        target = [w["l_ankle"]["pos"][0] + 0.015, w["l_ankle"]["pos"][1] + 0.01, w["l_ankle"]["pos"][2] + 0.02]
        leg = rig.reach(pose, body, "l", target, joint="ankle")
        got = rig.solve({**pose, "joints": {**pose["joints"], **leg}}, body)["l_ankle"]["pos"]
        self.assertLess(math.dist(got, target), 0.01)

    def test_guide_mannequin_follows_the_shape(self):
        shot = {"width": 640, "height": 360, "cast": [], "objects": [], "camera3d": {"keys": []}}
        cam = guide._Cam(rig.camera_at(shot, 0), 640, 360)
        human = guide_mesh.Figure({"body": {"height_m": 1.0}, "keys": []}, 0, cam)
        for body in SHAPED[:2]:
            fig = guide_mesh.Figure({"body": body, "keys": []}, 0, cam)
            ys = fig.verts[..., 1]
            self.assertLess(abs(float(ys.min()) / rig.body_shape(body)["h"] - float(human.verts[..., 1].min())), 0.02)
            width = float(np.ptp(fig.verts[..., 0])) / body["height_m"]
            self.assertGreater(width, 1.4 * float(np.ptp(human.verts[..., 0])))   # much rounder than the human
        img = guide.render_pose_guide({**shot, "cast": [{"id": "p", "body": SHAPED[0], "markers": [],
                                                         "keys": [{"f": 0, "root": {"pos": [0, 0, 0]}}]}]}, 0, (320, 180))
        self.assertEqual(img.size, (320, 180))


class BodyApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = server.build(self.tmp.name, start_engine=False)

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_cast_and_update_shaped_bodies(self):
        s = self.s
        pengu = s.create_asset("character", "Cyber Pengu", "a chibi penguin", body={"height_m": 0.9, "preset": "penguin"})
        self.assertEqual(pengu["body"], {"height_m": 0.9, "head_scale": 1.0, "build": 1.0, "preset": "penguin"})
        p = s.create_project("P")
        shot = s.create_shot(p["id"], "S", "Pengu waddles")
        m = s.add_cast(shot["id"], pengu["id"], preset="crouch")
        key = m["keys"][0]
        crouch = rig.preset("crouch")
        h = rig.body_shape(m["body"])["h"]
        ref = {"root": {"pos": [0, crouch["root_dy"] * h, 0], "yaw": 0}, "joints": crouch["joints"]}
        self.assertAlmostEqual(rig.lowest_point(key, m["body"]), rig.lowest_point(ref, {"height_m": h}), places=6)
        m = s.update_cast(shot["id"], m["id"], {"body": {"girth": {"head_radii": [2.5, 2.2, 2.4]}}})
        self.assertEqual(m["body"]["girth"], {"head_radii": [2.5, 2.2, 2.4]})
        self.assertEqual(m["body"]["preset"], "penguin")
        m = s.update_cast(shot["id"], m["id"], {"body": {"preset": None, "girth": None}})
        self.assertNotIn("preset", m["body"])
        self.assertTrue(rig.body_shape(m["body"])["default"])
        s.walk(shot["id"], m["id"], 0, 24, [1, 0])
        for bad in ({"preset": "giraffe"}, {"proportions": {"tail": 2}}, {"girth": {"head_radii": [1, 2]}}, {"wings": 2}):
            with self.assertRaises(StudioError):
                s.update_cast(shot["id"], m["id"], {"body": bad})
            with self.assertRaises(StudioError):
                s.update_asset(pengu["id"], {"body": bad})

    def test_mannequin_preview_shows_unsaved_body_and_markers(self):
        s = self.s
        bob = s.create_asset("character", "Bob", "a courier")
        mark = [{"name": "implant", "joint": "head", "at": [0, 0.12, 0.13], "size": 0.04, "color": "#00ff00"}]
        plain = s.mannequin_preview(bob["id"], "front", size=(120, 160))
        marked = s.mannequin_preview(bob["id"], "front", size=(120, 160), markers=mark)
        self.assertNotEqual(plain.tobytes(), marked.tobytes())
        self.assertEqual(s.mannequin_preview(bob["id"], "front", size=(120, 160), markers=[]).tobytes(), plain.tobytes())
        chibi = s.mannequin_preview(bob["id"], "front", size=(120, 160), body={"preset": "chibi"})
        self.assertNotEqual(chibi.tobytes(), plain.tobytes())
        # a huge head backs the camera off instead of running off the top of the picture
        for view in ("front", "side"):
            for head_scale in (1.0, 1.2, 1.5, 2.2, 3.0):
                big = np.asarray(s.mannequin_preview(bob["id"], view, size=(240, 320), body={"preset": "chibi", "head_scale": head_scale}).convert("RGB"))
                self.assertGreater(int(big[:3].min()), 200, (view, head_scale))        # the top rows are still background (no head cut off)
                self.assertGreater(int(big[:200, :3].min()), 200, (view, head_scale))  # and so are the upper side columns (no floor there)
        with self.assertRaises(StudioError):
            s.mannequin_preview(bob["id"], "front", size=(120, 160), markers=[{"name": "tail", "joint": "tail"}])
        saved = s.asset(bob["id"])
        self.assertFalse(saved.get("markers"))                       # previews never store anything
        self.assertNotIn("preset", saved["body"])
        s.update_asset(bob["id"], {"markers": mark})
        self.assertEqual(s.mannequin_preview(bob["id"], "front", size=(120, 160)).tobytes(), marked.tobytes())
        png = server._mannequin(s, {"id": bob["id"]}, {"w": "96", "markers": json.dumps([])}, {}, "user")
        self.assertTrue(png.data.startswith(b"\x89PNG"))             # the route reads ?markers= and ?body=
        png2 = server._mannequin(s, {"id": bob["id"]}, {"w": "96", "body": json.dumps({"preset": "duck"})}, {}, "user")
        self.assertNotEqual(png.data, png2.data)

    def test_rig_endpoint_and_prompt(self):
        r = server._rig(self.s, {}, {}, {}, "user")
        self.assertEqual(set(r["body_presets"]), {"chibi", "penguin", "duck"})
        self.assertEqual(r["stand_top"], rig.STAND_TOP)
        knee = next(j for j in r["joints"] if j["name"] == "l_knee")
        self.assertEqual((knee["length"], knee["girth"]), (("thigh",) * 3, "leg"))
        asset = {"kind": "character", "name": "Ducke", "description": "a rubber duck", "body": {"height_m": 0.5, "preset": "duck"}}
        text = prompts.reference_view(asset, "front", [], [])
        self.assertIn("stylized proportions", text)
        self.assertIn("do not draw realistic human proportions", text)


@unittest.skipUnless(NODE, "node is not installed")
class BrowserRigParityTest(unittest.TestCase):
    """web/js/rig3d.js solves and draws the same skeleton as animator/rig.py (AGENTS.md: change both together)."""

    SCRIPT = r"""
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const R = await import(pathToFileURL(process.env.RIG3D).href);
const spec = JSON.parse(readFileSync(0, 'utf8'));
const out = spec.cases.map(({ pose, body }) => {
  const world = R.solve(spec.rig, pose, body);
  return { world: Object.fromEntries(Object.entries(world).map(([k, v]) => [k, v.pos])),
           bones: R.bones(spec.rig, world, body).map((b) => (b.kind === 'head' ? { center: b.center, radii: b.radii } : { radius: b.radius })) };
});
process.stdout.write(JSON.stringify(out));
"""

    def test_js_matches_python(self):
        rnd = random.Random(11)
        bodies = [None, {"height_m": 1.5, "head_scale": 1.3, "build": 0.9}] + SHAPED + [_random_body(rnd) for _ in range(6)]
        cases = [{"pose": pose, "body": body} for body in bodies for pose in _poses(3, seed=5)]
        rig_json = json.loads(json.dumps(server._rig(None, {}, {}, {}, "user")))
        env = dict(os.environ, RIG3D=str(ROOT / "web" / "js" / "rig3d.js"))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", self.SCRIPT],
                             input=json.dumps({"rig": rig_json, "cases": cases}), env=env, capture_output=True, text=True,
                             timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr[:500])
        js = json.loads(run.stdout)
        for case, got in zip(cases, js):
            world = rig.solve(case["pose"], case["body"])
            for name, j in world.items():
                for a, b in zip(j["pos"], got["world"][name]):
                    self.assertAlmostEqual(a, b, places=9, msg=(name, case["body"]))
            for b, g in zip(rig.bones(world, case["body"]), got["bones"]):
                if b["kind"] == "head":
                    for a, c in zip(b["center"] + b["radii"], g["center"] + g["radii"]):
                        self.assertAlmostEqual(a, c, places=9)
                else:
                    self.assertAlmostEqual(b["radius"], g["radius"], places=12)


if __name__ == "__main__":
    unittest.main()
