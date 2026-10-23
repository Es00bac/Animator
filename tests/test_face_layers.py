"""Face layers (docs/design.md "Face layers"): a talking or emoting character is a held body and head with mouth and eyes drawings on cels of
their own, each a region edit of the head drawing it sits on. The region of a face part and where the face points (rig.face_view and its
browser twin in rig3d.js), where a part is shown (compose.face_stand, compositor-plate.js faceStand), which frames need a drawing
(qa.needed_frames, faces.needed), a mouth shape drawn once and shown again (reuse), what a mouth or eyes job is given and what comes back
of it, and how the cels stack. Offline: the queue is paused or runs the fake Codex, no model turn ever starts."""

import io
import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_engine import FAKE, drain  # noqa: E402
from test_mcp import StudioCase  # noqa: E402

from animator import compose, faces, imaging, qa, regions, rig, sees, server, timing  # noqa: E402
from animator.studio import StudioError  # noqa: E402

NODE = shutil.which("node")
STAND = rig.preset("stand")["joints"]
VIEWS = ("front", "side", "back", "three_quarter_bust")
LIP = ["closed"] * 3 + ["wide"] * 3 + ["round"] * 3 + ["wide"] * 3 + ["closed"] * 3 + ["wide"] * 3 + ["small"] * 6


def png(color=(180, 120, 90), size=(64, 96)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", size, color + (255,)).save(buf, "PNG")
    return buf.getvalue()


def mask(img, color, tol=3):
    """The pixels of an RGB image that are (nearly) a colour."""
    a = np.asarray(img.convert("RGB"), int)
    return (abs(a[..., 0] - color[0]) <= tol) & (abs(a[..., 1] - color[1]) <= tol) & (abs(a[..., 2] - color[2]) <= tol)


def member_of(yaw=0.0, head=(0, 0, 0), neck=(0, 0, 0), x=0.0, z=0.0, body=None, keys=None):
    joints = {**STAND, "head": list(head), "neck": list(neck)}
    return {"id": "c1", "name": "Mara", "body": body or {"height_m": 1.7}, "layer_id": "l1",
            "keys": keys or [{"f": 0, "root": {"pos": [x, 0, z], "yaw": yaw}, "joints": joints, "ease": "linear"}]}


def shot_of(*cast, camera=None, duration=48):
    return {"id": "s", "width": 1920, "height": 1080, "duration": duration, "fps": 24, "cast": list(cast), "layers": [],
            "objects": [], "audio": [],
            "camera3d": {"keys": camera or [{"f": 0, "pos": [0, 1.4, 6.0], "target": [0, 1.0, 0], "fov": 35, "ease": "linear"}]}}


def unit_point(m, f, x, y, shot=None):
    """Where the point (x, y) of the head's unit-sphere face coordinates (x across, y up, on the surface of the head) is on the
    screen at frame f."""
    shot = shot or shot_of(m)
    (cx, cy, cz), (rx, ry, rz) = rig.head_local(rig.body_shape(m.get("body")))
    world = rig.solve(rig.evaluate(m["keys"], f), m.get("body"))
    R, hp = world["head"]["rot"], world["head"]["pos"]
    d = rig._apply(R, [cx + rx * x, cy + ry * y, cz + rz * math.sqrt(max(0.05, 1 - x * x - y * y))])
    p = rig.project(rig.camera_at(shot, f), [hp[i] + d[i] for i in range(3)], 1920, 1080)
    return p[0], p[1]


def inside(poly, p) -> bool:
    """Whether the point p is inside the polygon (ray casting)."""
    x, y, hit = p[0], p[1], False
    for (x0, y0), (x1, y1) in zip(poly, poly[1:] + poly[:1]):
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            hit = not hit
    return hit


class FaceFrameTest(unittest.TestCase):
    """rig.face_view: where the region of a face part is on the screen and how far the face is turned."""

    def view(self, m, part="mouth", f=0, shot=None):
        return rig.face_at(shot or shot_of(m), m, part, f, 1920, 1080)

    def test_the_regions_sit_where_the_mannequin_has_the_face_and_are_generous_about_it(self):
        m = member_of()
        eyes, mouth = self.view(m, "eyes"), self.view(m, "mouth")
        (ex0, ey0, ex1, ey1), (mx0, my0, mx1, my1) = eyes["box"], mouth["box"]
        self.assertAlmostEqual((ex0 + ex1) / 2, 960, delta=0.5)               # on the head's middle line, facing us
        self.assertAlmostEqual((mx0 + mx1) / 2, 960, delta=0.5)
        self.assertLess((ey0 + ey1) / 2, (my0 + my1) / 2)                      # the eyes above the mouth
        self.assertGreater(((my0 + my1) - (ey0 + ey1)) / 2, 15)
        self.assertGreater(ex1 - ex0, 1.5 * (mx1 - mx0))                       # the eyes and brows are wider than the mouth
        self.assertLess(abs(eyes["yaw"]), 0.01)
        self.assertGreater(eyes["seen"], 0.99)
        self.assertEqual((len(eyes["region"]), len(mouth["region"])), (4 * rig.FACE_EDGE, rig.FACE_ARC))
        self.assertEqual(eyes["box"], [min(p[0] for p in eyes["region"]), min(p[1] for p in eyes["region"]),
                                       max(p[0] for p in eyes["region"]), max(p[1] for p in eyes["region"])])
        for yaw in (0, 25):                                                    # the mannequin's own features are well inside, turned or not
            m = member_of(head=(0, yaw, 0))
            eyes, mouth = self.view(m, "eyes")["region"], self.view(m, "mouth")["region"]
            for x, y in ((-0.33, 0.14), (0.33, 0.14), (-0.33, 0.28), (0.33, 0.28), (-0.33, -0.3), (0.33, -0.3), (-0.55, 0.14), (0.55, 0.14)):   # (the eyes, and the brows, and below them)
                self.assertTrue(inside(eyes, unit_point(m, 0, x, y)), (yaw, x, y))
            for x, y in ((0, -0.47), (-0.3, -0.47), (0.3, -0.47), (0, -0.4), (0, -0.62)):                          # (the resting mouth, the widest, a shape's height)
                self.assertTrue(inside(mouth, unit_point(m, 0, x, y)), (yaw, x, y))
            self.assertFalse(inside(mouth, unit_point(m, 0, 0, -0.9)))         # (not the chin, nor the nose)
            self.assertFalse(inside(mouth, unit_point(m, 0, 0, -0.1)))
            self.assertFalse(inside(eyes, unit_point(m, 0, 0, -0.6)))
        x0, y0, x1, y1 = rig.FACE_SPEC["mouth"]
        self.assertAlmostEqual((x1 - x0) / 0.48, 1.5, delta=0.01)             # 1.5 times the width of the mannequin's resting mouth

    def test_the_region_follows_the_head(self):
        a = self.view(member_of())["box"]
        shifted = self.view(member_of(x=1.0))["box"]
        self.assertGreater(shifted[0] - a[0], 250)                             # a meter right: a long way right on screen
        nearer = self.view(member_of(z=2.0))["box"]
        self.assertAlmostEqual((nearer[2] - nearer[0]) / (a[2] - a[0]), 6.0 / 4.0, delta=0.03)   # (as large as the distance says)
        turned, frontal = self.view(member_of(head=(0, 40, 0)))["region"], self.view(member_of())["region"]
        self.assertGreater(max(p[0] for p in turned) - max(p[0] for p in frontal), 8)      # the face moved with the head (its far edge, the near one stays)...
        self.assertLess(abs(min(p[0] for p in turned) - min(p[0] for p in frontal)), 8)    # ...and the region still reaches the head's center line
        self.assertIsNone(self.view(member_of(), shot=shot_of(member_of(), camera=[{"f": 0, "pos": [0, 1.4, -6.0], "target": [0, 1.0, -12], "fov": 35, "ease": "linear"}])))

    def test_a_turned_head_has_its_regions_reach_toward_the_center_line(self):
        """The image model draws a turned face less turned than the mannequin's (Mara's mouth, 15 degrees: 24 and 62 pixels of 66), so the
        region is also where the mannequin's would be if the face looked at the lens (rig.FACE_FLAT): the hull of the two."""
        self.assertEqual(len(self.view(member_of(), "mouth")["region"]), rig.FACE_ARC)    # (a head that faces the lens: the outline as it is)
        m = member_of(head=(0, 15, 0))
        shot = shot_of(m)
        world = rig.solve(rig.evaluate(m["keys"], 0), m["body"])
        for part in rig.FACE_PARTS:
            g = rig.face_geometry(world, m["body"], part)
            cam = rig.camera_at(shot, 0)
            (cx, _cy, _z), (mx, my, _z2) = rig.project(cam, g["center"], 1920, 1080), rig.project(cam, g["mid"], 1920, 1080)
            self.assertGreater(abs(cx - mx), 5, part)                                       # (the mannequin's face is off the head's center line)
            plain = [rig.project(cam, p, 1920, 1080) for p in g["outline"]]                 # (the outline on the mannequin's face)
            region = self.view(m, part)["region"]
            xs, ps = [p[0] for p in region], [p[0] for p in plain]
            self.assertAlmostEqual((max(xs) - min(xs)) - (max(ps) - min(ps)), abs(cx - mx), delta=1.0, msg=part)   # wider by the way to the center line (all of it)
            self.assertTrue(min(xs) <= min(ps) + 0.5 and max(xs) >= max(ps) - 0.5, part)    # (it includes the outline on the mannequin's face)
            self.assertTrue(min(xs) <= cx + 0.5 and max(xs) >= cx - 0.5, part)              # and reaches the center line
            self.assertTrue(inside(region, (cx, my)), part)                                  # the center line at the region's height is in it
            self.assertTrue(inside(region, (mx, my)), part)                                  # and so is where the mannequin's face is

    def test_where_the_face_points_and_when_it_is_hidden(self):
        turned = self.view(member_of(head=(0, 10, 0)))
        self.assertAlmostEqual(turned["yaw"], 10.0, delta=0.05)
        nod = self.view(member_of(head=(20, 0, 0)))
        self.assertAlmostEqual(nod["pitch"] - self.view(member_of())["pitch"], -20.0, delta=0.3)   # nodding forward looks down
        back = self.view(member_of(yaw=180))
        self.assertLess(back["seen"], rig.FACE_SEEN)
        self.assertFalse(faces.visible(shot_of(), back))
        self.assertTrue(faces.visible(shot_of(), self.view(member_of(head=(0, 30, 0), neck=(0, 20, 0)))))   # 50 degrees: still seen

    def test_a_head_drawing_stands_for_a_small_turn_only(self):
        a = {"yaw": 0.0, "pitch": 0.0}
        self.assertFalse(rig.face_turned(a, {"yaw": rig.FACE_YAW - 0.5, "pitch": 0.0}))
        self.assertTrue(rig.face_turned(a, {"yaw": rig.FACE_YAW + 0.5, "pitch": 0.0}))
        self.assertTrue(rig.face_turned(a, {"yaw": 0.0, "pitch": -rig.FACE_PITCH - 0.5}))
        self.assertFalse(rig.face_turned({"yaw": 179.0, "pitch": 0.0}, {"yaw": -179.0, "pitch": 0.0}))   # across the +-180 seam


@unittest.skipUnless(NODE, "node is not installed")
class FaceParityTest(unittest.TestCase):
    """web/js/rig3d.js faceAt and compositor-plate.js faceStand do what rig.face_at and compose.face_stand do (AGENTS.md: both sides
    together), for random heads, bodies, cameras, base layers (carry, cycle, hidden) and frames."""

    SCRIPT = r"""
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const R = await import(pathToFileURL(process.env.RIG3D).href);
const P = await import(pathToFileURL(process.env.PLATE).href);
const spec = JSON.parse(readFileSync(0, 'utf8'));
await R.loadRig({ get: async () => spec.rig });
const out = [];
for (const c of spec.cases) {
  const shot = c.shot, member = shot.cast[0], rig = R.rigDef();
  const row = { views: {}, stands: [] };
  for (const f of c.frames) row.views[f] = R.faceAt(rig, shot, member, f, shot.width, shot.height);
  for (const g of c.glue) {   // a part cut from the base drawing that shows: where it goes, the head drawing it is on and the layer it is cut to
    const got = P.faceStand(rig, shot, member, g.base, g.bframes, g.on, g.f, shot.width, shot.height, g.animatic);
    row.stands.push(got && { hf: got.hf, matrix: got.matrix, clip: got.clip ? got.clip.id : null });
  }
  out.push(row);
}
process.stdout.write(JSON.stringify(out));
"""

    def cases(self):
        rnd = random.Random(7)
        cases = []
        for i in range(14):
            body = rnd.choice([{"height_m": 1.7}, {"height_m": 0.9, "preset": "penguin"}, {"height_m": 1.2, "preset": "chibi"},
                               {"height_m": 1.5, "head_scale": 1.3}])
            keys = []
            for f in (0, 12, 24, 40):
                keys.append({"f": f, "root": {"pos": [rnd.uniform(-2, 2), 0, rnd.uniform(-2, 2)], "yaw": rnd.uniform(-70, 70),
                                              "pitch": rnd.choice([0, 0, 12]), "roll": rnd.choice([0, 0, -8])},
                             "joints": {**STAND, "neck": [rnd.uniform(-25, 25), rnd.uniform(-30, 30), rnd.uniform(-15, 15)],
                                        "head": [rnd.uniform(-20, 20), rnd.uniform(-25, 25), rnd.uniform(-20, 20)]},
                             "ease": rnd.choice(["linear", "ease_in_out"])})
            m = member_of(body=body, keys=keys)
            cam = [{"f": 0, "pos": [rnd.uniform(-1, 1), rnd.uniform(0.6, 2.2), rnd.uniform(3, 8)], "target": [0, 1.0, 0],
                    "fov": rnd.uniform(25, 60), "roll": rnd.choice([0, 0, 9]), "ease": "linear"},
                   {"f": 40, "pos": [rnd.uniform(-3, 3), rnd.uniform(0.6, 2.2), rnd.uniform(3, 8)], "target": [0, 1.2, 0],
                    "fov": rnd.uniform(25, 60), "roll": 0, "ease": "linear"}]
            frames = [0, 5, 12.5, 24, 33, 40]
            glue = []
            for _ in range(24):
                bframes = sorted(rnd.sample(range(0, 40), rnd.randrange(0, 5)))
                base = None if rnd.random() < 0.1 else {
                    "id": "b", "kind": "cel", "cast_id": "c1", "part": rnd.choice(["head", None]), "carry": rnd.random() < 0.5,
                    "visible": rnd.random() < 0.85, "cycle": rnd.choice([None, None, {"start": 2, "end": 10, "until": 30}])}
                f = rnd.choice(frames)
                shows = None if not bframes else timing.exposure(bframes, f, (base or {}).get("cycle"))
                on = rnd.choice([None, shows, shows, shows] + bframes)         # (mostly the drawing that shows: the part is cut from it)
                glue.append({"part": rnd.choice(rig.FACE_PARTS), "base": base, "bframes": bframes, "on": on, "f": f,
                             "animatic": rnd.random() < 0.5})
            cases.append({"shot": shot_of(m, camera=cam, duration=60), "frames": frames, "glue": glue})
        return cases

    def run_node(self, spec):
        env = dict(os.environ, RIG3D=str(ROOT / "web" / "js" / "rig3d.js"), PLATE=str(ROOT / "web" / "js" / "compositor-plate.js"))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", self.SCRIPT], input=json.dumps(spec), env=env,
                             capture_output=True, text=True, timeout=240)
        self.assertEqual(run.returncode, 0, run.stderr[:800])
        return json.loads(run.stdout)

    def test_the_browser_decides_where_a_face_part_goes_as_python_does(self):
        cases = self.cases()
        got = self.run_node({"rig": json.loads(json.dumps(server._rig(None, {}, {}, {}, "user"))), "cases": cases})
        seen, stands, carried, hidden = 0, 0, 0, 0
        for case, row in zip(cases, got):
            shot = case["shot"]
            m = shot["cast"][0]
            for f in case["frames"]:
                want, have = rig.face_at(shot, m, "mouth", f, shot["width"], shot["height"]), row["views"][str(f)]
                self.assertEqual(want is None, have is None, f)
                if want is None:
                    continue
                seen += 1
                for k in ("yaw", "pitch", "seen"):
                    self.assertAlmostEqual(want[k], have[k], places=7, msg=(f, k))
            for g, have in zip(case["glue"], row["stands"]):
                layer = {"id": "p", "part": g["part"], "cast_id": m["id"]}
                want = compose.face_stand(shot, m, layer, g["base"], g["bframes"], g["on"], g["f"], g["animatic"])
                self.assertEqual(want is None, have is None, g)
                if want is None:
                    hidden += 1
                    continue
                stands += 1
                self.assertEqual(want[0], have["hf"], g)                                   # the base drawing that shows
                self.assertEqual((want[2] or {}).get("id"), have["clip"], g)               # the layer the part is cut to
                matrix = have["matrix"] or [1, 0, 0, 1, 0, 0]                              # (none: the identity)
                carried += have["matrix"] is not None
                a, b, c, d, e, f_ = matrix                                                 # a canvas affine: x' = a x + c y + e, y' = b x + d y + f
                for x, y in zip((a, b, c, d, e, f_), (want[1][0][0], want[1][1][0], want[1][0][1], want[1][1][1], want[1][0][2], want[1][1][2])):
                    self.assertAlmostEqual(x, y, places=6, msg=g)
        self.assertGreater(seen, 60)
        self.assertGreater(stands, 40)
        self.assertGreater(hidden, 20)
        self.assertGreater(carried, 5)                                                     # (some part was carried with its head drawing)
        self.assertGreater(len({(g["base"] or {}).get("carry") for c in cases for g in c["glue"]}), 1)


