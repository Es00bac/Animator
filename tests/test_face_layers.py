"""Face layers (docs/design.md "Face layers"): a talking or emoting character is a held body and head with small mouth and eyes
drawings on cels of their own. The face frame and the similarity that carries a drawing from the frame it was made for to
another (rig.face_view / face_similarity, compose.face_matrix and their browser twins in rig3d.js and compositor-plate.js),
which frames need a drawing (qa.needed_frames, faces.needed), a mouth shape drawn once and shown again (reuse), what a mouth
or eyes job is given, and how the cels stack. Offline: the queue is paused, no model turn ever starts."""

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
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_engine import FAKE, drain  # noqa: E402
from test_mcp import StudioCase  # noqa: E402

from animator import compose, faces, guide, prompts, qa, rig, scenes, sees, server, timing  # noqa: E402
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


class FaceFrameTest(unittest.TestCase):
    """rig.face_view: where a face part is on the screen, how it is tilted and how far the face is turned."""

    def view(self, m, part="mouth", f=0, shot=None):
        return rig.face_at(shot or shot_of(m), m, part, f, 1920, 1080)

    def test_the_parts_sit_where_the_mannequin_has_them(self):
        m = member_of()
        eyes, mouth = self.view(m, "eyes"), self.view(m, "mouth")
        self.assertAlmostEqual(eyes["frame"][0], 960, delta=0.01)             # on the head's middle line, facing us
        self.assertLess(eyes["frame"][1], mouth["frame"][1])                   # the eyes above the mouth
        self.assertGreater(mouth["frame"][1] - eyes["frame"][1], 20)
        self.assertAlmostEqual(eyes["frame"][3], 0.0, places=6)                # an upright head: no tilt
        self.assertLess(abs(eyes["yaw"]), 0.01)
        self.assertGreater(eyes["seen"], 0.99)
        x0, y0, x1, y1 = eyes["box"]
        self.assertTrue(x0 < eyes["frame"][0] < x1 and y0 < eyes["frame"][1] < y1)
        self.assertGreater(x1 - x0, 1.5 * (mouth["box"][2] - mouth["box"][0]))   # the eyes and brows are wider than the mouth

    def test_the_frame_follows_the_head(self):
        a = self.view(member_of())
        shifted = self.view(member_of(x=1.0))
        self.assertGreater(shifted["frame"][0] - a["frame"][0], 250)             # a meter right: a long way right on screen
        nearer = self.view(member_of(z=2.0))
        self.assertAlmostEqual(nearer["frame"][2] / a["frame"][2], 6.0 / 4.0, delta=0.02)   # pixels per meter follow the distance
        rolled = self.view(member_of(head=(0, 0, 15)))
        self.assertAlmostEqual(math.degrees(rolled["frame"][3]), 15.0, delta=0.2)         # a head tilted to its left turns the part
        tilted = self.view(member_of(head=(0, 0, -15)))
        self.assertAlmostEqual(math.degrees(tilted["frame"][3]), -15.0, delta=0.2)

    def test_where_the_face_points_and_when_it_is_hidden(self):
        turned = self.view(member_of(head=(0, 10, 0)))
        self.assertAlmostEqual(turned["yaw"], 10.0, delta=0.05)
        nod = self.view(member_of(head=(20, 0, 0)))
        self.assertAlmostEqual(nod["pitch"] - self.view(member_of())["pitch"], -20.0, delta=0.3)   # nodding forward looks down
        back = self.view(member_of(yaw=180))
        self.assertLess(back["seen"], rig.FACE_SEEN)
        self.assertFalse(faces.visible(shot_of(), back))
        self.assertTrue(faces.visible(shot_of(), self.view(member_of(head=(0, 30, 0), neck=(0, 20, 0)))))   # 50 degrees: still seen

    def test_a_flat_part_serves_a_small_turn_only(self):
        a = {"yaw": 0.0, "pitch": 0.0}
        self.assertFalse(rig.face_turned(a, {"yaw": rig.FACE_YAW - 0.5, "pitch": 0.0}))
        self.assertTrue(rig.face_turned(a, {"yaw": rig.FACE_YAW + 0.5, "pitch": 0.0}))
        self.assertTrue(rig.face_turned(a, {"yaw": 0.0, "pitch": -rig.FACE_PITCH - 0.5}))
        self.assertFalse(rig.face_turned({"yaw": 179.0, "pitch": 0.0}, {"yaw": -179.0, "pitch": 0.0}))   # across the +-180 seam

    def test_the_similarity_moves_the_anchor_scales_and_turns(self):
        m = member_of()
        a = self.view(m)["frame"]
        for other in (member_of(x=0.6, z=1.0), member_of(head=(0, 0, 12), z=-1.0)):
            b = self.view(other)["frame"]
            C = np.array(rig.face_similarity(a, b))
            q = C @ np.array([a[0], a[1], 1.0])
            self.assertAlmostEqual(q[0], b[0], places=9)                          # the anchor lands on the anchor
            self.assertAlmostEqual(q[1], b[1], places=9)
            k = b[2] / a[2]
            self.assertAlmostEqual(abs(np.linalg.det(C[:2, :2])), k * k, places=9)     # a similarity: one scale, no shear
            self.assertAlmostEqual(C[0, 0], C[1, 1], places=9)
            self.assertAlmostEqual(C[0, 1], -C[1, 0], places=9)
        same = np.array(rig.face_similarity(a, a))
        self.assertTrue(np.allclose(same, np.eye(3)))
        far = np.array(rig.face_similarity((0, 0, 100.0, 0.0), (0, 0, 1.0, 0.0)))      # the scale is limited to 1/4 .. 4
        self.assertAlmostEqual(far[0, 0], 0.25)

    def test_compose_face_matrix_is_that_similarity(self):
        a, b = member_of(), member_of(x=0.5, head=(0, 8, 6))
        keys = [{"f": 0, **a["keys"][0]}, {"f": 20, **b["keys"][0]}]
        keys[0]["f"], keys[1]["f"] = 0, 20
        m = member_of(keys=keys)
        shot = shot_of(m)
        C = compose.face_matrix(shot, m, "mouth", 0, 20)
        want = np.array(rig.face_similarity(rig.face_at(shot, m, "mouth", 0, 1920, 1080)["frame"],
                                            rig.face_at(shot, m, "mouth", 20, 1920, 1080)["frame"]))
        self.assertTrue(np.allclose(C, want))
        self.assertTrue(np.allclose(compose.face_matrix(shot, m, "eyes", 7, 7), np.eye(3)))