class FaceCase(unittest.TestCase):
    """Mara in a two second shot (48 frames), her body split into body, head, eyes and mouth cels, an approved head drawing at
    frame 0: a picture of 300 x 300 pixels placed in the window [800, 250, 300, 300] of the frame, so that a pixel of it is a pixel
    of the frame. The queue is paused."""

    HEAD = [800, 250, 300, 300]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = s = server.build(self.tmp.name, start_engine=False)
        s.update_settings({"queue_paused": True, "require_previs": False})
        self.mara = s.create_asset("character", "Mara", "courier with a green scarf")
        for v in VIEWS:
            s.import_view(self.mara["id"], v, png())
        self.project = s.create_project("Pilot")
        self.shot = s.create_shot(self.project["id"], "Talk", "Mara talks", seconds=2)
        self.cast = s.add_cast(self.shot["id"], self.mara["id"])
        self.sid, self.cid, self.body = self.shot["id"], self.cast["id"], self.cast["layer_id"]
        self.head = s.add_part_layer(self.sid, self.cid, "head")["id"]
        self.eyes = s.add_part_layer(self.sid, self.cid, "eyes")["id"]
        self.mouth = s.add_part_layer(self.sid, self.cid, "mouth")["id"]
        self.draw(self.head, 0, (200, 160, 120), self.HEAD, size=(300, 300))

    def tearDown(self):
        self.s.engine.stop()
        self.tmp.cleanup()

    def draw(self, layer_id, f, color=(90, 90, 120), placement=None, face=None, size=(64, 96)):
        """An approved drawing of a layer, as if it had been drawn and approved."""
        s = self.s
        shot = s.shot(self.sid)
        d = s._new_drawing(shot, s._layer(shot, layer_id), f, "key")
        d.update({"blob": s.store.put_blob(png(color, size)), "status": "approved", "placement": placement or [900, 300, 120, 120]})
        if face:
            d.update({"face": face, "made_for": f})
        s.store.put("drawings", d)
        return d

    def part(self, layer_id, f, on=0, color=(230, 230, 30), box=(120, 200, 180, 240), placement=None, face=None):
        """An approved mouth or eyes drawing cut from the head drawing of frame `on`: a picture as large as that drawing's, in its pixels,
        transparent but for the box [x0, y0, x1, y1] of it, with that drawing's placement."""
        s = self.s
        head = self.drawings(self.head)[on]
        with Image.open(s.store.blob_path(head["blob"])) as im:
            size = im.size
        img = Image.new("RGBA", size, (0, 0, 0, 0))
        img.paste(Image.new("RGBA", (box[2] - box[0], box[3] - box[1]), color + (255,)), (box[0], box[1]))
        shot = s.shot(self.sid)
        d = s._new_drawing(shot, s._layer(shot, layer_id), f, "key")
        d.update({"blob": s.store.put_blob_image(img), "status": "approved", "placement": list(placement or head["placement"]),
                  "face": face or self.face("mouth" if layer_id == self.mouth else "eyes", f, on=on), "made_for": f})
        s.store.put("drawings", d)
        return d

    def say(self, start=6, frames=LIP, seconds=1.0):
        """Mara speaks: a dialogue cue with an approved take and its lip sync, stored on the shot."""
        raw = self.s.store.get("shots", self.sid)
        raw["audio"] = [{"id": "cue1", "kind": "dialog", "start": start, "cast_id": self.cid, "text": "Hello there",
                         "take": {"seconds": seconds, "job": "j"}, "lipsync": {"fps": 24, "frames": list(frames)}}]
        self.s.store.put("shots", raw)

    def pose(self, f, **kw):
        return self.s.set_pose_key(self.sid, self.cid, f, joints=kw.pop("joints", None), **kw)

    def view(self):
        shot = self.s.shot(self.sid)
        return shot, shot["cast"][0]

    def layer(self, layer_id):
        return next(l for l in self.s.shot(self.sid)["layers"] if l["id"] == layer_id)

    def needed(self, layer_id, **kw):
        shot, member = self.view()
        return qa.needed_frames(self.s.store, shot, self.layer(layer_id), member, **kw)

    def finish(self, job_id, color=(200, 100, 100)):
        """Draw and approve a job without a model: its frozen words and pictures, a plain result."""
        s = self.s
        job = s._get("jobs", job_id)
        job["frozen"] = s.freeze(job)
        job["result"] = {"blob": s.store.put_blob(png(color, (96, 64)))}
        s.set_job(job, "review", "test", "ready")
        s.approve(job_id, by="user")
        return s._get("jobs", job_id)

    def drawings(self, layer_id):
        return {d["frame"]: d for d in self.s.drawings(self.sid, layer_id)}

    def under(self, f):
        """The frame of the head drawing that shows at frame f."""
        return timing.exposure(sorted(self.drawings(self.head)), f, None)

    def face(self, part, f, on=None):
        shot, member = self.view()
        return faces.record(shot, member, part, f, faces.step_of(self.layer(self.mouth if part == "mouth" else self.eyes)), on=on)


class NeededFramesTest(FaceCase):
    """qa.needed_frames for the face layers and for the layers under them."""

    def test_the_mouth_asks_where_the_shape_changes(self):
        self.say()
        # twos: closed from 6, wide from 9 (so from the slot at 10), round 12, wide 15 (16), closed 18, wide 21 (22), small 24, rest 30
        self.assertEqual(self.needed(self.mouth), [0, 6, 10, 12, 16, 18, 22, 24, 30])
        self.s.update_layer(self.sid, self.mouth, {"step": 1})                       # on ones every change is its own frame
        self.assertEqual(self.needed(self.mouth), [0, 6, 9, 12, 15, 18, 21, 24, 30])
        self.s.update_layer(self.sid, self.mouth, {"step": 3})                       # on threes only the multiples of three
        self.assertEqual(self.needed(self.mouth), [0, 6, 9, 12, 15, 18, 21, 24, 30])
        self.s.clear_drawings(self.sid, self.mouth)
        self.assertEqual(self.needed(self.mouth, extra=[0, 6, 12]), [9, 15, 18, 21, 24, 30])   # (planned frames count as drawn)

    def test_a_silent_shot_needs_one_mouth(self):
        self.assertEqual(self.needed(self.mouth), [0])

    def test_the_eyes_ask_at_blinks_and_expressions(self):
        self.assertEqual(self.needed(self.eyes), [0])
        self.s.update_cast(self.sid, self.cid, {"blinks": [10, 30]})
        self.assertEqual(self.needed(self.eyes), [0, 10, 12, 30, 32])                # closed for two frames, then open again
        self.s.update_layer(self.sid, self.eyes, {"step": 3})
        self.assertEqual(self.needed(self.eyes), [0, 12, 15, 30, 33])                # (a blink lasts a whole step at least: seen on threes)
        self.s.update_layer(self.sid, self.eyes, {"step": 2})
        self.pose(0, expression="calm")
        self.pose(24, expression="smiling")
        self.assertEqual(self.needed(self.eyes), [0, 10, 12, 30, 32])                # the expression switches halfway (12) and so is
        self.assertEqual(self.needed(self.eyes, extra=[0, 10]), [12, 30, 32])        # ...drawn there, where the blink ends too

    def test_a_head_drawing_that_holds_holds_the_parts_whatever_the_rig_head_does(self):
        self.pose(24, joints={"head": [0, 12, 0]})                                    # a small turn
        self.assertEqual(self.needed(self.eyes), [0])
        self.assertEqual(self.needed(self.mouth), [0])
        self.pose(36, joints={"head": [0, 30, 0], "neck": [0, 20, 0]})               # 50 degrees at frame 36: far from the head drawing...
        self.assertEqual(self.needed(self.eyes), [0])                                # ...but that drawing holds, and the parts are cut from it
        self.assertEqual(self.needed(self.mouth), [0])
        self.assertTrue(self.needed(self.head, extra=[0], every=2))                  # (the head layer is the one redrawn for the turn)

    def test_another_head_drawing_asks_for_new_parts_however_alike_they_are(self):
        self.pose(24, joints={"head": [0, 30, 0], "neck": [0, 20, 0]})               # 50 degrees by frame 24, halfway 25
        for f in (6, 12, 24, 30):                                                    # 12 degrees at 6, 25 at 12, 50 at 24 and still 50 at 30
            self.draw(self.head, f, (200, 160, 120), self.HEAD, size=(300, 300))
        for layer in (self.eyes, self.mouth):
            self.assertEqual(self.needed(layer), [0, 6, 12, 24, 30], layer)         # a part is cut from one head drawing: each has its own
        shot, member = self.view()
        a, b = faces.attitude(shot, member, "mouth", 0), faces.attitude(shot, member, "mouth", 6)
        self.assertFalse(rig.face_turned(b, a))                                      # (6 faces about as 0 does, and still needs parts of its own)
        self.assertTrue(all(f % 2 == 0 for f in self.needed(self.eyes)))
        # where a part cut from that head drawing already stands, nothing is asked there again
        self.part(self.mouth, 24, on=24)
        self.assertEqual(self.needed(self.mouth), [0, 6, 12, 30])
        self.assertEqual(self.needed(self.mouth, extra=[0, 6, 12, 30]), [])

    def test_a_part_starts_with_its_head_drawing_on_its_cadence_or_not(self):
        self.say(frames=["wide"] * 42, seconds=1.75)                                  # (to the end of the shot)
        self.draw(self.head, 33, (200, 160, 120), self.HEAD, size=(300, 300))         # a head drawing at an odd frame: the layers are on twos
        need = self.needed(self.mouth)
        self.assertEqual([f for f in need if f % 2], [33])                           # the part starts with it, not a frame later
        self.assertEqual(need, [0, 6, 33])                                           # (the line is 'wide' all through: the head drawing is the change)
        r = self.s.fill_motion(self.sid, self.mouth)
        self.assertEqual(r["frames"], [0, 6, 33])
        for job_id in r["jobs"]:
            self.finish(job_id)
        st = self.s.frame_states(self.sid)[self.mouth]
        self.assertNotIn("stale", st["states"])                                      # no frame shows the head drawing's own mouth in place of a part's
        self.assertEqual((st["states"][32], st["states"][33], st["states"][34]), ("held", "drawn", "held"))
        shot, member = self.view()
        for f in (32, 33, 34, 40):                                                   # and the picture agrees: a part is shown on each of them
            parts = {t["layer"]["part"] for t in self.trace(f)}
            self.assertIn("mouth", parts, f)

    def trace(self, f):
        trace = []
        compose.render_frame(self.s.store, self.s.shot(self.sid), f, "final", trace=trace)
        return trace

    def test_a_face_turned_away_needs_nothing(self):
        self.pose(20, root={"yaw": 180})                                              # she turns her back
        self.pose(36, root={"yaw": 180})
        self.assertEqual(self.needed(self.mouth), [0])                                # the head drawing holds, the face is on it
        self.draw(self.head, 28, (60, 40, 30), self.HEAD, size=(300, 300))            # ...until the back of the head is drawn
        shot, member = self.view()
        self.assertFalse(faces.visible(shot, rig.face_at(shot, member, "mouth", 28, 1920, 1080)))
        self.assertEqual(self.needed(self.mouth), [0])                                # (hidden there: nothing to draw)
        self.assertEqual(self.needed(self.eyes), [0])

    def test_the_head_and_the_body_hold_when_only_the_face_changes(self):
        self.say()
        self.pose(24, expression="smiling")
        self.s.update_cast(self.sid, self.cid, {"blinks": [10]})
        for layer in (self.head, self.body):
            self.assertEqual(self.needed(layer, extra=[0], every=2), [], layer)     # speech, a smile and a blink: nothing for them
        self.assertGreater(len(self.needed(self.mouth)), 4)
        # ...but the head is redrawn when it turns past where one drawing of it can stand for the next
        self.pose(36, joints={"head": [0, 30, 0], "neck": [0, 20, 0]})
        self.assertTrue(self.needed(self.head, extra=[0], every=2))
        self.assertEqual(self.needed(self.body, extra=[0], every=2), [])

    def test_a_whole_figure_layer_leaves_to_the_face_layers_only_what_they_draw(self):
        s = self.s
        sam = s.add_cast(self.sid, self.mara["id"], name="Sam")
        s.add_part_layer(self.sid, sam["id"], "mouth")                                # a mouth cel over an unsplit figure
        self.say()
        s.set_pose_key(self.sid, sam["id"], 0, expression="calm")
        s.set_pose_key(self.sid, sam["id"], 24, expression="smiling")
        raw = s.store.get("shots", self.sid)
        raw["audio"][0]["cast_id"] = sam["id"]
        s.store.put("shots", raw)
        shot = s.shot(self.sid)
        member = next(m for m in shot["cast"] if m["id"] == sam["id"])
        whole = next(l for l in shot["layers"] if l["id"] == sam["layer_id"])
        need = qa.needed_frames(s.store, shot, whole, member)
        self.assertIn(12, need)                                                       # the smile is the whole figure's (no eyes cel)
        self.assertEqual([f for f in need if f in (6, 9, 15, 18, 21)], [])            # the mouth shapes are the mouth cel's
        mouth = next(l for l in shot["layers"] if l.get("cast_id") == sam["id"] and l.get("part") == "mouth")
        self.assertIn(6, qa.needed_frames(s.store, shot, mouth, member))