@unittest.skipUnless(NODE, "node is not installed")
class FaceParityTest(unittest.TestCase):
    """web/js/rig3d.js faceAt / faceTurned / faceSimilarity and compositor-plate.js faceMatrix do what rig.py and compose.py do
    (AGENTS.md: both sides together), for random heads, bodies, cameras and frames."""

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
  const row = { views: {}, matrices: [], turned: [], stands: [] };
  for (const part of ['eyes', 'mouth']) {
    for (const f of c.frames) row.views[`${part}:${f}`] = R.faceAt(rig, shot, member, part, f, shot.width, shot.height);
    for (const [d, f] of c.pairs) row.matrices.push({ part, d, f, m: P.faceMatrix(rig, shot, member, part, d, f, shot.width, shot.height) });
  }
  for (const [a, b] of c.turns) row.turned.push(R.faceTurned(rig, a, b));
  for (const g of c.glue) {   // a part glued to the base drawing that shows: its glue, the head drawing it is on and the layer it is cut to
    const layer = { id: 'p', part: g.part, cast_id: member.id };
    const got = P.faceStand(rig, shot, member, layer, g.base, g.bframes, g.d, g.on, g.f, shot.width, shot.height, g.animatic);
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
            pairs = [(rnd.choice(frames), rnd.choice(frames)) for _ in range(6)]
            turns = [({"yaw": rnd.uniform(-180, 180), "pitch": rnd.uniform(-40, 40)},
                      {"yaw": rnd.uniform(-180, 180), "pitch": rnd.uniform(-40, 40)}) for _ in range(6)]
            turns += [({"yaw": 179.0, "pitch": 0}, {"yaw": -179.0, "pitch": 3}), ({"yaw": 0, "pitch": 0}, {"yaw": 15.01, "pitch": 0})]
            glue = []
            for _ in range(10):
                bframes = sorted(rnd.sample(range(0, 40), rnd.randrange(0, 5)))
                base = None if rnd.random() < 0.15 else {
                    "id": "b", "kind": "cel", "cast_id": "c1", "part": rnd.choice(["head", None]), "carry": rnd.random() < 0.5,
                    "visible": rnd.random() < 0.85, "cycle": rnd.choice([None, None, {"start": 2, "end": 10, "until": 30}])}
                glue.append({"part": rnd.choice(rig.FACE_PARTS), "base": base, "bframes": bframes, "d": rnd.choice(frames),
                             "on": rnd.choice([None] + bframes), "f": rnd.choice(frames), "animatic": rnd.random() < 0.5})
            cases.append({"shot": shot_of(m, camera=cam, duration=60), "frames": frames, "pairs": pairs, "turns": turns, "glue": glue})
        return cases

    def run_node(self, spec):
        env = dict(os.environ, RIG3D=str(ROOT / "web" / "js" / "rig3d.js"), PLATE=str(ROOT / "web" / "js" / "compositor-plate.js"))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", self.SCRIPT], input=json.dumps(spec), env=env,
                             capture_output=True, text=True, timeout=240)
        self.assertEqual(run.returncode, 0, run.stderr[:800])
        return json.loads(run.stdout)

    def test_the_browser_places_a_face_part_as_python_does(self):
        cases = self.cases()
        got = self.run_node({"rig": json.loads(json.dumps(server._rig(None, {}, {}, {}, "user"))), "cases": cases})
        seen, matrices, stands = 0, 0, 0
        for case, row in zip(cases, got):
            shot = case["shot"]
            m = shot["cast"][0]
            for part in rig.FACE_PARTS:
                for f in case["frames"]:
                    want, have = rig.face_at(shot, m, part, f, shot["width"], shot["height"]), row["views"][f"{part}:{f}"]
                    self.assertEqual(want is None, have is None, (part, f))
                    if want is None:
                        continue
                    seen += 1
                    for a, b in zip(want["frame"], have["frame"]):
                        self.assertAlmostEqual(a, b, places=7, msg=(part, f))
                    for k in ("yaw", "pitch", "seen"):
                        self.assertAlmostEqual(want[k], have[k], places=7, msg=(part, f, k))
                    if want["box"] is None:
                        self.assertIsNone(have["box"])
                    else:
                        for a, b in zip(want["box"], have["box"]):
                            self.assertAlmostEqual(a, b, places=6, msg=(part, f))
            for entry in row["matrices"]:
                want = compose.face_matrix(shot, m, entry["part"], entry["d"], entry["f"])
                if want is None:
                    self.assertIsNone(entry["m"])
                    continue
                matrices += 1
                a, b, c, d, e, f_ = entry["m"]            # a canvas affine: x' = a x + c y + e, y' = b x + d y + f
                for have, mine in zip((a, b, c, d, e, f_), (want[0][0], want[1][0], want[0][1], want[1][1], want[0][2], want[1][2])):
                    self.assertAlmostEqual(have, mine, places=7, msg=entry)
            for (x, y), turned in zip(case["turns"], row["turned"]):
                self.assertEqual(rig.face_turned(x, y), turned, (x, y))
            for g, have in zip(case["glue"], row["stands"]):
                layer = {"id": "p", "part": g["part"], "cast_id": m["id"]}
                want = compose.face_stand(shot, m, layer, g["base"], g["bframes"], g["d"], g["on"], g["f"], g["animatic"])
                self.assertEqual(want is None, have is None, g)
                if want is None:
                    continue
                stands += 1
                self.assertEqual(want[0], have["hf"], g)                                   # the base drawing that shows
                self.assertEqual((want[2] or {}).get("id"), have["clip"], g)               # the layer the part is cut to
                a, b, c, d, e, f_ = have["matrix"]
                for x, y in zip((a, b, c, d, e, f_), (want[1][0][0], want[1][1][0], want[1][0][1], want[1][1][1], want[1][0][2], want[1][1][2])):
                    self.assertAlmostEqual(x, y, places=6, msg=g)
        self.assertGreater(seen, 100)
        self.assertGreater(matrices, 60)
        self.assertGreater(stands, 80)
        self.assertGreater(len({(g["base"] or {}).get("carry") for c in cases for g in c["glue"]}), 1)



class FaceCase(unittest.TestCase):
    """Mara in a two second shot (48 frames), her body split into body, head, eyes and mouth cels, an approved head drawing at
    frame 0. The queue is paused."""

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
        self.draw(self.head, 0, (200, 160, 120), [800, 250, 300, 300])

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
        self.assertEqual(self.needed(self.eyes), [0])                                # ...but that drawing holds, and the parts are on it
        self.assertEqual(self.needed(self.mouth), [0])
        self.assertTrue(self.needed(self.head, extra=[0], every=2))                  # (the head layer is the one redrawn for the turn)

    def test_a_head_drawing_at_another_attitude_asks_for_new_parts(self):
        self.pose(24, joints={"head": [0, 30, 0], "neck": [0, 20, 0]})               # 50 degrees by frame 24, halfway 25
        self.draw(self.head, 6, (200, 160, 120), [800, 250, 300, 300])               # 12 degrees: within the limit of the drawing at 0
        self.draw(self.head, 12, (200, 160, 120), [800, 250, 300, 300])              # 25: past it
        self.draw(self.head, 24, (200, 160, 120), [800, 250, 300, 300])              # 50
        self.draw(self.head, 30, (200, 160, 120), [800, 250, 300, 300])              # 50 still: the same attitude as 24
        for layer in (self.eyes, self.mouth):
            self.assertEqual(self.needed(layer), [0, 12, 24], layer)                 # not at 6 (alike) nor at 30 (alike)
        shot, member = self.view()
        a, b = faces.attitude(shot, member, "mouth", 0), faces.attitude(shot, member, "mouth", 12)
        self.assertTrue(rig.face_turned(b, a))
        self.assertFalse(rig.face_turned(faces.attitude(shot, member, "mouth", 6), a))
        self.assertTrue(all(f % 2 == 0 for f in self.needed(self.eyes)))
        # where a part drawn on that head drawing already stands, nothing is asked there again
        self.draw(self.mouth, 24, (230, 230, 30), face=self.face("mouth", 24, on=24))
        self.assertEqual(self.needed(self.mouth), [0, 12])
        self.assertEqual(self.needed(self.mouth, extra=[0, 12]), [])

    def test_a_face_turned_away_needs_nothing(self):
        self.pose(20, root={"yaw": 180})                                              # she turns her back
        self.pose(36, root={"yaw": 180})
        self.assertEqual(self.needed(self.mouth), [0])                                # the head drawing holds, the face is on it
        self.draw(self.head, 28, (60, 40, 30), [800, 250, 300, 300])                  # ...until the back of the head is drawn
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
        # ...but the head is redrawn when it turns past where the parts laid over it can follow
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
    """A mouth shape drawn once is shown again wherever the voice makes it and the head is within the limit: no new job."""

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

    def test_a_head_drawing_at_another_attitude_or_another_expression_is_a_different_drawing(self):
        s = self.s
        self.say(frames=["wide"] * 30, seconds=1.25)
        self.pose(24, joints={"head": [0, 30, 0], "neck": [0, 20, 0]})                   # she turns 50 degrees by frame 24
        self.pose(40, joints={"head": [0, 30, 0], "neck": [0, 20, 0]}, expression="angry")
        for f in (6, 12, 18, 24, 32, 40):                                                 # the head is drawn as it turns
            self.draw(self.head, f, (200, 160, 120), [800, 250, 300, 300])
        s.fill_motion(self.sid, self.mouth)
        d = self.drawings(self.mouth)
        shot, member = self.view()
        drawn = [f for f in d if not d[f].get("reuse_of")]
        self.assertGreaterEqual(len([f for f in drawn if d[f]["face"]["key"] == "wide"]), 3)   # not one 'wide' for the whole turn
        for f, doc in d.items():                                                           # a part never sits on a head drawing it cannot follow
            here = faces.attitude(shot, member, "mouth", self.under(f))
            self.assertTrue(faces.fits({**here, "on": self.under(f)}, doc["face"]), (f, doc["face"]["on"], self.under(f)))
        self.assertNotIn(24, d)                                                            # (the head drawing at 24 is like the one at 18)
        self.assertEqual(self.needed(self.mouth), [])                                      # a planned layer has nothing left to ask for...
        self.assertNotIn("stale", s.frame_states(self.sid)[self.mouth]["states"])           # ...and nothing on the strip is out of line
        angry = [f for f in d if d[f]["face"]["key"].endswith("|angry")]
        self.assertTrue(angry)                                                             # the angry mouths are their own pictures
        for f in angry:
            if d[f].get("reuse_of"):
                src = next(x for x in d.values() if x["id"] == d[f]["reuse_of"])
                self.assertTrue(src["face"]["key"].endswith("|angry"))

    def test_a_part_is_reused_on_the_same_head_drawing_or_one_like_it_only(self):
        s = self.s
        self.pose(24, joints={"head": [0, 30, 0], "neck": [0, 20, 0]})
        for f in (6, 12, 24, 30):
            self.draw(self.head, f, (200, 160, 120), [800, 250, 300, 300])
        shot, member = self.view()
        mouth = self.layer(self.mouth)
        head = faces.head_of(faces.base_layer(shot, mouth), sorted(self.drawings(self.head)))
        wide = self.draw(self.mouth, 0, (230, 230, 30), face=self.face("mouth", 0, on=0))
        docs = lambda: s.drawings(self.sid, self.mouth)                                    # noqa: E731
        same = lambda f: faces.reusable(shot, member, mouth, docs(), f, head=head)         # noqa: E731
        self.assertEqual(same(6)["id"], wide["id"])                                        # 6: a head drawing like the one at 0
        self.assertIsNone(same(12))                                                        # 12: 25 degrees away from it
        self.assertIsNone(same(24))
        # drawn on the head drawing at 24, it serves there and on the one like it at 30, not at 12
        near = self.draw(self.mouth, 24, (230, 230, 30), face=self.face("mouth", 24, on=24))
        self.assertEqual(same(30)["id"], near["id"])
        self.assertIsNone(same(12))
        self.assertEqual(same(6)["id"], wide["id"])                                        # (the closest: the one on the drawing like it)
        # with the very head drawing under it, a part wins over one that is only like it
        twin = self.draw(self.mouth, 8, (230, 230, 30), face=self.face("mouth", 8, on=6))
        self.assertEqual(same(6)["id"], twin["id"])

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
    """What a mouth or eyes job is given."""

    def setUp(self):
        super().setUp()
        s = self.s
        s.import_view(self.mara["id"], "mouths", png((90, 90, 200)))
        s.import_view(self.mara["id"], "expressions", png((90, 200, 90)))
        self.say()

    def test_a_mouth_job_draws_only_the_mouth_on_the_head(self):
        s = self.s
        job = s.request_key(self.sid, self.mouth, 10)
        f = s.freeze(job)
        labels = [i["label"] for i in f["images"]]
        self.assertTrue(labels[0].startswith("The character's head drawing on its own layer (frame 0)"), labels)   # the head it sits on first
        self.assertTrue(any(l.startswith("MOUTH SHAPES of Mara (labeled): this frame's mouth is “wide”") for l in labels))
        self.assertTrue(any(l.startswith("POSE GUIDE for this exact frame, camera and canvas: a close-up") for l in labels))
        self.assertTrue(any(l.startswith("FACE AREA copy") for l in labels))
        self.assertTrue(any(l.startswith("Model sheet of Mara, front view") for l in labels))
        self.assertFalse(any("MOTION STRIP" in l or "LIGHT STUDY" in l or "LABELED copy" in l for l in labels))   # (nothing of the body)
        self.assertNotIn("EXPRESSION SHEET", " ".join(labels))                            # a neutral mouth needs no expression sheet
        p = f["prompt"]
        self.assertIn("Draw the mouth drawing of Mara for frame 10", p)
        self.assertIn("SPLIT CEL: draw ONLY the mouth of the character, in the shape “wide”", p)
        self.assertIn("as a small PATCH OF THE HEAD DRAWING", p)
        self.assertIn("reproduce exactly what that drawing shows there", p)            # the patch blends in: what is round the mouth is the head drawing's
        self.assertIn("the same skin tone and shading", p)
        self.assertIn("any hair strands that cross the lower face", p)
        self.assertIn("Only the mouth itself changes", p)
        self.assertIn("big enough to cover the mouth that drawing already has", p)
        self.assertIn("the studio lays it over the head drawing", p)
        self.assertTrue(labels[0].startswith("The character's head drawing on its own layer (frame 0)"), labels)
        self.assertIn("Copy everything around the mouth from it exactly", labels[0])
        self.assertIn("hair strands that cross the brows or cheeks", labels[0])
        self.assertIn("change only the mouth", labels[0])
        self.assertIn("Mouth shape", prompts.face_drawing(s.asset(self.mara["id"]), s.shot(self.sid), 10, f["images"], part="mouth",
                                                         state={"shape": "wide", "expression": ""}) + "Mouth shape")
        self.assertNotIn("Body check from the 3D rig", p)
        self.assertNotIn("register", f)                                                  # the window is the registration
        self.assertTrue(f["cutout"])
        self.assertEqual(f["face"]["key"], "wide")
        self.assertEqual(f["face"]["part"], "mouth")
        shot, member = self.view()
        box = rig.face_bounds(shot, member, 10, 1920, 1080, "mouth")
        x, y, w, h = f["placement"]
        self.assertTrue(x < box[0] and y < box[1] and x + w > box[2] and y + h > box[3])  # the window holds the patch...
        self.assertLess(w, 0.1 * 1920)                                                    # ...and is a close-up of it, not of the figure
        self.assertEqual(f["size"][0] * h, f["size"][1] * w)                              # (the canvas has the window's shape)
        self.assertEqual(f["guide"], next(i["blob"] for i in f["images"] if i["label"].startswith("POSE GUIDE")))

    def test_an_eyes_job_shows_the_blink_in_its_guide(self):
        s = self.s
        s.update_cast(self.sid, self.cid, {"blinks": [10]})
        shut, open_ = s.freeze(s.request_key(self.sid, self.eyes, 10)), s.freeze(s.request_key(self.sid, self.eyes, 12))
        self.assertIn("shut in a blink", shut["prompt"])
        self.assertIn("open, looking the way the head faces", open_["prompt"])
        self.assertEqual((shut["face"]["key"], open_["face"]["key"]), ("blink", "open"))
        self.assertNotEqual(shut["guide"], open_["guide"])                                # the mannequin's eyes are bars while shut
        self.assertTrue(any(l["label"].startswith("EXPRESSION SHEET of Mara") for l in shut["images"]))   # (the eyes always get the faces)
        self.assertIn("SPLIT CEL: draw ONLY the eyes and brows of the character", shut["prompt"])
        self.assertIn("as a small PATCH OF THE HEAD DRAWING", shut["prompt"])
        self.assertIn("any hair strands that cross the brows or the cheeks", shut["prompt"])
        self.assertIn("Only the eyes and brows themselves change", shut["prompt"])
        a = np.asarray(Image.open(s.store.blob_path(shut["guide"])).convert("L"), float)
        b = np.asarray(Image.open(s.store.blob_path(open_["guide"])).convert("L"), float)
        self.assertGreater(np.abs(a - b).mean(), 0.2)

    def test_the_neighbours_of_the_part_come_placed_where_the_head_carries_them(self):
        s = self.s
        first = s.freeze(s.request_key(self.sid, self.mouth, 6))
        self.finish(s.request_key(self.sid, self.mouth, 6)["id"])
        self.pose(24, root={"pos": [0.5, 0, 0]})
        f = s.freeze(s.request_key(self.sid, self.mouth, 12))
        near = [l for l in (i["label"] for i in f["images"]) if l.startswith("Approved drawing of this character at frame 6 (earlier")]
        self.assertEqual(len(near), 1)
        self.assertEqual(len([i for i in first["images"] if i["label"].startswith("Approved drawing of this character")]), 0)

    def test_the_expression_sheet_comes_with_a_mouth_that_smiles(self):
        s = self.s
        self.pose(0, expression="smiling")
        f = s.freeze(s.request_key(self.sid, self.mouth, 10))
        self.assertTrue(any(i["label"].startswith("EXPRESSION SHEET of Mara") and "smiling" in i["label"] for i in f["images"]))
        self.assertIn("Facial expression: smiling. Show it in the mouth.", f["prompt"])
        self.assertEqual(f["face"]["key"], "wide|smiling")

    def test_the_words_are_all_recognised(self):
        s = self.s
        for layer, frame in ((self.mouth, 10), (self.eyes, 0)):
            job = s.request_key(self.sid, layer, frame)
            got = s.job_inputs(job["id"])
            self.assertIsNone(got["error"])
            self.assertNotIn("other", [i["kind"] for i in got["images"]], [i["label"] for i in got["images"] if i["kind"] == "other"])
            self.assertEqual([p["text"][:50] for p in got["parts"] if not p["title"]], [])
            self.assertTrue({"part", "pose_guide", "face_area"} <= {i["kind"] for i in got["images"]})
            self.assertIn("The job", [p["title"] for p in got["parts"]])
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
        self.assertFalse(layer["register"])                                               # registered by the face frame, not the silhouette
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
        for layer, color, rect in ((self.body, (200, 30, 30), [900, 300, 160, 160]), (self.head, (30, 200, 30), [910, 310, 120, 120]),
                                   (self.eyes, (30, 30, 200), [920, 320, 80, 80]), (self.mouth, (230, 230, 30), [930, 330, 40, 40])):
            self.draw(layer, 0, color, rect, size=(32, 32))
        shot = s.shot(self.sid)
        img = compose.render_frame(s.store, shot, 0, "final")
        px = lambda x, y: tuple(img.getpixel((x, y)))
        self.assertEqual(px(905, 305), (200, 30, 30))      # only the body
        self.assertEqual(px(915, 315), (30, 200, 30))      # the head over the body
        self.assertEqual(px(925, 325), (30, 30, 200))      # the eyes over the head
        self.assertEqual(px(950, 350), (230, 230, 30))     # the mouth over the eyes
        self.assertEqual(px(800, 800), (0, 0, 0))