class ReuseTest(FaceCase):
    """A mouth shape drawn once is shown again wherever the voice makes it and the head drawing is the one it is cut from: no new job."""

    def test_a_line_costs_a_handful_of_mouths(self):
        s = self.s
        self.say()
        r = s.fill_motion(self.sid, self.mouth)
        # nine changes of the mouth, five different mouths: rest, closed, wide, round, small
        self.assertEqual(r["frames"], [0, 6, 10, 12, 24])
        self.assertEqual(r["reused"], [16, 18, 22, 30])
        self.assertEqual(len(r["jobs"]), 5)
        jobs = {j["frame"]: j for j in s.list_jobs(shot_id=self.sid) if j["layer_id"] == self.mouth}
        self.assertEqual(sorted(jobs), [0, 6, 10, 12, 24])                              # (nothing is queued for the reused frames)
        self.assertEqual(jobs[10]["title"], "Mara · mouth wide f10")
        drawings = self.drawings(self.mouth)
        self.assertEqual(sorted(drawings), [0, 6, 10, 12, 16, 18, 22, 24, 30])
        for frame, source in ((16, 10), (22, 10), (18, 6), (30, 0)):
            d = drawings[frame]
            self.assertEqual((d["origin"], d["reuse_of"], d["made_for"]), ("reuse", drawings[source]["id"], source), frame)
            self.assertEqual(d["face"]["key"], drawings[source]["face"]["key"])
        # nothing more is asked of a layer that is planned
        again = s.fill_motion(self.sid, self.mouth)
        self.assertEqual((again["frames"], again["jobs"], again["reused"]), ([], [], []))
        # the picture comes with the first drawing of that shape, and the reused frames show it as soon as it is approved
        self.finish(jobs[10]["id"], (230, 80, 80))
        drawings = self.drawings(self.mouth)
        wide = drawings[10]
        self.assertEqual((wide["face"]["on"], wide["face"]["cut"], wide["placement"]), (0, True, self.HEAD))   # cut from the head drawing, with its place
        for frame in (16, 22):
            d = drawings[frame]
            self.assertEqual((d["blob"], d["placement"], d["status"], d["made_for"]), (wide["blob"], wide["placement"], "approved", 10))
        self.assertIsNone(drawings[18]["blob"])                                          # (closed is not drawn yet)
        self.assertEqual(drawings[18]["status"], "waiting")
        # drawn again, the reused frames follow
        redraw = s.redraw(jobs[10]["id"], "rounder", "user")
        self.finish(redraw["id"], (80, 230, 80))
        drawings = self.drawings(self.mouth)
        self.assertNotEqual(drawings[10]["blob"], wide["blob"])
        self.assertEqual(drawings[16]["blob"], drawings[10]["blob"])
        self.assertEqual(len(drawings[16]["history"]), 1)

    def test_the_eyes_of_a_blink_are_drawn_once(self):
        s = self.s
        s.update_cast(self.sid, self.cid, {"blinks": [10, 30, 40]})
        r = s.fill_motion(self.sid, self.eyes)
        self.assertEqual(r["frames"], [0, 10])                                           # open, and shut
        self.assertEqual(r["reused"], [12, 30, 32, 40, 42])
        titles = sorted(j["title"] for j in s.list_jobs(shot_id=self.sid) if j["layer_id"] == self.eyes)
        self.assertEqual(titles, ["Mara · eyes blink f10", "Mara · eyes open f0"])

    def test_every_head_drawing_has_parts_of_its_own_and_another_expression_is_a_different_drawing(self):
        s = self.s
        self.say(frames=["wide"] * 30, seconds=1.25)
        self.pose(24, joints={"head": [0, 30, 0], "neck": [0, 20, 0]})                   # she turns 50 degrees by frame 24
        self.pose(40, joints={"head": [0, 30, 0], "neck": [0, 20, 0]}, expression="angry")
        for f in (6, 12, 18, 24, 32, 40):                                                 # the head is drawn as it turns
            self.draw(self.head, f, (200, 160, 120), self.HEAD, size=(300, 300))
        s.fill_motion(self.sid, self.mouth)
        d = self.drawings(self.mouth)
        shot, member = self.view()
        drawn = [f for f in d if not d[f].get("reuse_of")]
        self.assertGreaterEqual(len([f for f in drawn if d[f]["face"]["key"] == "wide"]), 4)   # a 'wide' for each of the head drawings at 6, 12, 18 and 24...
        self.assertTrue(any(d[f]["face"]["key"] == "wide|angry" for f in drawn))                # ...and the angry one (the expression switches halfway to the key at 40)
        for f, doc in d.items():                                                           # a part never sits on a head drawing it was not cut from
            self.assertEqual(doc["face"]["on"], self.under(f), (f, doc["face"]["on"], self.under(f)))
            self.assertTrue(faces.fits({"on": self.under(f)}, doc["face"]))
        self.assertIn(24, d)                                                               # (the head drawing at 24 has its own, though it is like the one at 18)
        self.assertEqual(self.needed(self.mouth), [])                                      # a planned layer has nothing left to ask for...
        self.assertNotIn("stale", s.frame_states(self.sid)[self.mouth]["states"])           # ...and nothing on the strip is out of line
        angry = [f for f in d if d[f]["face"]["key"].endswith("|angry")]
        self.assertTrue(angry)                                                             # the angry mouths are their own pictures
        for f in angry:
            if d[f].get("reuse_of"):
                src = next(x for x in d.values() if x["id"] == d[f]["reuse_of"])
                self.assertTrue(src["face"]["key"].endswith("|angry"))

    def test_a_part_is_reused_on_the_head_drawing_it_is_cut_from_only(self):
        s = self.s
        self.pose(24, joints={"head": [0, 30, 0], "neck": [0, 20, 0]})
        for f in (6, 12, 24, 30):
            self.draw(self.head, f, (200, 160, 120), self.HEAD, size=(300, 300))
        shot, member = self.view()
        mouth = self.layer(self.mouth)
        head = faces.head_of(faces.base_layer(shot, mouth), sorted(self.drawings(self.head)))
        wide = self.part(self.mouth, 0, on=0)
        docs = lambda: s.drawings(self.sid, self.mouth)                                    # noqa: E731
        reuse = lambda f: faces.reusable(shot, member, mouth, docs(), f, head=head)        # noqa: E731
        self.assertEqual(reuse(2)["id"], wide["id"])                                         # 2 holds the head drawing of 0: the part cut from it serves
        self.assertIsNone(reuse(6))                                                        # 6: a head drawing like the one at 0 (12 degrees away) is another
        self.assertIsNone(reuse(12))                                                       # 12: 25 degrees away
        self.assertIsNone(reuse(24))
        # cut from the head drawing at 24, it serves there (26 holds it) and not on the one at 30, which faces the same way
        near = self.part(self.mouth, 24, on=24)
        self.assertEqual(reuse(26)["id"], near["id"])
        self.assertIsNone(reuse(30))
        self.assertIsNone(reuse(12))
        # of those cut from the very head drawing under the frame, one with pixels wins over one still to come, then the nearer frame
        pending = self.part(self.mouth, 2, on=0)
        pending.update({"blob": None, "status": "queued"})
        s.store.put("drawings", pending)
        self.assertEqual(reuse(4)["id"], wide["id"])
        near_one = self.part(self.mouth, 3, on=0)
        self.assertEqual(reuse(4)["id"], near_one["id"])
        self.assertEqual(reuse(1)["id"], wide["id"])
        # a drawing made before parts were cut from the head drawing fits nothing
        legacy = {k: v for k, v in wide["face"].items() if k != "cut"}
        self.assertTrue(faces.fits({"on": 0}, wide["face"]))
        self.assertFalse(faces.fits({"on": 0}, legacy))
        self.assertFalse(faces.fits({"on": 6}, wide["face"]))

    def test_the_first_drawing_of_a_part_needs_the_head_drawn(self):
        s = self.s
        sam = s.add_cast(self.sid, self.mara["id"], name="Sam")
        mouth = s.add_part_layer(self.sid, sam["id"], "mouth")
        with self.assertRaises(StudioError) as err:
            s.request_key(self.sid, mouth["id"], 0)
        self.assertIn("figure first", str(err.exception))
        body = s.add_cast(self.sid, self.mara["id"], name="Bo")                          # only a body: the head is somewhere else
        s.add_part_layer(self.sid, body["id"], "head")
        eyes = s.add_part_layer(self.sid, body["id"], "eyes")
        with self.assertRaises(StudioError) as err:
            s.request_key(self.sid, eyes["id"], 0)
        self.assertIn("head first", str(err.exception))

    def test_a_face_layer_has_no_inbetweens_and_a_drawing_waits_for_the_head(self):
        s = self.s
        self.say()
        r = s.plan_inbetweens(self.sid, self.mouth, 8, 20)                                # a face has none: the stretch is planned
        self.assertEqual((r["frames"], r["reused"], r["order"]), ([8, 10, 12], [16, 18], []))   # closed, wide, round; wide and closed again
        self.assertEqual(sorted(self.drawings(self.mouth)), [8, 10, 12, 16, 18])
        s.clear_drawings(self.sid, self.mouth)
        s.clear_drawings(self.sid, self.head)                                             # the head is still to be drawn
        head = s.request_key(self.sid, self.head, 0)
        job = s.request_key(self.sid, self.mouth, 10)
        self.assertIn({"drawing": head["drawing_id"]}, job["deps"])
        self.assertEqual(s.deps_state(job), "waiting")
        self.finish(head["id"])                                                           # once the head is approved the mouth may go
        self.assertEqual(s.deps_state(s._get("jobs", job["id"])), "ready")

    def test_clearing_a_picture_clears_what_waits_for_it(self):
        s = self.s
        self.say()
        r = s.fill_motion(self.sid, self.mouth)
        s.clear_drawings(self.sid, self.mouth, [10])
        left = self.drawings(self.mouth)
        self.assertNotIn(10, left)
        self.assertNotIn(16, left)                                                       # it waited for the picture at 10
        self.assertNotIn(22, left)
        self.assertIn(18, left)
        again = s.fill_motion(self.sid, self.mouth)
        self.assertEqual(again["frames"], [10])
        self.assertEqual(again["reused"], [16, 22])