class GlueTest(FaceCase):
    """A part is glued to the base drawing that shows, not to the rig's head (compose.face_glue): M(f) = C(h(f) -> f) . FS(face(h(d)) ->
    face(h(f))) . C(h(d) -> d)^-1, cut to the outline of that drawing."""

    YELLOW = (230, 230, 30)

    def setUp(self):
        super().setUp()
        self.draw(self.mouth, 0, self.YELLOW, [940, 340, 40, 30], face=self.face("mouth", 0, on=0), size=(32, 32))   # on the head drawing at 0

    def where(self, f):
        """(x, y, pixels) of the yellow patch in the composite of frame f, None when it is not there."""
        img = compose.render_frame(self.s.store, self.s.shot(self.sid), f, "final")
        ys, xs = np.nonzero(mask(img, self.YELLOW))
        return (xs.mean(), ys.mean(), len(xs)) if len(xs) else None

    def test_a_held_head_drawing_keeps_the_part_on_it_while_the_rig_head_moves_and_turns(self):
        self.pose(24, root={"pos": [0.8, 0, 0.6], "yaw": 25}, joints={"head": [0, 10, 0]})
        shot, member = self.view()
        away = compose.face_matrix(shot, member, "mouth", 0, 24)                 # where the rig's head would take it
        self.assertGreater(abs(away[0, 2] - 0), 100)
        for f in (0, 8, 24, 40):
            x, y, n = self.where(f)
            self.assertAlmostEqual(x, 960, delta=1.0)                            # the middle of the patch, [940, 340, 40, 30], every time
            self.assertAlmostEqual(y, 355, delta=1.0)
            self.assertAlmostEqual(n, 40 * 30, delta=60)
        glued = compose.face_glue(shot, member, "mouth", self.layer(self.head), 0, 0, 0, 24)
        self.assertTrue(np.allclose(glued, np.eye(3)))                           # a head that does not carry: the identity

    def test_a_head_layer_that_carries_takes_the_part_along(self):
        s = self.s
        s.update_layer(self.sid, self.head, {"carry": True})
        self.pose(24, root={"pos": [0.5, 0, 0.3]})
        shot, member = self.view()
        C = compose.carry_matrix(shot, member, 0, 24)
        want = C @ np.array([960.0, 355.0, 1.0])
        x, y, n = self.where(24)
        self.assertAlmostEqual(x, want[0], delta=1.5)
        self.assertAlmostEqual(y, want[1], delta=1.5)
        k = math.sqrt(abs(np.linalg.det(C[:2, :2])))
        self.assertGreater(abs(want[0] - 960), 40)                               # (it did move)
        self.assertAlmostEqual(math.sqrt(n / (40 * 30)), k, delta=0.06)
        self.assertTrue(np.allclose(compose.face_glue(shot, member, "mouth", self.layer(self.head), 0, 0, 0, 24), C))
        self.assertTrue(np.allclose(compose.face_glue(shot, member, "mouth", self.layer(self.head), 0, 0, 0, 0), np.eye(3)))

    def test_a_new_head_drawing_takes_the_part_to_its_face(self):
        self.pose(24, root={"pos": [0.6, 0, 0.8]})
        shot, member = self.view()
        FS = compose.face_matrix(shot, member, "mouth", 0, 24)                   # the rig's face now, from the rig's face then
        want = FS @ np.array([960.0, 355.0, 1.0])
        self.assertGreater(abs(want[0] - 960), 100)
        self.draw(self.head, 24, (200, 160, 120), [int(want[0]) - 220, int(want[1]) - 220, 440, 440])   # a head drawn around where the face went
        self.assertAlmostEqual(self.where(20)[0], 960, delta=1.0)                # still under the drawing at 0: not moved
        x, y, n = self.where(30)
        self.assertAlmostEqual(x, want[0], delta=1.5)
        self.assertAlmostEqual(y, want[1], delta=1.5)
        k = math.sqrt(abs(np.linalg.det(FS[:2, :2])))
        self.assertAlmostEqual(math.sqrt(n / (40 * 30)), k, delta=0.08)          # ...and grew with the nearer head
        self.assertTrue(np.allclose(compose.face_glue(shot, member, "mouth", self.layer(self.head), 0, 24, 0, 30), FS))

    def test_a_part_drawn_on_a_carried_head_is_undone_and_carried_again(self):
        s = self.s
        s.update_layer(self.sid, self.head, {"carry": True})
        self.pose(12, root={"pos": [0.4, 0, 0.0]})
        self.pose(36, root={"pos": [0.4, 0, 0.9]})
        self.draw(self.head, 24, (200, 160, 120), [800, 250, 300, 300])
        shot, member = self.view()
        M = compose.face_glue(shot, member, "mouth", self.layer(self.head), 0, 24, 12, 36)   # drawn at 12 on the head drawing 0, shown at 36 on 24
        C = lambda d, f: compose.carry_matrix(shot, member, d, f)                # noqa: E731
        FS = compose.face_matrix(shot, member, "mouth", 0, 24)
        self.assertTrue(np.allclose(M, C(24, 36) @ FS @ np.linalg.inv(C(0, 12))))
        self.assertFalse(np.allclose(M, C(0, 36)))

    def test_a_part_is_cut_to_the_outline_of_the_drawing_it_is_on(self):
        s = self.s
        hole = Image.new("RGBA", (32, 32), (200, 160, 120, 255))
        hole.paste((0, 0, 0, 0), (0, 0, 16, 32))                                 # nothing on the left half
        buf = io.BytesIO()
        hole.save(buf, "PNG")
        head = self.drawings(self.head)[0]
        head.update({"blob": s.store.put_blob(buf.getvalue()), "placement": [980, 300, 160, 160]})   # opaque from x = 1060 to 1140
        s.store.put("drawings", head)
        patch = self.drawings(self.mouth)[0]
        patch.update({"placement": [1000, 340, 120, 30]})                        # 1000..1120: half of it over the hole
        s.store.put("drawings", patch)
        img = compose.render_frame(s.store, s.shot(self.sid), 0, "final")
        ys, xs = np.nonzero(mask(img, self.YELLOW))
        self.assertAlmostEqual(len(xs), 60 * 30, delta=120)
        self.assertGreaterEqual(int(xs.min()), 1059)                             # none of it where the head is not
        self.assertGreaterEqual(int(xs.max()), 1115)

    def test_a_drawing_that_does_not_say_what_it_is_on_is_on_the_head_drawing_that_showed_where_it_was_made(self):
        self.pose(24, root={"pos": [0.5, 0, 0.4]})
        shot, member = self.view()
        layer, head = self.layer(self.mouth), self.layer(self.head)
        hf, M, _clip = compose.face_stand(shot, member, layer, head, [0, 10, 24], 12, None, 30)   # made for 12, shown at 30
        self.assertEqual(hf, 24)
        self.assertTrue(np.allclose(M, compose.face_glue(shot, member, "mouth", head, 10, 24, 12, 30)))   # the head drawing at 10 showed at 12
        self.assertFalse(np.allclose(M, compose.face_glue(shot, member, "mouth", head, 12, 24, 12, 30)))
        old = {"frame": 12, "made_for": 12, "face": {"part": "mouth", "key": "rest", "label": "rest", "yaw": 0.0, "pitch": 0.0, "frame": 12}}
        self.assertEqual(faces.drawn_state(shot, member, "mouth", old, 2, faces.head_of(head, [0, 10, 24]))["on"], 10)
        self.assertEqual(faces.drawn_state(shot, member, "mouth", old, 2)["on"], 12)                 # (with no head layer: where it was made)

    def test_in_the_animatic_the_part_follows_the_mannequin_where_the_head_drawing_is_far_from_the_rig(self):
        self.pose(24, root={"pos": [2.0, 0, 0.0]})                                  # a long way from the drawing at 0
        shot, member = self.view()
        layer, head = self.layer(self.mouth), self.layer(self.head)
        final = compose.face_stand(shot, member, layer, head, [0], 0, 0, 24, animatic=False)
        self.assertEqual((final[0], final[2]["id"]), (0, self.head))                # the head drawing shows, and the part is cut to it
        stand = compose.face_stand(shot, member, layer, head, [0], 0, 0, 24, animatic=True)
        self.assertIsNone(stand[0])                                                 # a mannequin stands in for it: the part follows that
        self.assertIsNone(stand[2])
        self.assertTrue(np.allclose(stand[1], compose.face_matrix(shot, member, "mouth", 0, 24)))
        hidden = dict(head, visible=False)
        self.assertIsNone(compose.face_stand(shot, member, layer, hidden, [0], 0, 0, 24)[2])   # a hidden head is nothing to cut to
        self.assertIsNone(compose.face_stand(shot, member, layer, None, [], 0, None, 24)[2])    # no head layer: the rig's head

    def test_a_part_without_a_head_layer_follows_the_rig_head_as_it_always_did(self):
        self.pose(24, root={"pos": [0.5, 0, 0.5]})
        shot, member = self.view()
        layer = self.layer(self.mouth)
        hf, M, clip = compose.face_stand(shot, member, layer, None, [], 0, None, 24)
        self.assertEqual((hf, clip), (None, None))
        self.assertTrue(np.allclose(M, compose.face_matrix(shot, member, "mouth", 0, 24)))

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
        shot, member = self.view()
        self.draw(self.mouth, 0, (230, 230, 30), [940, 340, 40, 30], face=self.face("mouth", 0, on=0), size=(32, 32))
        self.draw(self.eyes, 0, (30, 30, 200), [920, 290, 80, 30], face=self.face("eyes", 0, on=0), size=(32, 32))
        moved = compose.face_matrix(shot, member, "mouth", 0, 24) @ np.array([960.0, 355.0, 1.0])
        self.draw(self.head, 24, (200, 160, 120), [int(moved[0]) - 220, int(moved[1]) - 220, 440, 440], size=(32, 32))
        self.s.engine.stop()
        shot = s.shot(self.sid)
        frames = [0, 10, 20, 24, 30, 44]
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
            self.assertEqual({t["layer"]["part"] for t in trace}, {"head", "eyes", "mouth"}, f)
            for t in trace:
                match = [d for d in imgs if close(d["quad"], t["quad"])]
                self.assertTrue(match, (f, t["layer"]["name"], t["quad"]))           # the browser puts the picture where compose does
                if t["layer"]["part"] not in rig.FACE_PARTS:
                    continue
                self.assertEqual(t["clip"], self.head, f)                            # compose cuts the part to the head layer's picture...
                at = log.index(match[0])                                              # ...and so does the browser: the next thing done to the
                cuts = [d for d in log[at + 1:] if d["op"] == "destination-in" and d["ctx"] == match[0]["ctx"]]   # part's canvas is a cut
                self.assertTrue(cuts, (f, t["layer"]["name"]))                        # (destination-in with the picture on another canvas)
                head = next(x for x in trace if x["layer"]["id"] == self.head)
                base = [d for d in log[:at] if d["ctx"] == cuts[0]["from"] and d["from"].startswith("img:")]
                self.assertTrue(base, (f, t["layer"]["name"]))
                self.assertTrue(close(base[-1]["quad"], head["quad"]), (f, base[-1]["quad"], head["quad"]))   # (the canvas holds the head's picture)
                checked += 1
            for d in imgs:                                                           # nothing is drawn that compose does not draw
                self.assertTrue(any(close(d["quad"], t["quad"]) for t in trace), (f, d["quad"]))
        self.assertEqual(checked, 2 * len(frames))
        # the parts were glued: at 10 they are where they were drawn, carried with the head, at 30 on the head drawing of 24
        quads = {t["layer"]["part"]: t["quad"] for t in (lambda tr: (compose.render_frame(s.store, shot, 30, "final", trace=tr), tr)[1])([])}
        self.assertEqual(len(quads), 3)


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
        self.assertIn("face frame", str(err.exception))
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

    def test_the_strip_flags_a_part_on_a_head_drawing_it_cannot_follow(self):
        s = self.s
        r = s.fill_motion(self.sid, self.mouth)
        self.finish(r["jobs"][0])
        st = s.frame_states(self.sid)[self.mouth]
        self.assertEqual(set(st["states"]), {"drawn", "held"})
        self.pose(24, joints={"head": [0, 30, 0], "neck": [0, 20, 0]})
        self.assertEqual(set(s.frame_states(self.sid)[self.mouth]["states"]), {"drawn", "held"})   # the head drawing holds: so do the parts
        self.draw(self.head, 24, (200, 160, 120), [800, 250, 300, 300])                       # a head drawing at 50 degrees
        st = s.frame_states(self.sid)[self.mouth]
        self.assertEqual(st["states"][23], "held")
        self.assertEqual(st["states"][24], "stale")                                         # the mouth is on a head that looks another way
        self.assertEqual(st["states"][47], "stale")
        self.assertEqual(s.frame_states(self.sid)[self.eyes]["states"][47], "empty")        # (no eyes drawn yet: nothing to be out of line)

    def test_other_layers_are_as_they_were(self):
        s = self.s
        st = s.frame_states(self.sid)
        self.assertNotIn("want", st[self.head])
        self.assertNotIn("want", st[self.body])
        self.assertEqual(st[self.head]["states"][0], "drawn")
        self.assertEqual(st[self.head]["states"][5], "held")
        self.assertIn("want", st[self.mouth])