class FreezeFaceTest(FaceCase):
    """What a mouth or eyes job is given: an edit of the head drawing it sits on, in that drawing's own pixels."""

    def setUp(self):
        super().setUp()
        s = self.s
        s.import_view(self.mara["id"], "mouths", png((90, 90, 200)))
        s.import_view(self.mara["id"], "expressions", png((90, 200, 90)))
        self.say()

    def mask_of(self, frozen):
        with Image.open(self.s.store.blob_path(frozen["edit"]["mask"])) as m:
            return m.convert("L")

    def test_a_mouth_job_edits_the_head_drawing_in_its_own_pixels(self):
        s = self.s
        job = s.request_key(self.sid, self.mouth, 10)
        f = s.freeze(job)
        head = self.drawings(self.head)[0]
        e = f["edit"]
        self.assertEqual((e["base"], e["placement"], f["placement"]), (head["blob"], head["placement"], head["placement"]))   # that drawing's exact picture and place
        mask = self.mask_of(f)
        self.assertEqual(mask.size, (300, 300))                                           # a mask in the head drawing's coordinates
        self.assertEqual(set(np.unique(np.asarray(mask))), {0, 255})
        shot, member = self.view()
        region = rig.face_at(shot, member, "mouth", 0, 1920, 1080)["region"]              # the mannequin's mouth region at the frame of that drawing...
        want = regions.region_mask(region, (300, 300), head["placement"]).point(lambda v: 255 if v > 127 else 0)
        self.assertTrue((np.asarray(mask) == np.asarray(want)).all())                     # ...through the drawing's placement
        box = regions.mask_box(mask)
        self.assertEqual((e["window"], tuple(e["canvas"]), f["size"]), (*regions.crop_window(box, (300, 300)), f["size"]))   # the crop: a box round the mask
        self.assertEqual(f["size"], list(e["canvas"]))
        x, y, w, h = e["window"]
        self.assertTrue(x <= box[0] and y <= box[1] and x + w >= box[2] and y + h >= box[3])
        self.assertEqual(e["sigma"], round(regions.sigma_for(e["window"], regions.FACE_FEATHER, regions.FACE_SIGMA_MAX), 3))   # (a soft edge: the mark is generous)
        self.assertGreater(e["sigma"], regions.sigma_for(e["window"]) - 1e-9)
        self.assertEqual(e["image_size"], [300, 300])
        labels = [i["label"] for i in f["images"]]
        self.assertTrue(labels[0].startswith("EDIT CROP of Mara, frame 10: the exact picture to edit, cut from the approved head drawing of frame 0"), labels)
        self.assertTrue(labels[1].startswith("MASK of the edit"), labels)
        self.assertTrue(labels[2].startswith("MOUTH SHAPES of Mara (labeled): this frame's mouth is “wide”"), labels)
        self.assertEqual(len(labels), 3)                                                  # the crop, the marked area and the detail sheet: nothing else
        self.assertFalse(any("POSE GUIDE" in l or "FACE AREA" in l or "Model sheet" in l or "MOTION STRIP" in l for l in labels))   # never the mannequin
        crop = Image.open(s.store.blob_path(f["images"][0]["blob"])).convert("RGB")       # the crop is the head drawing's pixels, on the flat key colour
        self.assertEqual(crop.size, tuple(f["size"]))
        with Image.open(s.store.blob_path(head["blob"])) as im:
            want = regions.flat(regions.crop(im.convert("RGBA"), e["window"]).resize(tuple(f["size"]), Image.LANCZOS), (0, 255, 0))
        self.assertTrue((np.asarray(crop) == np.asarray(want)).all())
        p = f["prompt"]
        self.assertTrue(p.startswith("Edit only inside the marked area: the mouth in the shape “wide” ("), p[:120])
        self.assertIn("Keep everything else exactly as it is.", p)
        self.assertIn("Image 1 is the exact picture to edit and Image 2 is the mask", p)
        self.assertNotIn("PATCH", p)
        self.assertNotIn("SPLIT CEL", p)
        self.assertNotIn("Body check from the 3D rig", p)
        self.assertNotIn("register", f)                                                  # the head drawing's pixels are the registration
        self.assertTrue(f["cutout"])
        self.assertEqual((f["face"]["key"], f["face"]["part"], f["face"]["on"], f["face"]["cut"]), ("wide", "mouth", 0, True))
        self.assertNotIn("guide", f)
        self.assertEqual(f["made_from"]["ends"][0]["blob"], head["blob"])                 # what it is made from: that drawing, so a redraw of it flags the part
        self.assertNotIn("pose", f["made_from"])

    def test_the_mask_is_where_the_rig_had_the_face_when_the_head_drawing_was_made(self):
        s = self.s
        self.pose(10, root={"pos": [0.5, 0, 0.0]}, joints={"head": [0, 12, 0]})            # the rig's head is elsewhere by frame 10, the drawing is not
        f = s.freeze(s.request_key(self.sid, self.mouth, 10))
        head = self.drawings(self.head)[0]
        shot, member = self.view()
        then = regions.region_mask(rig.face_at(shot, member, "mouth", 0, 1920, 1080)["region"], (300, 300), head["placement"])
        now = regions.region_mask(rig.face_at(shot, member, "mouth", 10, 1920, 1080)["region"], (300, 300), head["placement"])
        self.assertTrue((np.asarray(self.mask_of(f)) == np.asarray(then.point(lambda v: 255 if v > 127 else 0))).all())   # at the drawing's own frame...
        self.assertFalse((np.asarray(then) == np.asarray(now)).all())                       # ...not where the head is at the frame the part is for

    def test_an_eyes_job_is_the_same_edit_with_its_own_words(self):
        s = self.s
        s.update_cast(self.sid, self.cid, {"blinks": [10]})
        shut, open_ = s.freeze(s.request_key(self.sid, self.eyes, 10)), s.freeze(s.request_key(self.sid, self.eyes, 12))
        self.assertTrue(shut["prompt"].startswith("Edit only inside the marked area: the eyes closed for a blink"), shut["prompt"][:100])
        self.assertTrue(open_["prompt"].startswith("Edit only inside the marked area: the eyes and brows open, looking the way the head faces"))
        self.assertEqual((shut["face"]["key"], open_["face"]["key"]), ("blink", "open"))
        self.assertEqual((shut["edit"]["mask"], shut["edit"]["window"]), (open_["edit"]["mask"], open_["edit"]["window"]))   # the same region either way
        self.assertEqual(shut["images"][0]["blob"], open_["images"][0]["blob"])           # ...of the same drawing: the same crop
        self.assertTrue(any(l["label"].startswith("EXPRESSION SHEET of Mara") for l in shut["images"]))   # (the eyes always get the faces)
        self.assertNotIn("guide", shut)
        mouth = s.freeze(s.request_key(self.sid, self.mouth, 10))
        self.assertNotEqual(self.mask_of(mouth).tobytes(), self.mask_of(shut).tobytes())  # the mouth's region is another one
        box_eyes, box_mouth = regions.mask_box(self.mask_of(shut)), regions.mask_box(self.mask_of(mouth))
        self.assertLess(box_eyes[3], box_mouth[3])                                         # (higher on the face, and wider)
        self.assertGreater(box_eyes[2] - box_eyes[0], 1.5 * (box_mouth[2] - box_mouth[0]))

    def test_the_part_is_cut_from_the_head_drawing_that_shows_at_its_frame(self):
        s = self.s
        self.draw(self.head, 24, (150, 120, 100), [820, 240, 320, 320], size=(320, 320))
        before, after = s.freeze(s.request_key(self.sid, self.mouth, 10)), s.freeze(s.request_key(self.sid, self.mouth, 30))
        heads = self.drawings(self.head)
        self.assertEqual((before["face"]["on"], before["edit"]["base"], before["edit"]["placement"]), (0, heads[0]["blob"], heads[0]["placement"]))
        self.assertEqual((after["face"]["on"], after["edit"]["base"], after["edit"]["placement"]), (24, heads[24]["blob"], [820.0, 240.0, 320.0, 320.0]))
        self.assertEqual(self.mask_of(after).size, (320, 320))
        self.assertEqual(after["face"]["frame"], 30)
        self.assertIn("frame 24", after["images"][0]["label"])

    def test_a_mouth_over_a_whole_figure_edits_the_figure_drawing(self):
        s = self.s
        sam = s.add_cast(self.sid, self.mara["id"], name="Sam")
        mouth = s.add_part_layer(self.sid, sam["id"], "mouth")
        shot = s.shot(self.sid)
        d = s._new_drawing(shot, s._layer(shot, sam["layer_id"]), 0, "key")
        d.update({"blob": s.store.put_blob(png((200, 160, 120), (300, 600))), "status": "approved", "placement": [800, 250, 300, 600]})
        s.store.put("drawings", d)
        f = s.freeze(s.request_key(self.sid, mouth["id"], 0))
        self.assertEqual((f["edit"]["base"], f["edit"]["image_size"], f["face"]["on"]), (d["blob"], [300, 600], 0))
        self.assertIn("cut from the approved whole-figure drawing of frame 0", f["images"][0]["label"])
        box = regions.mask_box(self.mask_of(f))
        self.assertTrue(box and 0 < box[0] and box[2] < 300 and 0 < box[1] and box[3] < 600)   # the mouth's region, in the figure's pixels

    def test_a_part_waits_for_a_head_drawing_that_has_no_picture_yet(self):
        s = self.s
        s.clear_drawings(self.sid, self.head)
        head = s.request_key(self.sid, self.head, 0)
        job = s.request_key(self.sid, self.mouth, 10)
        self.assertEqual(s.deps_state(job), "waiting")
        with self.assertRaisesRegex(StudioError, "no approved picture yet"):
            s.freeze(job)                                                                   # (the engine does not freeze it until the head is approved)
        got = s.job_inputs(job["id"])                                                       # a preview says why, in words
        self.assertIn("no approved picture yet", got["error"])
        self.finish(head["id"])
        self.assertIsNone(s.job_inputs(job["id"])["error"])

    def test_the_expression_sheet_comes_with_a_mouth_that_smiles(self):
        s = self.s
        self.pose(0, expression="smiling")
        f = s.freeze(s.request_key(self.sid, self.mouth, 10))
        self.assertTrue(any(i["label"].startswith("EXPRESSION SHEET of Mara") and "smiling" in i["label"] for i in f["images"]))
        self.assertIn("the mouth in the shape “wide” (wide open, jaw dropped (an open “ah” vowel)), showing smiling.", f["prompt"])
        self.assertEqual(f["face"]["key"], "wide|smiling")
        eyes = s.freeze(s.request_key(self.sid, self.eyes, 0))
        self.assertTrue(eyes["prompt"].startswith("Edit only inside the marked area: the eyes and brows showing smiling."))

    def test_the_words_are_all_recognised(self):
        s = self.s
        for layer, frame in ((self.mouth, 10), (self.eyes, 0)):
            job = s.request_key(self.sid, layer, frame)
            got = s.job_inputs(job["id"])
            self.assertIsNone(got["error"])
            self.assertNotIn("other", [i["kind"] for i in got["images"]], [i["label"] for i in got["images"] if i["kind"] == "other"])
            self.assertEqual([p["text"][:50] for p in got["parts"] if not p["title"]], [])
            self.assertEqual([i["kind"] for i in got["images"]][:2], ["edit_crop", "edit_mask"])        # the crop, the marked area, then the detail sheet
            self.assertEqual(got["images"][2]["kind"], "mouths" if layer == self.mouth else "expressions")
            self.assertEqual(sum(i["reading_only"] for i in got["images"]), 1)                          # (the mask is for reading only)
            self.assertEqual(got["parts"][0]["title"], "The job")
            self.assertEqual([p["title"] for p in got["parts"]][:3], ["The job", "The design", "The pictures, numbered"])
            self.assertIn("What to change, and what to leave alone", [p["title"] for p in got["parts"]])
            self.assertTrue(set(i["kind"] for i in got["images"]) <= set(sees.kind_names()))
            self.assertEqual(got["about"]["verb"], "draw")

    def test_the_head_and_the_body_are_told_the_face_is_elsewhere(self):
        s = self.s
        self.pose(0, expression="smiling")
        head = s.freeze(s.request_key(self.sid, self.head, 10))
        self.assertIn("FACE ON SEPARATE CELS: the character's eyes and brows and mouth are drawn on cels of their own", head["prompt"])
        self.assertIn("the mouth as a small plain closed line", head["prompt"])
        self.assertNotIn("Facial expression:", head["prompt"])                            # the eyes and the mouth carry it
        self.assertNotIn("Mouth (lip sync", head["prompt"])                               # ...and the sound
        self.assertFalse(any(l["label"].startswith("MOUTH SHAPES") or l["label"].startswith("EXPRESSION SHEET") for l in head["images"]))
        body = s.freeze(s.request_key(self.sid, self.body, 10))
        self.assertNotIn("FACE ON SEPARATE CELS", body["prompt"])
        self.assertFalse(any("mouth" in l["label"].lower() and "drawing" in l["label"].lower() for l in body["images"]))   # no face cel pictures
        # the head's other part is the body, never a mouth or eyes drawing
        self.draw(self.mouth, 4, (255, 0, 0))
        self.draw(self.body, 0, (10, 10, 200), [800, 250, 300, 600])
        again = s.freeze(s.request_key(self.sid, self.head, 14))
        parts = [i["label"] for i in again["images"] if i["label"].startswith("The character's ")]
        self.assertEqual(len(parts), 1)
        self.assertTrue(parts[0].startswith("The character's body drawing"), parts)
        # without a face layer the drawing keeps the face: the old words
        raw = s.store.get("shots", self.sid)
        raw["layers"] = [l for l in raw["layers"] if l.get("part") not in rig.FACE_PARTS]
        s.store.put("shots", raw)
        plain = s.freeze(s.request_key(self.sid, self.head, 16))
        self.assertNotIn("FACE ON SEPARATE CELS", plain["prompt"])
        self.assertIn("Facial expression: smiling", plain["prompt"])


class OutdatedPartTest(FaceCase):
    """A part is made from the head drawing it is cut from: when that drawing is drawn again the part is out of date, and asking again cuts it
    from the new one."""

    def test_a_part_is_outdated_when_its_head_drawing_is_drawn_again(self):
        s = self.s
        part = self.finish(s.request_key(self.sid, self.mouth, 0)["id"])
        self.assertEqual(s.outdated(self.sid), {})                                          # nothing changed since it was cut
        new = self.finish(s.request_key(self.sid, self.head, 0)["id"], (10, 200, 10))         # the head drawing is drawn again
        got = s.outdated(self.sid)
        self.assertEqual(list(got), [self.mouth])
        entry = got[self.mouth][0]
        self.assertEqual((entry["why"], entry["job"]), (["endpoint"], part["id"]))
        self.assertIn("Drawn from Mara's key at 0 before that key was redrawn", entry["text"])
        self.assertEqual(s.frame_states(self.sid)[self.mouth]["states"][0], "outdated")      # and the strip says so
        r = s.redraw_outdated(self.sid, self.mouth)                                         # asking for it again...
        self.assertEqual([q["frame"] for q in r["queued"]], [0])
        again = s._get("jobs", r["queued"][0]["job_id"])
        self.assertEqual((again["type"], again["layer_id"], again["frame"]), ("key", self.mouth, 0))
        fz = s.freeze(again)
        self.assertEqual(fz["edit"]["base"], self.drawings(self.head)[0]["blob"])           # ...cuts it from the head drawing as it is now
        self.assertNotEqual(fz["edit"]["base"], part["frozen"]["edit"]["base"])
        self.assertEqual(new["status"], "approved")


class FaceMaskTest(FaceCase):
    """A face as the image model draws one, with its features lower than the mannequin's (anime proportions): the mask must cover them.
    The head is a close-up, the head drawing as large as the real ones (1024 pixels) and its features drawn off by a fixed amount of the
    pixels of that drawing."""

    def setUp(self):
        super().setUp()
        s = self.s
        raw = s.store.get("shots", self.sid)
        raw["camera3d"] = {"keys": [{"f": 0, "pos": [0.0, 1.45, 1.35], "target": [0.0, 1.43, 0.0], "fov": 30.0, "roll": 0.0, "ease": "linear"}]}
        s.store.put("shots", raw)
        self.shot_doc, self.member = self.view()
        window, size = s.cel_window(self.shot_doc, self.member, 0, part="head")         # the window a head drawing is made for
        self.window, self.size = [round(v, 2) for v in window], tuple(size)
        head = self.drawings(self.head)[0]
        self.k = self.size[0] / self.window[2]                                          # pixels of the drawing in a pixel of the frame
        self.image = Image.new("RGBA", self.size, (0, 0, 0, 0))
        ImageDraw.Draw(self.image).rectangle([0, 0, self.size[0], self.size[1]], fill=(240, 170, 120, 255))   # (skin all over: no outline to cut)
        head.update({"placement": list(self.window)})
        self.head_doc = head
        self.ux = (self.feature(0.2, 0)[0] - self.feature(-0.2, 0)[0]) / 0.4            # pixels of the drawing to a unit of the face, across...
        self.uy = (self.feature(0, -0.2)[1] - self.feature(0, 0.2)[1]) / 0.4            # ...and up (the real drawings have 240 and 294)

    def to_h(self, p):
        """A point of the frame in the pixels of the head drawing."""
        return ((p[0] - self.window[0]) * self.k, (p[1] - self.window[1]) * self.k)

    def feature(self, x, y, dx=0.0, dy=0.0):
        """Where the point (x, y) of the head's unit-sphere face coordinates is in the head drawing's pixels, moved by (dx, dy) of them."""
        px, py = self.to_h(unit_point(self.member, 0, x, y, self.shot_doc))
        return px + dx, py + dy

    def freeze_with(self, draw, part, frame=10):
        """The mask of a `part` job on a head drawing that `draw(ImageDraw)` painted features on: (the mask array, the features' pixels array)."""
        s = self.s
        feats = Image.new("L", self.size, 0)
        draw(ImageDraw.Draw(self.image), ImageDraw.Draw(feats))
        self.head_doc.update({"blob": s.store.put_blob_image(self.image)})
        s.store.put("drawings", self.head_doc)
        f = s.freeze(s.request_key(self.sid, self.mouth if part == "mouth" else self.eyes, frame))
        with Image.open(s.store.blob_path(f["edit"]["mask"])) as m:
            return np.asarray(m.convert("L")) > 127, np.asarray(feats) > 0, f

    def test_a_mouth_20_pixels_below_the_mannequins_is_covered(self):
        for dy in (20, -20):
            lips = self.feature(0, -0.47, 0, dy)
            for shape, (hw, hh) in {"rest": (0.24 * self.ux, 5), "wide": (0.17 * self.ux, 0.10 * self.uy), "ee": (0.3 * self.ux, 12), "round": (0.085 * self.ux, 0.095 * self.uy)}.items():
                def draw(d, feats, lips=lips, hw=hw, hh=hh):
                    for g, color in ((d, (150, 60, 70, 255)), (feats, 255)):
                        g.ellipse([lips[0] - hw, lips[1] - hh, lips[0] + hw, lips[1] + hh], fill=color)
                mask, mouth, _f = self.freeze_with(draw, "mouth")
                self.assertTrue(mouth.any())
                self.assertEqual(int((mouth & ~mask).sum()), 0, (dy, shape))                # not one pixel of the mouth is outside the mask
        mask, _m, _f = self.freeze_with(lambda d, f: None, "mouth")
        ys, xs = np.nonzero(mask)
        self.assertLess(ys.max() - ys.min(), 0.4 * self.size[1])                              # (an ellipse round the mouth, not the whole face)
        self.assertLess(xs.max() - xs.min(), 0.4 * self.size[0])

    def test_the_eyes_and_brows_of_a_face_with_its_eyes_low_are_covered(self):
        for eyes in (0.14, 0.0, -0.11, -0.2):                                                # the mannequin's, a human's, Mara's (0.25 lower) and lower still
            def draw(d, feats, eyes=eyes):
                for x in (-0.33, 0.33):
                    cx, cy = self.feature(x, eyes)
                    brow_y = self.feature(x, eyes + 0.19)[1]
                    for g, color in ((d, (40, 30, 30, 255)), (feats, 255)):
                        g.ellipse([cx - 0.13 * self.ux, cy - 0.10 * self.uy, cx + 0.13 * self.ux, cy + 0.10 * self.uy], fill=color)       # the eye and its lids
                        g.rectangle([cx - 0.15 * self.ux, brow_y - 6, cx + 0.15 * self.ux, brow_y + 6], fill=color)              # the brow
            mask, feats, f = self.freeze_with(draw, "eyes")
            self.assertEqual(int((feats & ~mask).sum()), 0, eyes)
            self.assertEqual(f["face"]["part"], "eyes")
        ys, xs = np.nonzero(mask)
        self.assertLess(ys.max() - ys.min(), 0.5 * self.size[1])                              # (one band across the face, not the whole of it)

    def test_a_turned_head_with_a_face_drawn_less_turned_is_covered(self):
        self.pose(0, joints={"head": [0, 15, 0]})                                           # the rig's head turns 15 degrees: the drawing's face looks at us
        flat = self.feature                                                                 # (where the features of a face that looks at us are)
        lips = flat(0, -0.5)
        for hw, hh in ((0.24 * self.ux, 6), (0.3 * self.ux, 12), (0.17 * self.ux, 0.1 * self.uy)):
            def draw(d, feats, hw=hw, hh=hh):
                for g, color in ((d, (150, 60, 70, 255)), (feats, 255)):
                    g.ellipse([lips[0] - hw, lips[1] - hh, lips[0] + hw, lips[1] + hh], fill=color)
            mask, mouth, _f = self.freeze_with(draw, "mouth")
            self.assertEqual(int((mouth & ~mask).sum()), 0, (hw, hh))
        def eyes(d, feats):
            for x in (-0.33, 0.33):
                cx, cy = flat(x, -0.1)
                brow = flat(x, 0.09)[1]
                for g, color in ((d, (40, 30, 30, 255)), (feats, 255)):
                    g.ellipse([cx - 0.16 * self.ux, cy - 0.1 * self.uy, cx + 0.16 * self.ux, cy + 0.1 * self.uy], fill=color)
                    g.rectangle([cx - 0.17 * self.ux, brow - 6, cx + 0.17 * self.ux, brow + 6], fill=color)
        mask, feats, _f = self.freeze_with(eyes, "eyes")
        self.assertEqual(int((feats & ~mask).sum()), 0)

    def test_the_part_is_the_drawing_under_the_feathered_mask_and_nothing_else(self):
        s = self.s
        lips = self.feature(0, -0.47, 0, 20)

        def draw(d, feats):
            d.ellipse([lips[0] - 40, lips[1] - 12, lips[0] + 40, lips[1] + 12], fill=(150, 60, 70, 255))
        mask, _m, frozen = self.freeze_with(draw, "mouth")
        # the model answers with the same crop and the mouth wide open, drifted three pixels right and two down, on the key colour
        crop = Image.open(s.store.blob_path(frozen["images"][0]["blob"])).convert("RGB")
        win, canvas = frozen["edit"]["window"], frozen["size"]
        k = canvas[0] / win[2]
        answer = Image.new("RGB", crop.size, (0, 255, 0))
        drawn = crop.copy()
        ImageDraw.Draw(drawn).ellipse([(lips[0] - win[0] - 30) * k, (lips[1] - win[1] - 25) * k, (lips[0] - win[0] + 30) * k, (lips[1] - win[1] + 25) * k], fill=(120, 20, 40))
        answer.paste(drawn, (3, 2))
        path = Path(self.tmp.name) / "answer.png"
        answer.save(path)
        piece = imaging.prepare(path, cutout=True, key_color=frozen["key_color"], size=frozen["size"], fit=frozen["fit"])
        part, extra = s.finish_part(frozen, piece)
        self.assertEqual(part.size, self.size)                                              # as large as the head drawing, in its pixels
        self.assertEqual(extra["placement"], list(self.window))                               # with its placement
        self.assertLessEqual(abs(extra["edit"]["align"]["dx"]) + abs(extra["edit"]["align"]["dy"]), 6)   # (the drift is looked for, a few pixels at most)
        band = extra["edit"]["band"]
        a = np.asarray(part)
        outside = np.ones(mask.shape, bool)
        outside[band[1]:band[3], band[0]:band[2]] = False
        self.assertEqual(int(a[..., 3][outside].sum()), 0)                                   # nothing outside the band
        self.assertGreater(float((a[..., 3][mask] == 255).mean()), 0.5)                       # the mark is opaque, but for its soft edge
        self.assertGreater(float((a[..., 3][mask] >= 128).mean()), 0.95)
        head = np.asarray(self.image)
        over = np.asarray(Image.alpha_composite(self.image, part))
        self.assertTrue((over[outside] == head[outside]).all())                              # laid over the head drawing: its own bytes outside the feather band
        self.assertFalse((over == head).all())                                                # ...and what the model drew inside it
        mouth = (over[..., 0] < 140) & (over[..., 1] < 60)                                    # (the new mouth is darker red than the old)
        self.assertGreater(int(mouth.sum()), 500)
        ys, xs = np.nonzero(mouth)
        self.assertAlmostEqual(float(xs.mean()), lips[0], delta=8)                            # where the drawing's own mouth is, give or take the model's drift
        self.assertAlmostEqual(float(ys.mean()), lips[1], delta=8)


class StackingTest(FaceCase):
    """Body below head below eyes below mouth, on the screen and in the depth sort."""

    def test_the_cels_stack_in_that_order_whatever_order_they_were_added(self):
        s = self.s
        shot = s.shot(self.sid)
        self.assertEqual([l.get("part") for l in shot["layers"] if l.get("cast_id") == self.cid], ["body", "head", "eyes", "mouth"])
        sam = s.add_cast(self.sid, self.mara["id"], name="Sam")
        for part in ("mouth", "eyes", "head"):                                            # added from the top down
            s.add_part_layer(self.sid, sam["id"], part)
        shot = s.shot(self.sid)
        names = [l["name"] for l in shot["layers"]]
        self.assertEqual(names, ["Background", "Mara", "Mara · head", "Mara · eyes", "Mara · mouth", "Sam", "Sam · head", "Sam · eyes", "Sam · mouth"])
        self.assertEqual([l.get("part") for l in shot["layers"] if l.get("cast_id") == sam["id"]], ["body", "head", "eyes", "mouth"])
        with self.assertRaises(StudioError):
            s.add_part_layer(self.sid, sam["id"], "mouth")                                # one of each
        with self.assertRaises(StudioError):
            s.add_part_layer(self.sid, sam["id"], "ears")
        layer = next(l for l in shot["layers"] if l["name"] == "Sam · mouth")
        self.assertFalse(layer["register"])                                               # placed with the head drawing, not registered to a silhouette
        s.update_cast(self.sid, sam["id"], {"name": "Samira"})
        self.assertEqual([l["name"] for l in s.shot(self.sid)["layers"] if l.get("cast_id") == sam["id"]],
                         ["Samira", "Samira · head", "Samira · eyes", "Samira · mouth"])
        s.depth_order(self.sid, 0)
        shot = s.shot(self.sid)
        shot["depth_sort"] = True
        keys = compose.depth_keys(shot, 0)
        mine = [keys[l["id"]] for l in shot["layers"] if l.get("cast_id") == self.cid]
        self.assertEqual([k[0] for k in mine], [mine[0][0]] * 4)                          # the same depth...
        self.assertEqual([k[1] for k in mine], [0, 1, 2, 3])                              # ...and ties settled body, head, eyes, mouth
        order = [l.get("part") for l in compose.plate_order(shot["layers"], 0, shot) if l.get("cast_id") == self.cid]
        self.assertEqual(order, ["body", "head", "eyes", "mouth"])

    def test_on_the_screen_the_mouth_is_over_the_eyes_over_the_head_over_the_body(self):
        s = self.s
        self.draw(self.body, 0, (200, 30, 30), [900, 300, 160, 160], size=(32, 32))
        head = self.drawings(self.head)[0]
        head.update({"blob": s.store.put_blob(png((30, 200, 30), (32, 32))), "placement": [910, 310, 120, 120]})
        s.store.put("drawings", head)
        self.part(self.eyes, 0, color=(30, 30, 200), box=(2, 2, 22, 22))                  # (3.75 frame pixels to a pixel of the head drawing)
        self.part(self.mouth, 0, color=(230, 230, 30), box=(12, 12, 28, 28))
        shot = s.shot(self.sid)
        img = compose.render_frame(s.store, shot, 0, "final")
        px = lambda x, y: tuple(img.getpixel((x, y)))
        self.assertEqual(px(905, 305), (200, 30, 30))      # only the body
        self.assertEqual(px(915, 315), (30, 200, 30))      # the head over the body
        self.assertEqual(px(925, 325), (30, 30, 200))      # the eyes over the head
        self.assertEqual(px(970, 370), (230, 230, 30))     # the mouth over the eyes
        self.assertEqual(px(800, 800), (0, 0, 0))


class GlueTest(FaceCase):
    """A part is cut from the base drawing that shows and moves exactly as that drawing does (compose.face_stand): it has that drawing's
    placement, is carried with it, is shown on it only and is cut to its outline."""

    YELLOW = (230, 230, 30)

    def setUp(self):
        super().setUp()
        self.part(self.mouth, 0, on=0, color=self.YELLOW, box=(140, 180, 180, 210))   # 40 x 30 pixels of the head drawing: at (940, 430) of the frame

    def where(self, f, **kw):
        """(x, y, pixels) of the yellow patch in the composite of frame f, None when it is not there."""
        img = compose.render_frame(self.s.store, self.s.shot(self.sid), f, "final", **kw)
        ys, xs = np.nonzero(mask(img, self.YELLOW))
        return (xs.mean(), ys.mean(), len(xs)) if len(xs) else None

    def quads(self, f):
        """{part: the corners of its picture} of what compose draws at frame f."""
        trace = []
        compose.render_frame(self.s.store, self.s.shot(self.sid), f, "final", trace=trace)
        return {t["layer"]["part"] or "body": t["quad"] for t in trace}

    def test_a_held_head_drawing_keeps_the_part_where_it_is_whatever_the_rig_head_does(self):
        self.pose(24, root={"pos": [0.8, 0, 0.6], "yaw": 25}, joints={"head": [0, 10, 0]})
        shot, member = self.view()
        head = self.layer(self.head)
        for f in (0, 8, 24, 40):
            x, y, n = self.where(f)
            self.assertAlmostEqual(x, 960, delta=1.0)                            # the middle of the patch, 40 x 30 at (940, 430), every time
            self.assertAlmostEqual(y, 445, delta=1.0)
            self.assertAlmostEqual(n, 40 * 30, delta=60)
            q = self.quads(f)
            self.assertTrue(np.allclose(q["mouth"], q["head"]))                  # the part has the head drawing's place: the same corners
        hf, carry, clip = compose.face_stand(shot, member, self.layer(self.mouth), head, [0], 0, 40)
        self.assertEqual((hf, clip["id"]), (0, self.head))
        self.assertTrue(np.allclose(carry, np.eye(3)))                           # a head that does not carry: the identity

    def test_a_head_layer_that_carries_takes_the_part_along(self):
        s = self.s
        s.update_layer(self.sid, self.head, {"carry": True})
        self.pose(24, root={"pos": [0.5, 0, 0.3]})
        shot, member = self.view()
        C = compose.carry_matrix(shot, member, 0, 24)
        want = C @ np.array([960.0, 445.0, 1.0])
        x, y, n = self.where(24)
        self.assertAlmostEqual(x, want[0], delta=1.5)
        self.assertAlmostEqual(y, want[1], delta=1.5)
        k = math.sqrt(abs(np.linalg.det(C[:2, :2])))
        self.assertGreater(abs(want[0] - 960), 40)                               # (it did move)
        self.assertAlmostEqual(math.sqrt(n / (40 * 30)), k, delta=0.12)          # (and as large as the carry makes it, less the edge the warp blends)
        for f in (0, 6, 12, 24, 40):                                             # and at every frame it is exactly where its head drawing is
            q = self.quads(f)
            self.assertTrue(np.allclose(q["mouth"], q["head"]), f)
        self.assertFalse(np.allclose(self.quads(24)["mouth"], self.quads(0)["mouth"]))
        mouth = self.layer(self.mouth)
        self.assertTrue(np.allclose(compose.face_stand(shot, member, mouth, self.layer(self.head), [0], 0, 24)[1], C))
        self.assertTrue(np.allclose(compose.face_stand(shot, member, mouth, self.layer(self.head), [0], 0, 0)[1], np.eye(3)))
        # the part layer's own flag says nothing: it moves as its base layer does
        s.update_layer(self.sid, self.mouth, {"carry": True})
        s.update_layer(self.sid, self.head, {"carry": False})
        self.assertAlmostEqual(self.where(24)[0], 960, delta=1.0)

    def test_a_part_follows_the_placement_of_its_head_drawing(self):
        s = self.s
        head = self.drawings(self.head)[0]
        head["placement"] = [850.0, 280.0, 250.0, 250.0]                         # the person moved and shrank the head drawing: the part goes with it
        s.store.put("drawings", head)
        x, y, n = self.where(0)
        self.assertAlmostEqual(x, 850 + 250 * 160 / 300, delta=1.0)
        self.assertAlmostEqual(y, 280 + 250 * 195 / 300, delta=1.0)
        self.assertAlmostEqual(n, 40 * 30 * (250 / 300) ** 2, delta=60)
        self.assertTrue(np.allclose(self.quads(0)["mouth"], self.quads(0)["head"]))

    def test_a_part_is_shown_on_the_drawing_it_was_cut_from_only(self):
        s = self.s
        self.draw(self.head, 24, (200, 160, 120), self.HEAD, size=(300, 300))      # another head drawing, in the same place and facing the same way
        self.assertIsNotNone(self.where(20))                                        # still under the drawing at 0
        self.assertIsNone(self.where(24))                                           # the part is not cut from this one: it is not shown on it
        self.assertIsNone(self.where(40))
        shot, member = self.view()
        mouth = self.layer(self.mouth)
        self.assertIsNone(compose.face_stand(shot, member, mouth, self.layer(self.head), [0, 24], 0, 30))
        self.assertIsNone(compose.face_stand(shot, member, mouth, self.layer(self.head), [0, 24], None, 10))   # (one that says nothing is on none)
        self.part(self.mouth, 24, on=24, color=self.YELLOW, box=(100, 100, 140, 130))   # a part of its own for the new drawing
        x, y, n = self.where(30)
        self.assertAlmostEqual(x, 800 + 120, delta=1.0)
        self.assertAlmostEqual(y, 250 + 115, delta=1.0)
        self.assertIsNotNone(self.where(20))
        self.assertAlmostEqual(self.where(20)[0], 960, delta=1.0)                   # (the first is still where it was on its own head drawing)

    def test_a_part_that_is_a_reuse_follows_the_drawing_it_is_cut_from(self):
        s = self.s
        shot, member = self.view()
        root = self.drawings(self.mouth)[0]
        s._reuse_drawing(shot, self.layer(self.mouth), member, 6, root)
        again = self.drawings(self.mouth)[6]
        self.assertEqual((again["reuse_of"], again["blob"], again["face"]["on"], again["face"]["cut"]), (root["id"], root["blob"], 0, True))
        self.assertAlmostEqual(self.where(8)[0], 960, delta=1.0)

    def test_a_part_is_cut_to_the_outline_of_the_drawing_it_is_cut_from(self):
        s = self.s
        hole = Image.new("RGBA", (300, 300), (200, 160, 120, 255))
        hole.paste((0, 0, 0, 0), (0, 0, 150, 300))                               # nothing on the left half of the head drawing
        buf = io.BytesIO()
        hole.save(buf, "PNG")
        head = self.drawings(self.head)[0]
        head["blob"] = s.store.put_blob(buf.getvalue())
        s.store.put("drawings", head)
        self.part(self.mouth, 0, on=0, color=self.YELLOW, box=(100, 180, 200, 210))   # 800 + 100 .. 800 + 200: half of it over the hole
        x, y, n = self.where(0)
        self.assertAlmostEqual(n, 50 * 30, delta=120)
        ys, xs = np.nonzero(mask(compose.render_frame(s.store, s.shot(self.sid), 0, "final"), self.YELLOW))
        self.assertGreaterEqual(int(xs.min()), 949)                              # none of it where the head is not
        self.assertLessEqual(int(xs.max()), 1000)
        # a hidden head layer is nothing to cut to
        s.update_layer(self.sid, self.head, {"visible": False})
        self.assertAlmostEqual(self.where(0)[2], 100 * 30, delta=120)
        shot, member = self.view()
        self.assertIsNone(compose.face_stand(shot, member, self.layer(self.mouth), self.layer(self.head), [0], 0, 0)[2])

    def test_a_drawing_made_before_parts_were_cut_from_the_head_is_not_shown(self):
        s = self.s
        d = self.drawings(self.mouth)[0]
        d["face"] = {k: v for k, v in d["face"].items() if k != "cut"}              # (a patch on a canvas of its own, as parts were)
        s.store.put("drawings", d)
        self.assertIsNone(self.where(0))
        self.assertEqual(s.frame_states(self.sid)[self.mouth]["states"][0], "stale")   # and the strip says it is not in line

    def test_a_face_turned_away_in_the_head_drawing_is_not_shown(self):
        self.pose(0, root={"yaw": 180})                                             # the head drawing at 0 is the back of the head
        self.assertIsNone(self.where(0))
        self.assertIsNone(self.where(30))

    def test_in_the_animatic_no_part_is_shown_where_a_mannequin_stands_for_the_head_drawing(self):
        self.pose(24, root={"pos": [2.0, 0, 0.0]})                                  # a long way from the drawing at 0
        shot, member = self.view()
        mouth, head = self.layer(self.mouth), self.layer(self.head)
        final = compose.face_stand(shot, member, mouth, head, [0], 0, 24, animatic=False)
        self.assertEqual((final[0], final[2]["id"]), (0, self.head))                # the head drawing shows, and the part is cut to it
        self.assertIsNone(compose.face_stand(shot, member, mouth, head, [0], 0, 24, animatic=True))   # a mannequin stands in for it: nothing to cut from
        self.assertIsNotNone(compose.face_stand(shot, member, mouth, head, [0], 0, 0, animatic=True))

    def test_with_no_base_drawing_nothing_is_shown(self):
        shot, member = self.view()
        mouth = self.layer(self.mouth)
        self.assertIsNone(compose.face_stand(shot, member, mouth, None, [], 0, 24))
        self.assertIsNone(compose.face_stand(shot, member, mouth, self.layer(self.head), [], 0, 24))

    def test_a_part_sits_on_the_whole_figure_when_there_is_no_head_layer(self):
        s = self.s
        sam = s.add_cast(self.sid, self.mara["id"], name="Sam")
        mouth = s.add_part_layer(self.sid, sam["id"], "mouth")
        shot = s.shot(self.sid)
        layer = next(l for l in shot["layers"] if l["id"] == mouth["id"])
        base = faces.base_layer(shot, layer)
        self.assertEqual(base["id"], sam["layer_id"])                               # the whole-figure layer
        self.assertEqual(faces.base_layer(shot, next(l for l in shot["layers"] if l["id"] == self.eyes))["id"], self.head)   # (a head layer first)