class EngineFaceTest(FaceCase):
    """A mouth job through the real engine against the offline fake Codex: not registered to a silhouette, its edge softened,
    and the picture shared by every frame that shows it."""

    def setUp(self):
        super().setUp()
        s = self.s
        s.update_settings({"queue_paused": False, "codex_command": FAKE, "review_policy": {**s.settings()["review_policy"], "key": "auto"}})

    def test_a_line_is_drawn_and_every_frame_gets_its_mouth(self):
        s = self.s
        self.say()
        r = s.fill_motion(self.sid, self.mouth)
        drain(s.engine, timeout=240)                                                       # (guides are rendered: slow on a busy machine)
        jobs = [s._get("jobs", j) for j in r["jobs"]]
        self.assertEqual([j["status"] for j in jobs], ["approved"] * 5)
        res = jobs[0]["result"]
        self.assertNotIn("registration", res)                                              # no silhouette to conform it to
        self.assertTrue(res["raw_blob"] and res["raw_blob"] != res["blob"])                # the patch as drawn, and with its edge softened
        raw = np.asarray(Image.open(s.store.blob_path(res["raw_blob"])).getchannel("A"), int)
        soft = np.asarray(Image.open(s.store.blob_path(res["blob"])).getchannel("A"), int)
        self.assertTrue((soft <= raw).all())
        self.assertGreater(int((soft < raw).sum()), 100)
        docs = self.drawings(self.mouth)
        self.assertEqual(sorted(docs), [0, 6, 10, 12, 16, 18, 22, 24, 30])
        self.assertTrue(all(d["status"] == "approved" and d["blob"] for d in docs.values()), {f: d["status"] for f, d in docs.items()})
        self.assertEqual(docs[16]["blob"], docs[10]["blob"])
        self.assertEqual(docs[16]["face"]["key"], "wide")
        self.assertEqual(docs[10]["face"]["frame"], 10)
        # drawn, they show: the composite has a mouth at frame 16, carried from the drawing made for frame 10
        shot, member = self.view()
        self.assertIsNotNone(compose.render_frame(s.store, shot, 16, "final"))
        notes = compose._face_notes(s.store, self.sid, self.mouth, None)
        self.assertEqual({f: n[0] for f, n in notes.items() if n[0] != f}, {16: 10, 22: 10, 18: 6, 30: 0})   # (the frame each was made for)
        self.assertEqual({n[1] for n in notes.values()}, {0})                               # ...all of them on the head drawing at 0