@unittest.skipUnless(NODE, "node is not installed")
class CompositeTwinTest(FaceCase):
    """The browser compositor (web/js/compositor.js) under node, on a canvas that writes down what it is asked to draw: where each
    picture lands, and that a mouth or eyes part is painted on a canvas of its own and cut with the head drawing's picture
    (destination-in), where compose.render_frame places the same pictures (trace) and multiplies the part by the head's alpha."""

    SCRIPT = r"""
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const dir = process.env.JS;
const R = await import(pathToFileURL(dir + '/rig3d.js').href);
const spec = JSON.parse(readFileSync(0, 'utf8'));
await R.loadRig({ get: async () => spec.rig });

let log = [], made = 0;
const apply = (m, x, y) => [m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]];
class Ctx {
  constructor(name) { Object.assign(this, { name, m: [1, 0, 0, 1, 0, 0], stack: [], globalAlpha: 1, globalCompositeOperation: 'source-over', imageSmoothingEnabled: true, imageSmoothingQuality: 'high', fillStyle: '#000' }); }
  save() { this.stack.push([[...this.m], this.globalAlpha, this.globalCompositeOperation]); }
  restore() { const s = this.stack.pop(); if (s) [this.m, this.globalAlpha, this.globalCompositeOperation] = s; }
  getTransform() { const m = this.m; return { a: m[0], b: m[1], c: m[2], d: m[3], e: m[4], f: m[5] }; }
  setTransform(a, b, c, d, e, f) { this.m = [a, b, c, d, e, f]; }
  transform(a, b, c, d, e, f) { const p = this.m; this.m = [p[0] * a + p[2] * b, p[1] * a + p[3] * b, p[0] * c + p[2] * d, p[1] * c + p[3] * d, p[0] * e + p[2] * f + p[4], p[1] * e + p[3] * f + p[5]]; }
  drawImage(src, ...a) {
    const w = src.naturalWidth || src.width, h = src.naturalHeight || src.height;
    const r = a.length === 2 ? [a[0], a[1], w, h] : a.length === 4 ? a : a.slice(4);
    const quad = [[r[0], r[1]], [r[0] + r[2], r[1]], [r[0] + r[2], r[1] + r[3]], [r[0], r[1] + r[3]]].map(([x, y]) => apply(this.m, x, y));
    log.push({ ctx: this.name, op: this.globalCompositeOperation, alpha: this.globalAlpha, from: src.tag, quad });
  }
  beginPath() {} rect() {} clip() {} fillRect() {} clearRect() {}
}
globalThis.Image = class {
  set src(v) { this._src = v; this.naturalWidth = this.width = 32; this.naturalHeight = this.height = 32; this.tag = 'img:' + v; setTimeout(() => this.onload && this.onload(), 0); }
  get src() { return this._src; }
};
globalThis.document = { createElement: () => { const tag = 'canvas#' + ++made; const c = { tag, width: 0, height: 0, getContext() { return (c._ctx ||= new Ctx(tag)); } }; return c; } };

const C = await import(pathToFileURL(dir + '/compositor.js').href);
const comp = C.createCompositor({ webgl: false });
comp.preload(spec.shot, spec.drawings);
await new Promise((done) => setTimeout(done, 30));
const out = [];
for (const f of spec.frames) {
  log = [];
  const g = new Ctx('main');
  comp.render(g, spec.shot, f, { W: spec.shot.width, H: spec.shot.height, mode: 'final', drawings: spec.drawings, rig: R.rigDef(), pixelScale: 1 });
  out.push(log);
}
process.stdout.write(JSON.stringify(out));
"""

    def test_the_browser_places_and_cuts_the_parts_as_compose_does(self):
        s = self.s
        s.update_layer(self.sid, self.head, {"carry": True})
        self.pose(12, root={"pos": [0.3, 0, 0.0]})
        self.pose(36, root={"pos": [0.3, 0, 0.8]}, joints={"head": [0, 8, 0]})
        self.draw(self.head, 24, (200, 160, 120), [700, 200, 440, 440], size=(32, 32))     # a second head drawing, elsewhere and larger...
        self.draw(self.head, 40, (200, 160, 120), self.HEAD, size=(300, 300))              # ...and a third that has no parts yet
        for layer, color in ((self.mouth, (230, 230, 30)), (self.eyes, (30, 30, 200))):
            self.part(layer, 0, on=0, color=color)
            self.part(layer, 24, on=24, color=color, box=(4, 6, 20, 12))
        self.s.engine.stop()
        shot = s.shot(self.sid)
        frames = [0, 10, 20, 24, 30, 39, 44]
        spec = {"rig": json.loads(json.dumps(server._rig(None, {}, {}, {}, "user"))), "shot": shot, "frames": frames,
                "drawings": json.loads(json.dumps(s.store.list("drawings", shot_id=self.sid)))}
        env = dict(os.environ, JS=str(ROOT / "web" / "js"))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", self.SCRIPT], input=json.dumps(spec), env=env,
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, (run.stderr or run.stdout)[-1800:])
        got = json.loads(run.stdout)
        close = lambda a, b: all(abs(p - q) < 1e-6 for u, v in zip(a, b) for p, q in zip(u, v))   # noqa: E731
        checked = 0
        for f, log in zip(frames, got):
            trace = []
            compose.render_frame(s.store, shot, f, "final", trace=trace)
            imgs = [d for d in log if d["from"].startswith("img:")]
            self.assertEqual({t["layer"]["part"] for t in trace}, {"head"} if f == 44 else {"head", "eyes", "mouth"}, f)   # (no part is cut from the head drawing of 40)
            head = next(x for x in trace if x["layer"]["id"] == self.head)
            for t in trace:
                match = [d for d in imgs if close(d["quad"], t["quad"])]
                self.assertTrue(match, (f, t["layer"]["name"], t["quad"]))           # the browser puts the picture where compose does
                if t["layer"]["part"] not in rig.FACE_PARTS:
                    continue
                self.assertTrue(close(t["quad"], head["quad"]), (f, t["layer"]["name"]))   # ...which is where the head drawing goes, carried or not
                self.assertEqual(t["clip"], self.head, f)                            # compose cuts the part to the head layer's picture...
                cut = [d for d in match if any(c["op"] == "destination-in" and c["ctx"] == d["ctx"] for c in log[log.index(d) + 1:])]   # ...and so does the browser:
                self.assertTrue(cut, (f, t["layer"]["name"]))                         # the part's canvas is cut (destination-in) with the picture on another canvas
                at = log.index(cut[0])
                cuts = [d for d in log[at + 1:] if d["op"] == "destination-in" and d["ctx"] == cut[0]["ctx"]]
                base = [d for d in log[:at] if d["ctx"] == cuts[0]["from"] and d["from"].startswith("img:")]
                self.assertTrue(base, (f, t["layer"]["name"]))
                self.assertTrue(close(base[-1]["quad"], head["quad"]), (f, base[-1]["quad"], head["quad"]))   # (the canvas holds the head's picture)
                checked += 1
            for d in imgs:                                                           # nothing is drawn that compose does not draw
                self.assertTrue(any(close(d["quad"], t["quad"]) for t in trace), (f, d["quad"]))
        self.assertEqual(checked, 2 * (len(frames) - 1))
        # the head layer carried: the part on the head drawing of 0 moved with it at 20, and the one on the drawing of 24 is elsewhere again
        def quads(f):
            tr = []
            compose.render_frame(s.store, shot, f, "final", trace=tr)
            return {t["layer"]["part"]: t["quad"] for t in tr}
        q = {f: quads(f) for f in (0, 20, 30)}
        self.assertFalse(close(q[0]["mouth"], q[20]["mouth"]))
        self.assertFalse(close(q[20]["mouth"], q[30]["mouth"]))


class BlinkTest(FaceCase):
    """A cast member's blinks and the natural schedule."""

    def test_blinks_are_set_checked_and_reported(self):
        s = self.s
        m = s.update_cast(self.sid, self.cid, {"blinks": [30, 10, 10, 11.6]})
        self.assertEqual(m["blinks"], [10, 12, 30])
        self.assertEqual(s.shot_summary(self.sid)["cast"][0]["blinks"], [10, 12, 30])
        for bad in ([-1], [48], ["soon"], "often", 3):
            with self.assertRaises(StudioError, msg=bad):
                s.update_cast(self.sid, self.cid, {"blinks": bad})
        self.assertEqual(s.update_cast(self.sid, self.cid, {"blinks": []})["blinks"], [])
        self.assertNotIn("blinks", s.shot_summary(self.sid)["cast"][0])

    def test_natural_blinks_every_two_to_five_seconds_and_with_a_head_turn(self):
        s = self.s
        s.update_shot(self.sid, {"duration": 480})                                        # twenty seconds
        shot, member = self.view()
        still = (shot, member)
        a = faces.blink_schedule(shot, member)
        self.assertEqual(a, faces.blink_schedule(shot, member))                           # the same every time...
        self.assertNotEqual(a, faces.blink_schedule(shot, member, seed=4))                # ...unless asked for another
        gaps = [(y - x) / 24 for x, y in zip(a, a[1:])]
        self.assertTrue(all(2.0 - 0.05 <= g <= 5.0 + 0.05 for g in gaps), gaps)
        self.assertGreaterEqual(len(a), 4)
        self.assertLessEqual(a[-1], 480 - 3)
        m = s.update_cast(self.sid, self.cid, {"blinks": "auto"})
        self.assertEqual(m["blinks"], a)
        # a turn of the head is a blink: she looks away and back (a quarter turn in half a second)
        self.pose(188, joints={"neck": [0, 0, 0], "head": [0, 0, 0]})
        self.pose(200, joints={"neck": [0, 40, 0], "head": [0, 25, 0]})
        shot, member = self.view()
        turned = faces.blink_schedule(shot, member)
        self.assertTrue(any(188 <= b <= 200 for b in turned), turned)
        # (it is the turn's: a natural schedule, whose gaps are random from the member's id, may happen to blink there too, so the proof
        # is made with a seed whose blinks keep clear of those frames: without the turn it has none there, with it it has one)
        clear = next(n for n in range(100) if not any(188 <= b <= 200 for b in faces.blink_schedule(*still, seed=n)))
        self.assertTrue(any(188 <= b <= 200 for b in faces.blink_schedule(shot, member, seed=clear)))
        self.assertTrue(all(abs(x - y) > 12 for x, y in zip(turned, turned[1:])))         # (never two within half a second)

    def test_even_a_short_shot_has_a_natural_blink(self):
        shot, member = self.view()
        for n in (4, 12, 30, 48):
            blinks = faces.blink_schedule(dict(shot, duration=n), member)
            self.assertTrue(blinks and all(0 <= b <= n - 3 for b in blinks), (n, blinks))     # (a blink is two frames: it ends inside the shot)
        self.assertEqual(faces.blink_schedule(dict(shot, duration=3), member), [])           # no room for one

    def test_blinks_do_not_ask_for_the_previs_again(self):
        from animator import previs
        before = previs.fingerprint(self.s.store.get("shots", self.sid))
        self.s.update_cast(self.sid, self.cid, {"blinks": [10, 30]})
        self.assertEqual(previs.fingerprint(self.s.store.get("shots", self.sid)), before)   # (a detail of the performance, like the sound)
        self.pose(12, joints={"head": [0, 5, 0]})
        self.assertNotEqual(previs.fingerprint(self.s.store.get("shots", self.sid))["parts"]["poses"], before["parts"]["poses"])

    def test_blinks_of_a_scene_follow_the_shot_they_are_seen_in(self):
        s = self.s
        scene = s.scene_from_shot(self.sid)
        cam = scene["cameras"][0]["id"]
        s.set_cuts(scene["id"], [{"camera_id": cam, "start": 0, "end": 24}, {"camera_id": cam, "start": 24, "end": 48}])
        second = next(sh for sh in s.store.list("shots") if (sh.get("scene") or {}).get("start") == 24)
        s.update_cast(second["id"], self.cid, {"blinks": [5]})
        self.assertEqual(s.store.get("scenes", scene["id"])["cast"][0]["blinks"], [29])   # scene frames
        self.assertEqual(s.shot(second["id"])["cast"][0]["blinks"], [5])
        first = s.shot(self.sid)
        self.assertEqual(first["cast"][0]["blinks"], [29])                                 # (out of this shot's frames, but kept)
        s.update_cast(self.sid, self.cid, {"blinks": [3]})
        self.assertEqual(sorted(s.store.get("scenes", scene["id"])["cast"][0]["blinks"]), [3, 29])
        self.assertEqual(s.shot(second["id"])["cast"][0]["blinks"], [-21, 5])