class SoftEdgeTest(unittest.TestCase):
    def test_the_edge_of_a_patch_fades_and_nothing_grows(self):
        from animator import imaging
        img = Image.new("RGBA", (200, 100), (200, 100, 50, 0))
        from PIL import ImageDraw
        ImageDraw.Draw(img).rectangle([20, 10, 179, 89], fill=(200, 100, 50, 255))
        out = imaging.soften_edges(img, 0.05)
        a, b = np.asarray(out.getchannel("A"), int), np.asarray(img.getchannel("A"), int)
        self.assertTrue((a <= b).all())                                                    # (never more opaque than it was)
        self.assertEqual(a[50, 100], 255)                                                  # the middle is as it was
        self.assertTrue(0 < a[50, 22] < 255)                                               # the edge is half way
        self.assertEqual(a[50, 5], 0)
        self.assertEqual(out.getpixel((100, 50))[:3], (200, 100, 50))
        edge = Image.new("RGBA", (50, 50), (1, 2, 3, 255))
        self.assertEqual(imaging.soften_edges(edge).getchannel("A").getextrema(), (255, 255))   # the canvas border is not an edge


class SeesFaceWordsTest(unittest.TestCase):
    def test_the_new_labels_are_explained(self):
        for label, kind in (("MOUTH SHAPES of Mara (labeled): this frame's mouth is “wide”: draw exactly that shape", "mouths"),
                            ("EXPRESSION SHEET of Mara: how this face looks in each expression. Calm eyes and brows", "expressions"),
                            ("HANDS of Mara in common poses (labeled): the same hands, five fingers each", "hands"),
                            ("FACE AREA copy of the pose guide, for reading only", "face_area"),
                            ("The character's head drawing on its own layer (frame 0), already positioned", "part")):
            d = sees.describe_image(label)
            self.assertEqual(d["kind"], kind, label)
            self.assertNotIn("{", d["why"])
        self.assertTrue(sees.describe_image("FACE AREA copy of the pose guide")["reading_only"])
        parts = sees.prompt_parts("Draw the mouth drawing of Mara for frame 4.\n\nFACE ON SEPARATE CELS: x\n\nMouth (lip sync: speaking): wide.")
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