class FaceEdgesTest(FaceCase):
    """What a face layer is not: a silhouette to conform to, a body, a thing to leave behind."""

    def test_a_face_cel_is_not_registered(self):
        s = self.s
        with self.assertRaises(StudioError) as err:
            s.reregister(self.sid, self.mouth)
        self.assertIn("cut from the head drawing", str(err.exception))
        s.reregister(self.sid, self.head)                                                  # the others are as they were
        head = {"kind": "head", "joint": "head"}
        bone = {"kind": "bone", "joint": "r_elbow"}
        for part in ("head", "eyes", "mouth"):
            self.assertTrue(rig.in_part(head, part) and not rig.in_part(bone, part), part)  # a face part lives on the head
        self.assertTrue(rig.in_part(bone, "body") and not rig.in_part(head, "body"))
        shot, member = self.view()
        self.assertEqual(rig.screen_bounds(shot, member, 0, 1920, 1080, "mouth"), rig.screen_bounds(shot, member, 0, 1920, 1080, "head"))

    def test_a_face_layer_can_be_deleted_and_the_others_cannot(self):
        s = self.s
        self.say()
        s.fill_motion(self.sid, self.mouth)
        self.assertTrue(s.list_jobs(shot_id=self.sid))
        s.delete_layer(self.sid, self.mouth)
        self.assertNotIn("mouth", {l.get("part") for l in s.shot(self.sid)["layers"]})
        self.assertEqual(s.drawings(self.sid, self.mouth), [])
        self.assertEqual([j["status"] for j in s.list_jobs(shot_id=self.sid) if j.get("layer_id") == self.mouth], ["cancelled"] * 5)
        for layer in (self.body, self.head):                                               # (the head and the body go with the character)
            with self.assertRaises(StudioError):
                s.delete_layer(self.sid, layer)
        s.add_part_layer(self.sid, self.cid, "mouth")                                      # and it can come back, in its place
        self.assertEqual([l.get("part") for l in s.shot(self.sid)["layers"] if l.get("cast_id") == self.cid], ["body", "head", "eyes", "mouth"])

    def test_the_rig_overlay_has_no_mannequin_for_a_face_cel(self):
        from unittest import mock
        s = self.s
        shot, member = self.view()
        with mock.patch.object(compose, "_stand_in", wraps=compose._stand_in) as stand:
            compose.render_frame(s.store, shot, 0, "final", size=(320, 180), rig=0.4)
        self.assertEqual(stand.call_count, 2)                                              # the body's and the head's, not the eyes' and the mouth's


class FaceMcpTest(StudioCase):
    """The director's hands: split a character, give it blinks and plan its face, through the MCP server and the HTTP routes."""

    def test_a_director_splits_blinks_and_plans_a_face(self):
        c, s = self.mcp, self.studio
        mara = c.data("library_create", kind="character", name="Mara", description="courier")
        for v in VIEWS:
            s.import_view(mara["id"], v, png())
        project = c.data("project_create", name="Pilot")
        shot = c.data("shot_create", project_id=project["id"], name="Talk", seconds=2)
        cast = c.data("cast_add", shot_id=shot["id"], asset_id=mara["id"])
        s.update_settings({"queue_paused": True, "require_previs": False})
        head = c.data("part_layer", shot_id=shot["id"], cast_id=cast["id"], part="head")
        mouth = c.data("part_layer", shot_id=shot["id"], cast_id=cast["id"], part="mouth")
        eyes = c.data("part_layer", shot_id=shot["id"], cast_id=cast["id"], part="eyes")
        self.assertEqual([x["part"] for x in (head, mouth, eyes)], ["head", "mouth", "eyes"])
        again = c.call("part_layer", shot_id=shot["id"], cast_id=cast["id"], part="mouth")
        self.assertTrue(again["isError"])
        self.assertIn("already has a mouth layer", again["content"][0]["text"])
        # a face is drawn on the head: refused until the head has a drawing
        early = c.call("draw_key", shot_id=shot["id"], layer_id=mouth["id"], frame=0)
        self.assertTrue(early["isError"] and "head first" in early["content"][0]["text"], early)
        d = s._new_drawing(s.shot(shot["id"]), s._layer(s.shot(shot["id"]), head["id"]), 0, "key")
        d.update({"blob": s.store.put_blob(png()), "status": "approved", "placement": [800, 250, 300, 300]})
        s.store.put("drawings", d)
        # blinks: by frames, naturally, and checked
        out = c.data("cast_update", shot_id=shot["id"], cast_id=cast["id"], blinks=[20, 8])
        self.assertEqual(out["blinks"], [8, 20])
        self.assertTrue(c.call("cast_update", shot_id=shot["id"], cast_id=cast["id"], blinks=[500])["isError"])
        natural = c.data("cast_update", shot_id=shot["id"], cast_id=cast["id"], auto_blinks=True)
        self.assertTrue(natural["blinks"] and natural["blinks"] != [8, 20])
        summary = c.data("shot_get", shot_id=shot["id"])
        self.assertEqual([l.get("part") for l in summary["layers"] if l["kind"] == "cel"], ["body", "head", "eyes", "mouth"])
        self.assertEqual(summary["cast"][0]["blinks"], natural["blinks"])
        # fill_motion plans a face layer: a drawing where it changes, reusing what is drawn; draw_key and plan_inbetweens work too
        c.data("cast_update", shot_id=shot["id"], cast_id=cast["id"], blinks=[10, 30])
        r = c.data("fill_motion", shot_id=shot["id"], layer_id=eyes["id"])
        self.assertEqual(len(r["jobs"]), 2)                                                # open, and shut: every other blink is the same picture
        self.assertEqual(r["reused"], [12, 30, 32])
        stretch = c.data("plan_inbetweens", shot_id=shot["id"], layer_id=mouth["id"], start=0, end=40)
        self.assertEqual((stretch["frames"], stretch["reused"], stretch["order"]), ([0], [], []))   # (nobody speaks: one mouth)
        job = c.data("draw_key", shot_id=shot["id"], layer_id=eyes["id"], frame=10)
        self.assertIn("eyes", job["title"])
        report = c.data("shot_qa", shot_id=shot["id"])
        self.assertEqual(report[f"Mara · eyes"]["part"], "eyes")
        self.assertTrue(c.call("layer_reregister", shot_id=shot["id"], layer_id=mouth["id"])["isError"])
        c.data("layer_delete", shot_id=shot["id"], layer_id=mouth["id"])
        self.assertNotIn("mouth", [l.get("part") for l in c.data("shot_get", shot_id=shot["id"])["layers"]])


class FaceToolsTest(FaceCase):
    def test_the_routes_and_the_manual_know_the_new_parts(self):
        from animator import mcp
        part = mcp.TOOLS["part_layer"]["def"]["inputSchema"]["properties"]["part"]
        self.assertEqual(set(part["enum"]), {"head", "eyes", "mouth"})
        self.assertIn("blinks", mcp.TOOLS["cast_update"]["def"]["inputSchema"]["properties"])
        r = server._rig(None, {}, {}, {}, "user")
        self.assertEqual(r["face"]["parts"], ("eyes", "mouth"))
        self.assertEqual(r["face"]["order"], ("body", "head", "eyes", "mouth"))
        shot = self.s.shot_summary(self.sid)
        self.assertEqual([l.get("part") for l in shot["layers"] if l["kind"] == "cel"], ["body", "head", "eyes", "mouth"])



class SceneFaceTest(FaceCase):
    """A shot cut from a scene sees its sound, blinks and pose keys in its own frames, so its face layers plan there."""

    def test_a_shot_cut_from_a_scene_plans_in_its_own_frames(self):
        s = self.s
        self.say(start=30)                                    # scene frame 30: frame 6 of the second cut
        s.update_cast(self.sid, self.cid, {"blinks": [34]})
        scene = s.scene_from_shot(self.sid)
        cam = scene["cameras"][0]["id"]
        s.set_cuts(scene["id"], [{"camera_id": cam, "start": 0, "end": 24}, {"camera_id": cam, "start": 24, "end": 48}])
        second = next(sh for sh in s.store.list("shots") if (sh.get("scene") or {}).get("start") == 24)
        s.add_part_layer(second["id"], self.cid, "head")
        mouth = s.add_part_layer(second["id"], self.cid, "mouth")
        eyes = s.add_part_layer(second["id"], self.cid, "eyes")
        view = s.shot(second["id"])
        member = view["cast"][0]
        self.assertEqual(member["blinks"], [10])
        layer = next(l for l in view["layers"] if l["id"] == mouth["id"])
        self.assertEqual(qa.needed_frames(s.store, view, layer, member), [0, 6, 10, 12, 16, 18, 22])      # the line, from frame 6 of this cut
        layer = next(l for l in view["layers"] if l["id"] == eyes["id"])
        self.assertEqual(qa.needed_frames(s.store, view, layer, member), [0, 10, 12])                      # the blink, at 34 - 24
        first = s.shot(self.sid)
        layer = next(l for l in first["layers"] if l["id"] == self.mouth)
        self.assertEqual(qa.needed_frames(s.store, first, layer, first["cast"][0]), [0])                    # the first cut hears nothing


class FrameStatesTest(FaceCase):
    """GET /api/shots/{id}/frames for a face layer: the strip says what each frame wants and which drawing answers it."""

    def test_the_strip_says_what_each_frame_wants_and_shows(self):
        s = self.s
        self.say()
        r = s.fill_motion(self.sid, self.mouth)
        waiting = s.frame_states(self.sid)[self.mouth]
        self.assertEqual(waiting["states"][0], "waiting")                                 # a drawing is asked for at frame 0
        self.assertIn(waiting["states"][16], ("waiting", "queued", "review", "running"))   # a reused picture waits for its source's job
        self.assertEqual(waiting["jobs"][16], waiting["jobs"][10])
        for job_id in r["jobs"]:
            self.finish(job_id)
        st = s.frame_states(self.sid)[self.mouth]
        self.assertEqual(st["want"][:5], [[0, "rest"], [6, "closed"], [10, "wide"], [12, "round"], [16, "wide"]])
        self.assertEqual(st["want"], st["shows"])                                          # every frame shows what it wants
        self.assertEqual(set(st["states"]) - {"drawn", "held"}, set())
        self.assertEqual(st["states"][10], "drawn")
        self.assertEqual(st["states"][11], "held")
        # the voice changes after the drawings were made: what they show is no longer what the frames want
        self.say(frames=["round"] * 24)
        st = s.frame_states(self.sid)[self.mouth]
        self.assertEqual(st["states"][10], "stale")
        self.assertEqual(st["states"][16], "stale")                                        # (a reused 'wide', and 'round' is wanted)
        self.assertEqual(st["states"][12], "drawn")                                        # (round was drawn: this one is right)
        self.assertEqual(st["states"][13], "held")
        label = lambda changes, f: [name for a, name in changes if a <= f][-1]          # (the label in force at a frame)
        self.assertEqual(label(st["want"], 12), "round")
        self.assertEqual(label(st["shows"], 10), "wide")
        # she turns her back at frame 20 and the head is drawn from behind at 24: the strip has nothing there, and wants nothing
        self.pose(20, root={"yaw": 180})
        self.pose(47, root={"yaw": 180})
        st = s.frame_states(self.sid)[self.mouth]
        self.assertEqual(st["states"][40], "held")                                         # (the head drawing at 0 still holds: the parts are on it)
        self.draw(self.head, 24, (60, 40, 30), [800, 250, 300, 300])
        st = s.frame_states(self.sid)[self.mouth]
        self.assertEqual(st["states"][40], "empty")
        self.assertLess(st["want"][-1][0], 24)                                             # (nothing is wanted once the back of the head shows)
        self.assertIsNone(st["shows"][-1][1])

    def test_the_strip_flags_a_part_cut_from_another_head_drawing(self):
        s = self.s
        r = s.fill_motion(self.sid, self.mouth)
        self.finish(r["jobs"][0])
        st = s.frame_states(self.sid)[self.mouth]
        self.assertEqual(set(st["states"]), {"drawn", "held"})
        self.pose(24, joints={"head": [0, 30, 0], "neck": [0, 20, 0]})
        self.assertEqual(set(s.frame_states(self.sid)[self.mouth]["states"]), {"drawn", "held"})   # the head drawing holds: so do the parts
        self.draw(self.head, 24, (200, 160, 120), self.HEAD, size=(300, 300))                  # another head drawing (at 50 degrees)
        st = s.frame_states(self.sid)[self.mouth]
        self.assertEqual(st["states"][23], "held")
        self.assertEqual(st["states"][24], "stale")                                         # the mouth is cut from another head drawing: not shown here
        self.assertEqual(st["states"][47], "stale")
        self.assertEqual(s.frame_states(self.sid)[self.eyes]["states"][47], "empty")        # (no eyes drawn yet: nothing to be out of line)
        self.part(self.mouth, 24, on=24)                                                    # a part cut from it, and the strip is in line again
        st = s.frame_states(self.sid)[self.mouth]
        self.assertEqual((st["states"][24], st["states"][30], st["states"][47]), ("drawn", "held", "held"))
        self.assertNotIn("stale", st["states"])

    def test_other_layers_are_as_they_were(self):
        s = self.s
        st = s.frame_states(self.sid)
        self.assertNotIn("want", st[self.head])
        self.assertNotIn("want", st[self.body])
        self.assertEqual(st[self.head]["states"][0], "drawn")
        self.assertEqual(st[self.head]["states"][5], "held")
        self.assertIn("want", st[self.mouth])


class EngineFaceTest(FaceCase):
    """A mouth job through the real engine against the offline fake Codex, which answers an edit crop with the same picture drifted a few
    pixels and the marked area painted red: the picture under the feathered mark, in the head drawing's pixels and with its placement, and
    shared by every frame that shows it."""

    def setUp(self):
        super().setUp()
        s = self.s
        s.update_settings({"queue_paused": False, "codex_command": FAKE, "review_policy": {**s.settings()["review_policy"], "key": "auto"}})

    def test_a_line_is_drawn_and_every_frame_gets_its_mouth(self):
        s = self.s
        self.say()
        r = s.fill_motion(self.sid, self.mouth)
        drain(s.engine, timeout=240)                                                       # (the crops are rendered: slow on a busy machine)
        jobs = [s._get("jobs", j) for j in r["jobs"]]
        self.assertEqual([j["status"] for j in jobs], ["approved"] * 5, [j.get("error") for j in jobs])
        head = self.drawings(self.head)[0]
        res = jobs[0]["result"]
        self.assertNotIn("registration", res)                                              # no silhouette to conform it to
        self.assertEqual(res["placement"], head["placement"])                              # the head drawing's place...
        self.assertTrue(res["edit"]["raw_blob"] and res["edit"]["raw_blob"] != res["blob"])   # (the model's answer is kept as it came)
        part = np.asarray(Image.open(s.store.blob_path(res["blob"])).convert("RGBA"))
        self.assertEqual(part.shape[:2], (300, 300))                                       # ...and its pixels
        mask = np.asarray(Image.open(s.store.blob_path(res["edit"]["mask"])).convert("L")) > 127
        x0, y0, x1, y1 = res["edit"]["band"]
        outside = np.ones(mask.shape, bool)
        outside[y0:y1, x0:x1] = False
        self.assertEqual(int(part[..., 3][outside].sum()), 0)                              # nothing outside the feather band
        red = (abs(part[..., 0].astype(int) - 200) < 4) & (abs(part[..., 1].astype(int) - 40) < 4)
        here = mask & (part[..., 3] > 0)
        self.assertGreater(int(here.sum()), 0.9 * int(mask.sum()))                         # the marked area is in the part...
        self.assertGreater(float(red[here].mean()), 0.6)                                   # ...and is mostly what the model painted there (it drifted a pixel)
        docs = self.drawings(self.mouth)
        self.assertEqual(sorted(docs), [0, 6, 10, 12, 16, 18, 22, 24, 30])
        self.assertTrue(all(d["status"] == "approved" and d["blob"] for d in docs.values()), {f: d["status"] for f, d in docs.items()})
        self.assertEqual(docs[16]["blob"], docs[10]["blob"])
        self.assertEqual(docs[16]["face"]["key"], "wide")
        self.assertEqual(docs[10]["face"]["frame"], 10)
        self.assertEqual(docs[10]["placement"], head["placement"])
        self.assertEqual(docs[10]["made_from"]["ends"][0]["drawing"], head["id"])          # made from the head drawing it is cut from
        # drawn, they show: at frame 16 the head drawing's own skin, and where the mouth is the model's red
        shot, member = self.view()
        img = np.asarray(compose.render_frame(s.store, shot, 16, "final")).astype(int)
        bare = {**shot, "layers": [l for l in shot["layers"] if l.get("part") != "mouth"]}
        head_only = np.asarray(compose.render_frame(s.store, bare, 16, "final")).astype(int)
        shown = (abs(img - (200, 40, 40)).sum(axis=2) < 40)                                  # (the feather mixes the red with the skin at the edge)
        self.assertGreater(int(shown.sum()), 0.3 * int(mask.sum()))
        away = np.ones(shown.shape, bool)                                                  # (the head drawing's pixels are the frame's here, from (800, 250))
        away[y0 + 250:y1 + 250, x0 + 800:x1 + 800] = False
        self.assertTrue((img[away] == head_only[away]).all())                              # outside the band the composite is the head drawing's
        notes = compose._face_notes(s.store, self.sid, self.mouth, None)
        self.assertEqual({n["on"] for n in notes.values()}, {0})                           # all of them cut from the head drawing at 0
        self.assertTrue(all(n["cut"] for n in notes.values()))
        self.assertEqual({f: d["made_for"] for f, d in docs.items() if d["made_for"] != f}, {16: 10, 22: 10, 18: 6, 30: 0})   # (the frame each was made for)


class CutoutTest(unittest.TestCase):
    def pictures(self):
        base = Image.new("RGBA", (200, 120), (200, 160, 120, 255))
        d = ImageDraw.Draw(base)
        d.line([(0, 20), (199, 90)], fill=(30, 20, 20, 255), width=3)
        d.ellipse([20, 60, 70, 100], fill=(90, 50, 50, 255))
        new = base.copy()
        ImageDraw.Draw(new).ellipse([80, 40, 120, 80], fill=(200, 40, 40, 255))
        mask = Image.new("L", (200, 120), 0)
        ImageDraw.Draw(mask).rectangle([60, 30, 140, 90], fill=255)
        return base, new, mask

    def test_laid_over_the_drawing_it_is_what_composite_makes_and_nothing_else(self):
        base, new, mask = self.pictures()
        part, band = regions.cutout(new, mask, 3.0)
        out, band2 = regions.composite(base, new, mask, 3.0)
        self.assertEqual((part.size, band), (base.size, band2))
        over = Image.alpha_composite(base, part)
        self.assertLessEqual(int(np.abs(np.asarray(over, int) - np.asarray(out, int)).max()), 1)   # (what composite makes, to the rounding)
        x0, y0, x1, y1 = band
        a = np.asarray(part)[..., 3]
        outside = np.ones(a.shape, bool)
        outside[y0:y1, x0:x1] = False
        self.assertEqual(int(a[outside].sum()), 0)                                         # transparent beyond the feather
        self.assertTrue((np.asarray(over)[outside] == np.asarray(base)[outside]).all())    # so the drawing's own bytes are left there
        self.assertEqual(int(a[60, 100]), 255)                                             # opaque in the middle of the mark
        self.assertTrue(0 < int(a[30, 100]) < 255)                                         # half at its edge

    def test_it_is_as_transparent_as_the_model_picture_and_as_far_as_that_reaches(self):
        base, new, mask = self.pictures()
        hole = np.asarray(new).copy()
        hole[:, :100, 3] = 0                                                               # the model's answer has nothing on the left half
        part, _band = regions.cutout(Image.fromarray(hole, "RGBA"), mask, 3.0)
        a = np.asarray(part)[..., 3]
        self.assertEqual(int(a[:, :99].sum()), 0)
        self.assertEqual(int(a[60, 120]), 255)
        valid = np.ones((120, 200), np.float32)
        valid[:, 110:] = 0                                                                 # ...or that did not reach the right (a drifted crop)
        part, _band = regions.cutout(new, mask, 3.0, valid)
        self.assertEqual(int(np.asarray(part)[..., 3][:, 111:].sum()), 0)
        part, band = regions.cutout(new, Image.new("L", (200, 120), 0), 3.0)
        self.assertEqual((band, part.getbbox()), (None, None))                             # an empty mark makes nothing


class SeesFaceWordsTest(unittest.TestCase):
    def test_the_new_labels_are_explained(self):
        for label, kind in (("EDIT CROP of Mara, frame 10: the exact picture to edit, cut from the approved head drawing of frame 0, on the flat key colour", "edit_crop"),
                            ("MASK of the edit, for reading only (never draw it): white is the only area to change", "edit_mask"),
                            ("MOUTH SHAPES of Mara (labeled): this frame's mouth is “wide”: draw exactly that shape", "mouths"),
                            ("EXPRESSION SHEET of Mara: how this face looks in each expression. Calm eyes and brows", "expressions"),
                            ("HANDS of Mara in common poses (labeled): the same hands, five fingers each", "hands"),
                            ("The character's head drawing on its own layer (frame 0), already positioned", "part")):
            d = sees.describe_image(label)
            self.assertEqual(d["kind"], kind, label)
            self.assertNotIn("{", d["why"])
        self.assertTrue(sees.describe_image("MASK of the edit, for reading only")["reading_only"])
        self.assertNotIn("face_area", sees.kind_names())                                   # (the mannequin's face area is gone with the mannequin)
        parts = sees.prompt_parts("Edit only inside the marked area: the mouth in the shape “wide”.\n\nFACE ON SEPARATE CELS: x\n\nMouth (lip sync: speaking): wide.")
        self.assertEqual([p["title"] for p in parts], ["The job", "Face drawn on cels of its own", "Mouth shape (lip sync)"])


@unittest.skipUnless(NODE, "node is not installed")
class FaceInterfaceTest(unittest.TestCase):
    """What the browser decides about face layers, offline under node: the blinks of the mannequin (the same rule as faces.py),
    the words, the timeline's rows and their tooltips."""

    SCRIPT = r"""
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const dir = process.env.JS + '/';
const load = (n) => import(pathToFileURL(dir + n).href);
const F = await load('faces.js');
const TM = await load('timeline-model.js');
const TF = await load('timeline-frames.js');
const spec = JSON.parse(readFileSync(0, 'utf8'));

// 1. the same blinks as the studio's
for (const [blinks, f, step, want] of spec.blinks) assert.equal(F.blinkingAt({ blinks }, f, step), want, JSON.stringify([blinks, f, step]));
assert.deepEqual(F.eyesAt({ cast: [{ id: 'c1', blinks: [10] }, { id: 'c2' }] }, 11), { c1: 'blink' });
assert.deepEqual(F.eyesAt({ cast: [{ id: 'c1', blinks: [10] }] }, 13), {});
assert.equal(F.eyesAt({ cast: [{ id: 'c1' }] }, 11), undefined, 'nobody blinks in this shot: the mannequin draws as it always did');

// 2. the words and the helpers
assert.equal(F.labelAt([[0, 'rest'], [6, 'closed'], [10, 'wide']], 7), 'closed');
assert.equal(F.labelAt([[0, 'rest'], [6, 'closed']], 6), 'closed');
assert.equal(F.labelAt([[4, 'rest']], 3), null);
assert.equal(F.labelAt(undefined, 3), null);
assert.ok(F.isFace({ part: 'mouth' }) && F.isFace({ part: 'eyes' }) && !F.isFace({ part: 'head' }) && !F.isFace({}));
assert.deepEqual(F.PART_ORDER, spec.order);
assert.deepEqual([...F.partsOf({ layers: [{ kind: 'cel', cast_id: 'c1', part: 'body' }, { kind: 'cel', cast_id: 'c1', part: 'mouth' }, { kind: 'cel', cast_id: 'c2', part: 'head' }] }, 'c1')].sort(), ['body', 'mouth']);
assert.equal(F.SPLIT_HINT, 'The body and head hold; only the mouth and eyes are redrawn.');

// 3. the timeline: a row for each cel with what it shows
const drawing = (id, layer, frame, extra = {}) => ({ id, layer_id: layer, frame, origin: 'key', status: 'approved', blob: 'b'.repeat(64), ...extra });
const shot = { id: 's', name: 'S', duration: 48, fps: 24, width: 1920, height: 1080, objects: [], camera: { keys: [] }, camera3d: { keys: [] },
  cast: [{ id: 'c1', name: 'Mara', keys: [], blinks: [10] }],
  layers: [{ id: 'body', kind: 'cel', name: 'Mara', cast_id: 'c1', part: 'body', transform: {}, step: 2 }, { id: 'head', kind: 'cel', name: 'Mara · head', cast_id: 'c1', part: 'head', transform: {}, step: 2 },
    { id: 'eyes', kind: 'cel', name: 'Mara · eyes', cast_id: 'c1', part: 'eyes', transform: {}, step: 2 }, { id: 'mouth', kind: 'cel', name: 'Mara · mouth', cast_id: 'c1', part: 'mouth', transform: {}, step: 2 }] };
const drawings = [drawing('d1', 'mouth', 0, { face: { label: 'rest', key: 'rest' }, made_for: 0 }), drawing('d2', 'mouth', 6, { face: { label: 'closed', key: 'closed' }, made_for: 6 }),
  drawing('d3', 'mouth', 10, { face: { label: 'wide · smiling', key: 'wide|smiling' }, made_for: 10 }),
  drawing('d4', 'mouth', 16, { origin: 'reuse', reuse_of: 'd3', face: { label: 'wide · smiling', key: 'wide|smiling' }, made_for: 10 }), drawing('h1', 'head', 0)];
const frames = { mouth: { name: 'Mara · mouth', states: Array.from({ length: 48 }, (_, f) => (f === 11 ? 'stale' : 'held')), jobs: {},
  want: [[0, 'rest'], [6, 'closed'], [10, 'round']], shows: [[0, 'rest'], [6, 'closed'], [10, 'wide · smiling'], [16, 'wide · smiling']] } };
const state = { shot, jobs: [], drawings, frames, selection: {}, scene: null };
const M = TM.buildModel(state);
const rows = Object.fromEntries(M.rows.filter((r) => r.layer).map((r) => [r.id, r]));
assert.deepEqual(M.rows.filter((r) => r.layer).map((r) => r.id), ['mouth', 'eyes', 'head', 'body'], 'top-most first, as stacked');
assert.equal(rows.mouth.face, true); assert.equal(rows.eyes.face, true); assert.ok(!rows.head.face && !rows.body.face);
assert.deepEqual(rows.mouth.runs.map((r) => [r.a, r.b, r.src]), [[1, 5, 0], [7, 9, 6], [11, 15, 10], [17, 47, 16]]);
const geo = new TM.Geo(); geo.duration = 48; geo.ppf = 10; geo.viewW = 800; geo.viewH = 400;
const at = (row, f, dy) => TM.hitTest(M, geo, geo.cx(f), TM.RULER_H + row.y + dy);
const cell = TM.lanes(rows.mouth).cells;
let tip = TM.describe(at(rows.mouth, 6, cell), M, state);
assert.deepEqual([tip.lines[0]], ['Mouth “closed” · Key drawing']);
tip = TM.describe(at(rows.mouth, 16, cell), M, state);
assert.match(tip.lines[0], /^Mouth “wide · smiling” — the picture drawn for frame 10, shown again here$/);
tip = TM.describe(at(rows.mouth, 12, cell), M, state);
assert.match(tip.lines.join('\n'), /Hold: the approved mouth “wide · smiling”, the drawing from frame 10 stays on screen/);
// the strip says what the frame wants and shows
const strip = TM.lanes(rows.mouth).strip;
tip = TM.describe(at(rows.mouth, 11, strip), M, state);
assert.equal(tip.title.startsWith('Mara'), true);
assert.match(tip.lines.join('\n'), /Mouth wanted: round/);
assert.match(tip.lines.join('\n'), /Mouth shown: wide · smiling \(the drawing from frame 10\) — not the one wanted/);
tip = TM.describe(at(rows.mouth, 7, strip), M, state);
assert.match(tip.lines.join('\n'), /Mouth wanted: closed/);
assert.doesNotMatch(tip.lines.join('\n'), /not the one wanted/);
// ... and the body, head and eyes rows are told in their own words
assert.match(TM.describe(at(rows.head, 3, TM.lanes(rows.head).cells), M, state).lines.join('\n'), /Hold|No drawing here/);
console.log('ok');
"""

    def test_the_interface_decides_as_it_should(self):
        cases = []
        rnd = random.Random(3)
        for _ in range(60):
            blinks = sorted({rnd.randrange(0, 40) for _ in range(rnd.randrange(0, 4))})
            f, step = rnd.randrange(-2, 44), rnd.choice([1, 2, 3, 4])
            cases.append([blinks, f, step, faces.blinking({"blinks": blinks}, f, step)])
        spec = {"blinks": cases, "order": list(rig.PART_ORDER)}
        env = dict(os.environ, JS=str(ROOT / "web" / "js"))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", self.SCRIPT], input=json.dumps(spec), env=env,
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, (run.stderr or run.stdout)[-1800:])
        self.assertIn("ok", run.stdout)


class FaceReportTest(FaceCase):
    """shot_qa: do the frames of a mouth or eyes layer show the shape they want?"""

    def test_the_report_counts_what_is_wrong(self):
        s = self.s
        self.say()
        for layer in (self.mouth, self.eyes):
            for i, job in enumerate(s.fill_motion(self.sid, layer)["jobs"]):
                self.finish(job, (40 + 30 * i, 90, 100))                                          # (each picture its own colour)
        report = qa.report(s.store, s.shot(self.sid))
        mouth = report["Mara · mouth"]
        self.assertEqual((mouth["part"], mouth["drawings"], mouth["pictures"]), ("mouth", 9, 5))      # nine exposures of five pictures
        self.assertEqual((mouth["frames"], mouth["missing_frames"], mouth["wrong_frames"], mouth["hidden_frames"]), (48, 0, 0, 0))
        self.assertEqual(mouth["wrong_runs"], [])
        self.assertEqual(report["Mara · eyes"]["pictures"], 1)
        self.assertIn("Mara", report)                                                              # (the body is measured as it always was)
        # the voice changes: the frames now show what they did not
        self.say(frames=["round"] * 24)
        wrong = qa.report(s.store, s.shot(self.sid))["Mara · mouth"]
        self.assertGreater(wrong["wrong_frames"], 8)
        self.assertEqual(wrong["wrong_runs"][0][0], 6)
        # she turns her back, and the head is drawn from behind: nothing is shown and nothing is wanted
        self.pose(20, root={"yaw": 180})
        self.pose(47, root={"yaw": 180})
        self.draw(self.head, 24, (60, 40, 30), [800, 250, 300, 300])
        away = qa.report(s.store, s.shot(self.sid))["Mara · mouth"]
        self.assertGreater(away["hidden_frames"], 20)
        self.assertEqual(away["frames"] + away["hidden_frames"], 48)
        # a hidden layer is not measured
        self.s.update_layer(self.sid, self.mouth, {"visible": False})
        self.assertNotIn("Mara · mouth", qa.report(s.store, s.shot(self.sid)))


if __name__ == "__main__":
    unittest.main()
