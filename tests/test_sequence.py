"""Sequence review (animator/sequence.py): a run of frames judged from the drawn pixels, in frame space, against the rig.

The drawings here are made of the mannequin itself (guide.render_mannequins, cropped to the figure and put back at its window,
exactly as an approved drawing is stored), so a clean run follows the rig to the pixel; faults are then made on purpose: a
colour swapped, a drawing moved or scaled, a figure that drifts off its planted feet. No model turn is started."""

import base64
import io
import json
import math
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_mcp import StudioCase  # noqa: E402

from animator import compose, guide, qa, sequence, server, timing  # noqa: E402
from animator.store import new_id  # noqa: E402

RED, BLUE = (220, 40, 40, 255), (40, 80, 230, 255)


def swap_rb(rgb):
    return rgb[..., [2, 1, 0]]


class Run:
    """A shot of Bob with drawings that are renders of his mannequin, recoloured, moved or scaled to order."""

    def __init__(self, studio, duration=12, w=640, h=360, walk=False):
        self.s = studio
        self.asset = studio.create_asset("character", "Bob", "courier")
        project = studio.create_project("Seq", width=w, height=h, fps=24)
        self.shot_id = studio.create_shot(project["id"], "Run", duration=duration)["id"]
        self.cast = studio.add_cast(self.shot_id, self.asset["id"], pos=[0, 0, 0])
        self.layer_id = self.cast["layer_id"]
        if walk:
            studio.walk(self.shot_id, self.cast["id"], 0, duration - 1, [1.5, 0])

    shot = property(lambda self: self.s.shot(self.shot_id))
    store = property(lambda self: self.s.store)

    def mannequin(self, f, recolor=None, shift=(0, 0), scale=1.0):
        """(RGBA picture, window [x, y, w, h]) of the mannequin at frame f as a drawing of it, cut to the figure."""
        shot = self.shot
        W, H = shot["width"], shot["height"]
        img = guide.render_mannequins(shot, f, (W, H), [self.cast["id"]])
        bb = img.getchannel("A").getbbox()
        if recolor:
            a = np.asarray(img).copy()
            a[..., :3] = recolor(a[..., :3])
            img = Image.fromarray(a, "RGBA")
        box = (max(0, bb[0] - 4), max(0, bb[1] - 4), min(W, bb[2] + 4), min(H, bb[3] + 4))
        x, y, w, h = box[0], box[1], box[2] - box[0], box[3] - box[1]
        if scale != 1.0:   # about the feet
            cx, bottom = x + w / 2, y + h
            x, y, w, h = cx - w * scale / 2, bottom - h * scale, w * scale, h * scale
        return img.crop(box), [x + shift[0], y + shift[1], w, h]

    def draw(self, frame, image, window, history=None, job=None):
        blob = self.store.put_blob_image(image)
        doc = {"id": new_id("drw"), "shot_id": self.shot_id, "layer_id": self.layer_id, "frame": frame, "status": "approved",
               "origin": "key", "level": 0, "blob": blob, "job_id": job, "approved_job": job, "history": history or [],
               "placement": window}
        self.store.put("drawings", doc)
        return doc

    def draw_rects(self, frames, colour):
        """A flat rectangle of colour(f) over the figure's window for each frame: the plainest drawing there is."""
        for f in frames:
            window = self.mannequin(f)[1]
            self.draw(f, Image.new("RGBA", (int(window[2]), int(window[3])), colour(f)), window)

    def draw_all(self, frames, **kw):
        for f in frames:
            self.draw(f, *self.mannequin(f, **{k: (v(f) if callable(v) else v) for k, v in kw.items()}))

    def candidate(self, frame, image, window, status="review", note="", kind="key"):
        """A key (or, kind="edit", an edit of the drawing: a part changed, a colour match, a part taken from another frame) waiting for
        review, as the worker leaves it: a job with its picture; the drawing keeps its approved pixels."""
        doc = next(d for d in self.store.list("drawings", shot_id=self.shot_id, layer_id=self.layer_id) if d["frame"] == frame)
        request = {"note": note}
        if kind == "edit":
            request.update(mode="region", base={"blob": doc["blob"], "placement": doc["placement"], "job_id": None, "made_by": None,
                                                "origin": doc.get("origin")})
        job = {"id": new_id("job"), "type": kind, "status": status, "shot_id": self.shot_id, "layer_id": self.layer_id,
               "drawing_id": doc["id"], "frame": frame, "title": f"Bob {kind} f{frame}", "request": request, "frozen": None,
               "result": {"blob": self.store.put_blob_image(image), "placement": window}, "created": time.time()}
        self.store.put("jobs", job)
        return job

    def close_up(self, holdout=False):
        """The staging camera close on the figure, so that it runs off the bottom of the picture (the normal case of a close shot).
        holdout: a counter stands in front of it, from that fraction of the picture's height down (True: the lower third)."""
        self.s.set_camera3d_key(self.shot_id, 0, pos=[0.0, 1.35, 1.9], target=[0.0, 1.25, 0.0], fov=35.0)
        if holdout:
            W, H = self.shot["width"], self.shot["height"]
            counter = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            counter.paste((70, 50, 40, 255), (0, int(H * (2 / 3 if holdout is True else holdout)), W, H))
            self.s.add_layer(self.shot_id, "image", "Counter", blob=self.store.put_blob_image(counter), fit="cover")
        return self

    def review(self, start=0, end=None, layer=True):
        return sequence.review(self.store, self.shot, self.layer_id if layer else None, start, self.shot["duration"] - 1 if end is None else end)


def kinds(result):
    return [f["kind"] for f in result["flags"]]


class SequenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.s = server.build(Path(cls.tmp.name) / "data", start_engine=False)

    @classmethod
    def tearDownClass(cls):
        for handle in (getattr(cls.s.store, "_db", None), getattr(cls.s.bus, "_log", None)):
            if handle:
                handle.close()
        cls.tmp.cleanup()

    def run_of(self, **kw):
        return Run(self.s, **kw)

    # -- the blind spot ------------------------------------------------------------------------------------------------
    def test_a_red_rectangle_that_turns_blue_is_not_the_same_as_one_that_stays_red(self):
        old, new = {}, {}
        for alternating in (False, True):
            run = self.run_of()
            run.draw_rects(range(12), lambda f: BLUE if alternating and f % 2 else RED)
            old[alternating] = qa.report(run.store, run.shot)
            new[alternating] = run.review()
        self.assertEqual(old[False], old[True], "shot_qa reads poses, not pixels: it sees no difference")
        self.assertEqual(new[False]["flags"], [])
        flags = new[True]["flags"]
        self.assertEqual(kinds(new[True]), ["palette"])
        flag = flags[0]
        self.assertEqual((flag["severity"], flag["frames"], flag["label"]), ("high", [0, 11], "Colour flicker"))
        self.assertIn("red", flag["text"])
        self.assertIn("blue", flag["text"])
        self.assertIn("flicker", flag["text"])
        self.assertEqual(flag["action"]["do"], "redraw")
        self.assertEqual(flag["action"]["frame"], 1)          # the blue ones are the ones to redraw, from the first
        self.assertEqual(flag["action"]["also"], [3, 5, 7, 9, 11])
        self.assertIn("red", flag["action"]["note"])
        self.assertEqual(new[True]["counts"], {"high": 1, "medium": 0, "low": 0})
        self.assertIn("cannot judge acting", new[True]["limits"])

    def test_a_colour_that_changes_once_is_said_with_where_and_for_how_long(self):
        run = self.run_of()
        run.draw_rects(range(12), lambda f: BLUE if 4 <= f <= 6 else RED)
        flags = run.review()["flags"]
        self.assertEqual(kinds({"flags": flags}), ["palette"])
        self.assertIn("is blue instead of red from frame 4 to 6", flags[0]["text"])
        self.assertEqual((flags[0]["action"]["frame"], flags[0]["action"]["also"]), (4, [5, 6]))
        run = self.run_of()
        run.draw_rects(range(12), lambda f: BLUE if f >= 6 else RED)
        flag = run.review()["flags"][0]
        self.assertEqual(flag["frames"], [5, 11])               # it stays changed to the end of the run, and the text says so
        self.assertIn("changes from red to blue", flag["text"])
        self.assertIn("stays blue to frame 11", flag["text"])
        self.assertEqual((flag["action"]["frame"], flag["action"]["also"]), (6, [7, 8, 9, 10, 11]))

    # -- a clean run -----------------------------------------------------------------------------------------------------
    def test_a_clean_walk_has_no_flags(self):
        run = self.run_of(duration=24, walk=True)
        run.draw_all(range(24))
        result = run.review()
        self.assertEqual(result["flags"], [], result["flags"])
        self.assertEqual((result["start"], result["end"], result["frames"]), (0, 23, 24))
        self.assertIn("Nothing flagged", result["summary"])
        self.assertEqual([r["shown"] for r in result["layers"][0]["rows"]], list(range(24)))

    # -- pops ------------------------------------------------------------------------------------------------------------
    def test_a_drawing_that_jumps_is_a_pop_and_the_odd_one_is_named(self):
        run = self.run_of()
        run.draw_all(range(12), shift=lambda f: (60, -10) if f == 6 else (0, 0))
        result = run.review()
        self.assertEqual(kinds(result), ["silhouette"])
        flag = result["flags"][0]
        self.assertEqual((flag["severity"], flag["frames"], flag["frame"]), ("high", [5, 7], 6))   # (it goes and comes back)
        self.assertEqual(flag["action"]["frame"], 6)           # the glitch is the drawing between two good ones
        self.assertEqual(flag["numbers"]["dominant"], "shift")
        self.assertIn("right", flag["text"] + flag["action"]["note"])

    def test_a_size_change_the_rig_does_not_make_is_one_flag_not_two(self):
        run = self.run_of()
        run.draw_all(range(12), scale=lambda f: 1.2 if f == 6 else 1.0)
        result = run.review()
        self.assertEqual(kinds(result), ["silhouette"])        # the size fault is the same fault: it is said once
        self.assertEqual(result["flags"][0]["numbers"]["dominant"], "size")
        self.assertEqual(result["flags"][0]["action"]["frame"], 6)

    def test_a_pose_the_rig_explains_is_not_a_pop(self):
        run = self.run_of(duration=12)
        self.s.apply_preset(run.shot_id, run.cast["id"], 11, "wave_right")   # a big change of pose between two frames
        run.draw_all(range(12))
        self.assertEqual(run.review()["flags"], [])

    # -- feet ------------------------------------------------------------------------------------------------------------
    def test_a_planted_foot_that_drifts_is_a_slip_in_pixels(self):
        run = self.run_of()
        run.draw_all(range(12), shift=lambda f: (4 * f, 0))
        flag = run.review()["flags"][0]
        self.assertEqual(flag["kind"], "contact")
        self.assertAlmostEqual(flag["numbers"]["drift_px"], 44, delta=8)    # 4 px a frame over 11 frames
        self.assertEqual(flag["numbers"]["feet"], ["left", "right"])
        self.assertEqual(flag["numbers"]["planted"], [0, 11])
        self.assertIn("planted from frame 0 to 11", flag["text"])
        self.assertIn("px", flag["text"])
        self.assertEqual(flag["severity"], "high")

    def test_a_drawing_held_while_the_pose_moves_on_is_one_hold_and_the_slide_and_the_pop_are_the_same_cause(self):
        run = self.run_of(duration=24, walk=True)
        self.s.update_layer(run.shot_id, run.layer_id, {"carry": True})
        for f in (0, 12):
            run.draw(f, *run.mannequin(f))
        result = run.review()
        self.assertEqual(kinds(result), ["hold", "hold"])          # not also a slid foot and a pop at the cut: one cause, said once
        first, last = result["flags"]
        self.assertEqual((first["action"]["do"], first["action"]["between"]), ("inbetween", [0, 12]))   # a next drawing: between the two
        self.assertEqual((last["action"]["do"], last["action"]["between"]), ("draw", None))             # nothing after: the next key

    def test_feet_that_stay_put_do_not_slip_while_the_body_sways(self):
        run = self.run_of(duration=12)
        run.draw_all(range(12), shift=lambda f: (0, 0))
        self.assertEqual(run.review()["flags"], [])

    def test_a_foot_on_a_rooftop_is_planted_on_the_roof(self):
        """The floor under a foot is what it stands on: a block's top, or where the soles come down to (a roof painted in the plate)."""
        run = self.run_of(duration=12)
        self.s.set_pose_key(run.shot_id, run.cast["id"], 0, root={"pos": [0.0, 300.0, 0.0], "yaw": 0})
        self.s.set_camera3d_key(run.shot_id, 0, pos=[0.0, 301.3, 4.0], target=[0.0, 300.9, 0.0], fov=40.0)
        run.draw_all(range(12), shift=lambda f: (4 * f, 0))
        result = run.review()
        self.assertEqual(kinds(result)[:1], ["contact"], result["summary"])   # 300 m up, a sliding foot is still a slide
        self.assertEqual(result["flags"][0]["numbers"]["planted"], [0, 11])
        self.assertFalse([u for u in result["unchecked"] if u["check"] == "feet"])
        roof = self.s.add_object(run.shot_id, "Roof", "box", pos=[0.0, 0.0, 0.0], size=[12.0, 300.0, 12.0])
        self.assertEqual(sequence.block_top(roof, 0.5, -0.3), 300.0)
        self.assertIsNone(sequence.block_top(roof, 7.0, 0.0))
        self.assertEqual(kinds(run.review())[:1], ["contact"])                # and with the roof's block under it

    def test_a_step_up_is_planted_on_the_block_under_the_foot(self):
        run = self.run_of(duration=24)
        s = self.s
        s.set_pose_key(run.shot_id, run.cast["id"], 11, root={"pos": [0.0, 0.0, 0.0], "yaw": 0}, ease="hold")
        s.set_pose_key(run.shot_id, run.cast["id"], 12, root={"pos": [0.0, 0.4, 0.0], "yaw": 0})   # up onto a step
        run.draw_all(range(24), shift=lambda f: (4 * max(0, f - 12), 0))   # the drawn feet slide once up there
        self.assertFalse([f for f in run.review(12, 23)["flags"] if f["kind"] == "contact"],
                         "without a block the step's top is no floor: the soles came down to the ground just before")
        s.add_object(run.shot_id, "Step", "box", pos=[0.0, 0.0, 0.0], size=[2.0, 0.4, 2.0])
        slips = [f for f in run.review(12, 23)["flags"] if f["kind"] == "contact"]
        self.assertTrue(slips, "on the step's top the feet are planted, and slide")
        self.assertEqual(slips[0]["numbers"]["planted"], [12, 23])
        sole = [[-0.1, 0.0, 0.0], [0.1, 0.0, 0.0], [-0.1, 0.0, 0.2], [0.1, 0.0, 0.2]]   # (standing on the ground beside... inside the step:
        self.assertEqual(sequence.floor_under(run.shot, 5, sole, 0.0), 0.0)          # a top above the sole is not under it)

    # -- size and design -----------------------------------------------------------------------------------------------------
    def test_a_figure_that_grows_a_little_each_drawing_drifts(self):
        run = self.run_of()
        run.draw_all(range(12), scale=lambda f: 1.0 + 0.02 * f)
        result = run.review()
        self.assertEqual(kinds(result), ["scale"])
        flag = result["flags"][0]
        self.assertAlmostEqual(flag["numbers"]["change"], 0.22, delta=0.06)
        self.assertIn("bigger", flag["text"])
        self.assertEqual(flag["frames"], [0, 11])

    def test_colours_the_front_sheet_does_not_have_are_off_model(self):
        sheet = Image.new("RGBA", (140, 320), (0, 0, 0, 0))
        sheet.paste(Image.new("RGBA", (100, 280), RED), (20, 20))   # a cut-out sheet: a red figure on nothing
        buf = io.BytesIO()
        sheet.save(buf, "PNG")
        right, wrong = self.run_of(), self.run_of()
        for run, colour in ((right, RED), (wrong, BLUE)):
            self.s.import_view(run.asset["id"], "front", buf.getvalue())
            run.draw_rects(range(12), lambda f, c=colour: c)         # every drawing one colour, steadily: no flicker
        self.assertEqual(right.review()["flags"], [], "drawings of the sheet's own colours are on model")
        result = wrong.review()
        self.assertEqual(kinds(result), ["design"])
        flag = result["flags"][0]
        self.assertIn("is blue", flag["text"])
        self.assertIn("front sheet", flag["text"])
        self.assertIn("nearest is red", flag["text"])
        self.assertEqual((flag["frames"], flag["action"]["frame"], len(flag["action"]["also"])), ([0, 11], 0, 11))
        self.assertTrue(result["layers"][0]["sheet"])
        self.assertTrue(right.review()["layers"][0]["sheet"])

    # -- exposure and gaps -----------------------------------------------------------------------------------------------
    def test_frames_with_no_drawing_are_said(self):
        run = self.run_of()
        run.draw_all(range(4, 12))
        result = run.review()
        self.assertEqual(kinds(result), ["missing"])
        self.assertEqual((result["flags"][0]["frames"], result["flags"][0]["action"]["do"]), ([0, 3], "draw"))
        self.assertEqual([r["shown"] for r in result["layers"][0]["rows"][:5]], [None, None, None, None, 4])

    def test_a_figure_still_out_of_the_picture_needs_no_drawing(self):
        run = self.run_of(duration=12)
        self.s.set_pose_key(run.shot_id, run.cast["id"], 0, root={"pos": [-40.0, 0.0, 0.0], "yaw": 90.0})
        self.s.set_pose_key(run.shot_id, run.cast["id"], 6, root={"pos": [0.0, 0.0, 0.0], "yaw": 90.0})
        run.draw_all(range(9, 12))
        result = run.review()
        self.assertEqual(kinds(result), ["missing"])
        first, last = result["flags"][0]["frames"]
        self.assertGreaterEqual(first, 4)                 # the first frames, with the figure far off to the left, are nobody's fault
        self.assertEqual(last, 8)

    def test_a_redraw_already_waiting_is_said_and_the_approved_job_is_the_one_to_redraw(self):
        run = self.run_of()
        run.draw_rects(range(12), lambda f: BLUE if f == 5 else RED)
        doc = next(d for d in run.store.list("drawings", shot_id=run.shot_id) if d["frame"] == 5)
        waiting = {"id": new_id("job"), "type": "key", "status": "queued", "shot_id": run.shot_id, "layer_id": run.layer_id,
                   "drawing_id": doc["id"], "frame": 5, "title": "t", "request": {}, "frozen": None, "result": None}
        run.store.put("jobs", waiting)
        doc.update(job_id=waiting["id"], approved_job="job_made_it")
        run.store.put("drawings", doc)
        action = run.review()["flags"][0]["action"]
        self.assertEqual((action["frame"], action["job_id"], action["pending"]), (5, "job_made_it", {"job_id": waiting["id"], "status": "queued"}))
        doc.update(approved_job=None)
        run.store.put("drawings", doc)
        action = run.review()["flags"][0]["action"]
        self.assertEqual((action["job_id"], action["pending"]["status"]), (None, "queued"))   # no approved job to redraw: a key is asked for

    def test_exposure_and_cycles_are_composes_own(self):
        run = self.run_of(duration=16)
        run.draw_all(range(0, 4))
        self.s.update_layer(run.shot_id, run.layer_id, {"cycle": {"start": 0, "end": 4, "until": 16}})
        shot = run.shot
        layer = next(l for l in shot["layers"] if l["id"] == run.layer_id)
        rows = sequence.shown(run.store, shot, layer, 0, 15)
        frames, _by = compose._drawings(run.store, shot["id"], layer["id"], None)
        self.assertEqual([r["shown"] for r in rows], [timing.exposure(frames, f, layer["cycle"]) for f in range(16)])
        self.assertEqual([r["shown"] for r in rows][:8], [0, 1, 2, 3, 0, 1, 2, 3])
        self.assertEqual([r["cycle"] for r in rows][:6], [False] * 4 + [True] * 2)

    def test_the_frame_matrix_and_layer_pixels_are_what_render_frame_draws(self):
        run = self.run_of(duration=12, walk=True)
        run.draw_all((0, 6))
        self.s.update_layer(run.shot_id, run.layer_id, {"carry": True, "effects": [{"type": "shake", "amplitude": 6, "frequency": 3}]})
        for prop, value in (("x", 40), ("scale_x", 1.1), ("rotation", 4)):
            self.s.set_layer_key(run.shot_id, run.layer_id, prop, 0, 0 if prop == "x" or prop == "rotation" else 1.0)
            self.s.set_layer_key(run.shot_id, run.layer_id, prop, 11, value)
        self.s.set_camera_key(run.shot_id, 0, {"zoom": 1.0, "pan_x": 0, "pan_y": 0, "rotation": 0})
        self.s.set_camera_key(run.shot_id, 11, {"zoom": 1.2, "pan_x": 30, "pan_y": 10, "rotation": 3})
        shot = run.shot
        layer = next(l for l in shot["layers"] if l["id"] == run.layer_id)
        for f in (0, 3, 9):
            trace = []
            compose.render_frame(run.store, shot, f, "final", None, {}, 0.0, trace)
            quad = next(t["quad"] for t in trace if t["layer"]["id"] == layer["id"])
            rgba, m = compose.layer_rgba(run.store, shot, layer, f)
            blob, window = compose._drawings(run.store, shot["id"], layer["id"], None)[1][timing.exposure([0, 6], f)]
            img = compose._blob_image(run.store, blob)
            corners = [m @ np.array([x, y, 1.0]) for x, y in ((0, 0), (img.width, 0), (img.width, img.height), (0, img.height))]
            for got, want in zip([(c[0] / c[2], c[1] / c[2]) for c in corners], quad):
                self.assertAlmostEqual(got[0], want[0], delta=1e-6)
                self.assertAlmostEqual(got[1], want[1], delta=1e-6)
            # the frame matrix puts the window where the picture is (carry aside: a drawing held from another frame is carried)
            if timing.exposure([0, 6], f) == f:
                T = compose.frame_matrix(shot, layer, f)
                x, y, w, h = window
                for (px, py), want in zip(((x, y), (x + w, y), (x + w, y + h), (x, y + h)), quad):
                    q = T @ np.array([px, py, 1.0])
                    self.assertAlmostEqual(q[0] / q[2], want[0], delta=1e-6)
                    self.assertAlmostEqual(q[1] / q[2], want[1], delta=1e-6)
            self.assertEqual(rgba.size, (shot["width"], shot["height"]))

    # -- pictures --------------------------------------------------------------------------------------------------------
    def test_the_contact_sheet_outlines_flagged_frames_and_labels_every_frame(self):
        run = self.run_of()
        run.draw_all(range(12), shift=lambda f: (60, -10) if f == 6 else (0, 0))
        result = run.review()
        img = sequence.sheet(run.store, run.shot, result)
        self.assertEqual(img.mode, "RGB")
        self.assertLessEqual(img.width, 1300)
        arr = np.asarray(img).astype(int)
        high = np.array(sequence.COLOURS["high"])
        mark = (np.abs(arr - high).max(axis=2) == 0)
        self.assertGreater(mark.sum(), 600)                     # three frames outlined (5, 6, 7) and tagged
        cols = np.nonzero(mark.any(axis=0))[0]
        self.assertGreater(cols.max() - cols.min(), 100)
        clean = self.run_of()
        clean.draw_all(range(12))
        quiet = np.asarray(sequence.sheet(clean.store, clean.shot, clean.review())).astype(int)
        self.assertEqual(int((np.abs(quiet - high).max(axis=2) == 0).sum()), 0)    # nothing outlined on a clean run
        with_rig = np.asarray(sequence.sheet(clean.store, clean.shot, clean.review(), overlay=True)).astype(int)
        self.assertGreater(int(np.abs(with_rig - quiet).max(axis=2).astype(bool).sum()), 500)   # the mannequins show over them
        plain = np.asarray(sequence.sheet(clean.store, clean.shot, clean.review(), backdrop="plain")).astype(int)
        self.assertEqual(plain.shape, quiet.shape)

    def test_a_cell_can_show_a_candidate_in_place_of_the_drawing(self):
        run = self.run_of(duration=12, walk=True)
        run.draw_all(range(4))
        old_blob = run.store.put_blob_image(run.mannequin(2, recolor=swap_rb)[0])
        doc = next(d for d in run.store.list("drawings", shot_id=run.shot_id) if d["frame"] == 2)
        doc["history"] = [{"blob": old_blob, "job": None}]
        run.store.put("drawings", doc)
        shot = run.shot
        layer = next(l for l in shot["layers"] if l["id"] == run.layer_id)
        window = run.review(0, 3)["layers"][0]["window"]
        plain = sequence.cell(run.store, shot, [layer], 2, window, 320)
        swapped = sequence.cell(run.store, shot, [layer], 2, window, 320, swap=sequence.swap_for(run.store, shot, layer["id"], 2, old_blob))
        self.assertEqual(plain.size, swapped.size)
        self.assertGreater(int(np.abs(np.asarray(plain).astype(int) - np.asarray(swapped).astype(int)).max(axis=2).astype(bool).sum()), 300)
        self.assertFalse(plain.tobytes() == sequence.cell(run.store, shot, [layer], 3, window, 320).tobytes())
        again = sequence.cell(run.store, shot, [layer], 2, window, 320)
        self.assertTrue(plain.tobytes() == again.tobytes(), "a swap is for one picture only: the drawing itself is not changed")
        with self.assertRaises(sequence.SequenceError):
            sequence.swap_for(run.store, shot, layer["id"], 2, "0" * 64)
        self.assertEqual(sequence.swap_for(run.store, shot, layer["id"], 2, doc["blob"])[layer["id"]][2][0], doc["blob"])

    def test_candidates_are_the_earlier_approved_versions_and_redraws_waiting(self):
        run = self.run_of()
        run.draw_all(range(4))
        shot = run.shot
        doc = next(d for d in run.store.list("drawings", shot_id=run.shot_id) if d["frame"] == 1)
        earlier = run.store.put_blob_image(run.mannequin(1, recolor=swap_rb)[0])
        redraw = run.store.put_blob_image(run.mannequin(1, recolor=lambda rgb: rgb[..., [1, 0, 2]])[0])
        job = {"id": new_id("job"), "type": "key", "status": "review", "shot_id": run.shot_id, "layer_id": run.layer_id,
               "drawing_id": doc["id"], "frame": 1, "result": {"blob": redraw, "placement": [10, 20, 100, 200]},
               "request": {"note": "less pink"}, "frozen": None}
        run.store.put("jobs", job)
        doc["history"] = [{"blob": earlier, "job": None}]
        run.store.put("drawings", doc)
        info = run.review()["layers"][0]["drawings"][1]
        self.assertEqual([(c["kind"], c["blob"]) for c in info["candidates"]], [("earlier", earlier), ("redraw", redraw)])
        self.assertEqual(info["candidates"][1]["placement"], [10, 20, 100, 200])
        self.assertEqual(info["candidates"][1]["note"], "less pink")
        self.assertEqual(run.review()["layers"][0]["drawings"][2]["candidates"], [])
        redrawn = sequence.swap_for(run.store, shot, run.layer_id, 1, redraw)
        self.assertEqual(redrawn[run.layer_id][1], (redraw, [10, 20, 100, 200]))

    def test_a_range_that_is_too_long_or_a_layer_that_is_not_a_cel_is_refused_in_words(self):
        run = self.run_of(duration=20)
        run.draw_all(range(20))
        with self.assertRaisesRegex(sequence.SequenceError, "at most 240"):
            sequence.review(run.store, {**run.shot, "duration": 400}, run.layer_id, 0, 399)
        with self.assertRaisesRegex(sequence.SequenceError, "frames run from 0 to 19"):
            run.review(5, 40)
        bg = next(l for l in run.shot["layers"] if l["kind"] == "background")
        with self.assertRaisesRegex(sequence.SequenceError, "not a character"):
            sequence.review(run.store, run.shot, bg["id"], 0, 5)
        with self.assertRaisesRegex(sequence.SequenceError, "no layer"):
            sequence.review(run.store, run.shot, "lyr_nope", 0, 5)

    # -- a drawing held while the rig moves on ----------------------------------------------------------------------------
    def test_a_long_hold_then_a_jump_is_one_hold_with_the_numbers_of_shot_qa(self):
        run = self.run_of(duration=40)
        self.s.apply_preset(run.shot_id, run.cast["id"], 24, "wave_right")        # the pose moves on from frame 0, to the wave at 24
        for f in (0, 25):
            run.draw(f, *run.mannequin(f))
        result = run.review()
        self.assertEqual(kinds(result), ["hold"])           # the jump at 25 is the same cause: said once, not as a pop as well
        flag = result["flags"][0]
        shot = run.shot
        layer = next(l for l in shot["layers"] if l["id"] == run.layer_id)
        member = shot["cast"][0]
        r = qa._Rig(shot, member)
        errs = {f: qa.pose_error(r, shot, layer, member, 0, f) for f in range(1, 25)}   # shot_qa's own number, frame by frame
        worst = max(errs, key=errs.get)
        self.assertEqual(flag["numbers"]["bound"], qa.report.__defaults__[0])       # shot_qa's own limit
        self.assertEqual(flag["frames"], [min(f for f, e in errs.items() if e >= flag["numbers"]["bound"]), 24])
        self.assertEqual((flag["frame"], flag["numbers"]["pose_err"]), (worst, round(errs[worst], 4)))
        stale = [f for f in range(1, 25) if compose._stale(shot, layer, 0, f, None)]  # the animatic's own: where it stops showing it
        self.assertEqual(flag["numbers"]["stale_from"], stale[0] if stale else None)
        self.assertEqual(flag["score"], round(max(errs[worst] / flag["numbers"]["bound"], 1.6 if stale else 0.0), 2))
        self.assertEqual(flag["severity"], sequence._sev(flag["score"]))             # how bad: from how far the rig moved
        self.assertIn("hold the drawing of frame 0 while Bob’s pose moves on", flag["text"])
        self.assertIn("at frame 25 it jumps to the next drawing. Draw in-betweens between 0 and 25.", flag["text"])
        action = flag["action"]
        self.assertEqual((action["do"], action["between"], action["frame"], action["job_id"]), ("inbetween", [0, 25], 12, None))
        self.assertEqual([x["shown"] for x in result["layers"][0]["rows"][1:25]], [0] * 24)

    def test_a_long_hold_of_a_figure_that_does_not_move_is_not_a_hold(self):
        run = self.run_of(duration=40)
        for f in (0, 30):   # the same pose at 0 and at 30: it stands still between them, and the rig is the drawing's guide there
            self.s.set_pose_key(run.shot_id, run.cast["id"], f, joints={"l_shoulder": [20.0, 0.0, 0.0]})
        self.s.apply_preset(run.shot_id, run.cast["id"], 39, "wave_right")
        for f in (0, 25):
            run.draw(f, *run.mannequin(f))
        result = run.review(0, 29)
        self.assertEqual(result["flags"], [])
        self.assertEqual([x["shown"] for x in result["layers"][0]["rows"][1:25]], [0] * 24)    # held for a whole second, and fine

    def test_a_hold_is_judged_on_the_joints_that_show(self):
        # a close shot: the legs are out of the picture. A shin that swings below it is a pose error to shot_qa, and nobody's slideshow.
        run = Run(self.s, duration=40, w=1280, h=720).close_up()
        self.s.set_pose_key(run.shot_id, run.cast["id"], 24, joints={"l_knee": [90.0, 0.0, 0.0]})
        for f in (0, 25):
            run.draw(f, *run.mannequin(f))
        shot = run.shot
        layer = next(l for l in shot["layers"] if l["id"] == run.layer_id)
        self.assertGreater(qa.pose_error(qa._Rig(shot, shot["cast"][0]), shot, layer, shot["cast"][0], 0, 24), sequence.HOLD_POSE)
        result = run.review()
        self.assertEqual([f for f in result["flags"] if f["kind"] == "hold"], [])
        said = [u for u in result["unchecked"] if u["check"] == "hold"]       # said, with why, not skipped silently
        self.assertEqual(len(said), 1)
        self.assertIn("only where nothing shows", said[0]["reason"])
        self.assertIn("holds: Bob moves on from the drawing of frame 0", result["summary"])
        # the same shot, an arm that waves: that shows, and it is a hold
        wave = Run(self.s, duration=40, w=1280, h=720).close_up()
        self.s.apply_preset(wave.shot_id, wave.cast["id"], 24, "wave_right")
        for f in (0, 25):
            wave.draw(f, *wave.mannequin(f))
        holds = [f for f in wave.review()["flags"] if f["kind"] == "hold"]
        self.assertEqual([f["action"]["between"] for f in holds], [[0, 25]])
        self.assertLessEqual(holds[0]["numbers"]["in_view_err"], holds[0]["numbers"]["pose_err"])

    # -- a figure that runs off the picture, or is hidden by what stands in front ---------------------------------------------------
    def close_run(self, holdout=False, other=None, extra=False, **faults):
        """Twelve drawings of a close shot (the mannequin's own renders); frame 6 has the faults asked for: scale, shift,
        recolor, or the drawing of `other` (a run whose pose differs), or a block that goes on under the counter (`extra`)."""
        run = Run(self.s, duration=12, w=1280, h=720).close_up(holdout)
        for f in range(12):
            img, win = (other if f == 6 and other else run).mannequin(f, **(faults if f == 6 else {}))
            if extra and f == 6:   # it goes on where the counter is (the picture's lower two thirds here): nothing of it shows
                ImageDraw.Draw(img).rectangle([0, 300 - win[1], img.width, img.height], fill=(120, 80, 60, 255))
            run.draw(f, img, win)
        return run

    def test_a_figure_the_frame_cuts_off_is_judged_by_what_shows_of_it(self):
        clean = self.close_run().review()
        layer = clean["layers"][0]
        self.assertEqual(clean["flags"], [])
        self.assertTrue(layer["checked"]["fitting"])
        self.assertEqual((layer["checked"]["poses"], layer["checked"]["sizes"]), (12, 12))   # the pose and size checks ran on every drawing
        self.assertEqual([u["check"] for u in clean["unchecked"]], ["feet"])   # the one that could not run says so, and why
        self.assertIn("out of the picture", clean["unchecked"][0]["reason"])
        self.assertIn("though not everything could be checked: feet", clean["summary"])
        big = self.close_run(scale=1.25).review()["flags"]
        self.assertEqual([(f["kind"], f["numbers"]["dominant"], f["action"]["frame"]) for f in big], [("silhouette", "size", 6)])
        moved = self.close_run(shift=(70, 0)).review()["flags"]
        self.assertEqual([(f["kind"], f["numbers"]["dominant"], f["action"]["frame"]) for f in moved], [("silhouette", "shift", 6)])
        other = Run(self.s, duration=12, w=1280, h=720).close_up()
        self.s.apply_preset(other.shot_id, other.cast["id"], 6, "t_pose")
        wrong = self.close_run(other=other).review()["flags"]
        self.assertEqual([(f["kind"], f["action"]["frame"]) for f in wrong], [("pose", 6)])
        self.assertIn("of what shows", wrong[0]["text"])
        colour = self.close_run(recolor=swap_rb).review()["flags"]
        self.assertEqual([f["kind"] for f in colour], ["palette"])   # (what is read from the drawing itself does not depend on the cut)

    def test_what_stands_in_front_of_a_figure_is_left_out_on_both_sides(self):
        clean = self.close_run(holdout=True).review()
        self.assertEqual(clean["flags"], [])
        self.assertTrue(clean["layers"][0]["checked"]["fitting"])
        self.assertEqual((clean["layers"][0]["checked"]["poses"], clean["layers"][0]["checked"]["sizes"]), (12, 12))
        # a drawing that goes on under the counter, where nothing of it shows, is no pop, no change of size and no pose off the guide
        # (its colours are read from the drawing itself, whole: that block is another colour); the same drawing in the open is a pop
        hidden = [f["kind"] for f in self.close_run(holdout=0.35, extra=True).review()["flags"]]
        self.assertEqual([k for k in hidden if k != "palette"], [])
        shown = [f["kind"] for f in self.close_run(extra=True).review()["flags"]]
        self.assertIn("silhouette", shown)
        # what shows still counts
        big = self.close_run(holdout=True, scale=1.25).review()["flags"]
        self.assertEqual([(f["kind"], f["action"]["frame"]) for f in big][:1], [("silhouette", 6)])

    def test_what_a_check_could_not_look_at_is_said_with_the_reason(self):
        run = Run(self.s, duration=6, w=1280, h=720).close_up()
        wall = Image.new("RGBA", (1280, 720), (60, 40, 30, 255))
        self.s.add_layer(run.shot_id, "image", "Wall", blob=run.store.put_blob_image(wall), fit="cover")   # all of her is behind it
        run.draw_all(range(6))
        result = run.review()
        self.assertEqual(result["flags"], [])
        said = {u["check"]: u["reason"] for u in result["unchecked"]}
        self.assertEqual(set(said), {"feet", "pop", "pose", "size"})
        for check in ("pop", "pose", "size"):
            self.assertIn("hidden by what stands in front", said[check])
        self.assertTrue(result["summary"].startswith("Nothing flagged in frames 0–5, though not everything could be checked: "))
        self.assertIn("pose: Bob is out of the picture, or hidden", result["summary"])
        slit = Run(self.s, duration=6, w=1280, h=720).close_up()
        cover = Image.new("RGBA", (1280, 720), (60, 40, 30, 255))
        ImageDraw.Draw(cover).rectangle((600, 40, 680, 120), fill=(0, 0, 0, 0))                           # a slit: a sliver of her head
        self.s.add_layer(slit.shot_id, "image", "Wall", blob=slit.store.put_blob_image(cover), fit="cover")
        slit.draw_all(range(6))
        self.assertTrue(all("is in the picture" in u["reason"] for u in slit.review()["unchecked"] if u["check"] == "pose"))
        self.assertRegex(next(u for u in slit.review()["unchecked"] if u["check"] == "pose")["reason"], r"^only \d+% of Bob is in the picture")

    # -- the contact sheet: one crop for the whole run -----------------------------------------------------------------------------
    def test_every_tile_of_the_contact_sheet_is_the_same_crop_of_the_picture(self):
        run = self.run_of(duration=12)
        shot = run.shot
        ground = Image.new("RGB", (shot["width"], shot["height"]), (200, 210, 230))
        mark = ImageDraw.Draw(ground)
        for x in range(0, shot["width"], 40):
            mark.line([(x, 0), (x, shot["height"])], fill=(120 + x % 90, 90, 90))   # a ground with something to see everywhere
        bg = next(l for l in shot["layers"] if l["kind"] == "background")
        self.s.update_layer(run.shot_id, bg["id"], {"blob": run.store.put_blob_image(ground)})
        run.draw_all(range(12), scale=lambda f: 1.5 if f == 6 else 1.0)   # one drawing much bigger than its guide, sticking out of it
        result = run.review()
        lay = result["layers"][0]
        win = lay["window"]
        for row in lay["rows"]:   # the window holds every figure shown, the drawn one as well as the guide's
            x0, y0, x1, y1 = row["box"]
            self.assertTrue(win[0] <= x0 and win[1] <= y0 and x1 <= win[0] + win[2] and y1 <= win[1] + win[3], (row["f"], row["box"], win))
        sheet = sequence.sheet(run.store, shot, {**result, "flags": []}, backdrop="shot", width=1000)   # (no flagged tile outlined)
        win = sequence._merge_windows([win], shot)
        cols, cw, ch = sequence._layout(12, win[3] / win[2], 1000, 18, 4)
        layers = [next(l for l in shot["layers"] if l["id"] == run.layer_id)]
        tiles = []
        for f in range(12):
            x, y = 4 + (f % cols) * (cw + 4), 4 + (f // cols) * (ch + 18 + 4) + 18
            tile = np.asarray(sheet.crop((x, y, x + cw, y + ch)))
            want = sequence.cell(run.store, shot, layers, f, win, cw, "shot").resize((cw, ch), Image.LANCZOS)
            self.assertTrue(np.array_equal(tile, np.asarray(want)), f"tile {f} is not the run's window of frame {f}")
            tiles.append(tile)
        for tile in tiles[1:]:   # the top of the picture, where the figure never reaches: the same ground in every tile
            self.assertTrue(np.array_equal(tile[:3], tiles[0][:3]))

    def test_every_character_layer_is_reviewed_when_none_is_named(self):
        run = self.run_of()
        run.draw_all(range(12), recolor=lambda f: swap_rb if f % 2 else None)
        result = run.review(layer=False)
        self.assertEqual([x["id"] for x in result["layers"]], [run.layer_id])
        self.assertEqual(kinds(result), ["palette"])


    # -- a drawing under review, among its neighbours --------------------------------------------------------------------
    def test_a_drawing_under_review_stands_in_its_frame_and_is_held_like_an_approved_one(self):
        run = self.run_of()
        run.draw_all([0, 4, 8])
        shot = run.shot
        layer = next(l for l in shot["layers"] if l["id"] == run.layer_id)
        approved = next(d for d in run.store.list("drawings", shot_id=run.shot_id) if d["frame"] == 4)["blob"]
        job = run.candidate(4, *run.mannequin(4, recolor=swap_rb))
        self.assertEqual(sequence.candidate_jobs(run.store, run.shot_id), sequence.candidate_jobs(run.store, run.shot_id, [job["id"]]))
        cands = sequence.candidate_jobs(run.store, run.shot_id, [job["id"]])
        self.assertEqual((cands[0]["job_id"], cands[0]["frame"], cands[0]["placement"]), (job["id"], 4, job["result"]["placement"]))

        plain = sequence.shown(run.store, shot, layer, 0, 11)
        placed = sequence.shown(run.store, shot, layer, 0, 11, None, cands)
        self.assertEqual([r["blob"] for r in plain[4:8]], [approved] * 4)
        self.assertEqual([r["blob"] for r in placed[4:8]], [job["result"]["blob"]] * 4)          # at its frame, held until the next drawing
        self.assertEqual([r.get("candidate") for r in placed], [None] * 4 + [job["id"]] * 4 + [None] * 4)
        self.assertEqual([r["blob"] for r in placed[:4] + placed[8:]], [r["blob"] for r in plain[:4] + plain[8:]])
        doc = next(d for d in run.store.list("drawings", shot_id=run.shot_id) if d["frame"] == 4)
        self.assertEqual(doc["blob"], approved, "only the picture of the strip changes: the drawing in the store is still the approved one")

        # the pictures: frames 4 to 7 show the candidate, the others are as they were
        win = [0, 0, shot["width"], shot["height"]]
        for f, differs in ((3, False), (4, True), (7, True), (8, False)):
            a = sequence.cell(run.store, shot, [layer], f, win, 320, "plain")
            b = sequence.cell(run.store, shot, [layer], f, win, 320, "plain", 0.0, None, None, cands)
            self.assertEqual(a.tobytes() != b.tobytes(), differs, f)

        # the review judges it as a drawing of the shot: the odd colour is its fault, and it is redrawn by rejecting it
        res = sequence.review(run.store, shot, run.layer_id, 0, 11, candidates=cands)
        self.assertEqual(kinds(res), ["palette"])
        self.assertEqual(sequence.review(run.store, shot, run.layer_id, 0, 11)["flags"], [])
        action = res["flags"][0]["action"]
        self.assertEqual((action["frame"], action["job_id"], action["under_review"]), (4, job["id"], True))
        info = res["layers"][0]["drawings"][4]
        self.assertEqual((info["candidate"], info["blob"], [c["kind"] for c in info["candidates"]]), (True, job["result"]["blob"], ["approved"]))
        self.assertEqual(info["candidates"][0]["blob"], approved)
        self.assertEqual([c["job_id"] for c in res["candidates"]], [job["id"]])

        # the sheet outlines it in blue and says so; without it there is no blue
        blue = lambda im: int((np.asarray(im.convert("RGB")) == np.array(sequence.UNDER_REVIEW)).all(axis=2).sum())
        self.assertGreater(blue(sequence.sheet(run.store, shot, res, backdrop="plain", width=800)), 400)
        self.assertEqual(blue(sequence.sheet(run.store, shot, sequence.review(run.store, shot, run.layer_id, 0, 11), backdrop="plain",
                                             width=800)), 0)

    def test_an_edit_waiting_for_review_is_a_candidate_too(self):
        run = self.run_of()
        run.draw_all([0, 4, 8])
        shot = run.shot
        layer = next(l for l in shot["layers"] if l["id"] == run.layer_id)
        approved = next(d for d in run.store.list("drawings", shot_id=run.shot_id) if d["frame"] == 4)["blob"]
        key = run.candidate(4, *run.mannequin(4, shift=(1, 0)))
        edit = run.candidate(4, *run.mannequin(4, recolor=swap_rb), kind="edit", note="the legs are the wrong colour")   # the newest of the frame
        cands = sequence.candidate_jobs(run.store, run.shot_id)
        self.assertEqual([(c["type"], c["frame"], c["placement"]) for c in cands], [("key", 4, key["result"]["placement"]),
                                                                                     ("edit", 4, edit["result"]["placement"])])
        # it stands at its frame, as if approved, and is held over its exposure: the newest job of a frame is the one that shows
        placed = sequence.shown(run.store, shot, layer, 0, 11, None, cands)
        self.assertEqual([r["blob"] for r in placed[4:8]], [edit["result"]["blob"]] * 4)
        self.assertEqual([r.get("candidate") for r in placed], [None] * 4 + [edit["id"]] * 4 + [None] * 4)
        alone = sequence.candidate_jobs(run.store, run.shot_id, [key["id"]])
        self.assertEqual([r["blob"] for r in sequence.shown(run.store, shot, layer, 0, 11, None, alone)[4:8]], [key["result"]["blob"]] * 4)
        # the review judges it among its neighbours, and the dialog can set the drawing it would replace against it
        res = sequence.review(run.store, shot, run.layer_id, 0, 11, candidates=sequence.candidate_jobs(run.store, run.shot_id, [edit["id"]]))
        self.assertEqual(kinds(res), ["palette"])
        action = res["flags"][0]["action"]
        self.assertEqual((action["frame"], action["job_id"], action["under_review"]), (4, edit["id"], True))
        info = res["layers"][0]["drawings"][4]
        self.assertEqual((info["candidate"], info["blob"], [(c["kind"], c["blob"]) for c in info["candidates"]]),
                         (True, edit["result"]["blob"], [("approved", approved), ("redraw", key["result"]["blob"])]))
        self.assertEqual(info["candidates"][1]["label"], "Redraw waiting for review")
        ctx = sequence.context(run.store, shot, edit["id"])
        self.assertEqual((ctx["type"], ctx["frame"], ctx["shown"]), ("edit", 4, [4, 7]))
        self.assertEqual({c["kind"]: c["status"] for c in ctx["checks"]}["colour"], "flag")
        strip = sequence.strip(run.store, shot, edit["id"])
        self.assertGreater(int((np.asarray(strip.convert("RGB")) == np.array(sequence.UNDER_REVIEW)).all(axis=2).sum()), 400)   # outlined in blue

    def test_only_a_drawing_job_waiting_for_review_is_a_candidate(self):
        run = self.run_of()
        run.draw_all(range(4))
        waiting = run.candidate(1, *run.mannequin(1, recolor=swap_rb))
        done = run.candidate(2, *run.mannequin(2), status="approved")
        self.assertEqual([c["job_id"] for c in sequence.candidate_jobs(run.store, run.shot_id)], [waiting["id"]])
        for job_id, words in ((done["id"], "not waiting for review"), ("job_nope", "no job")):
            with self.assertRaisesRegex(sequence.SequenceError, words):
                sequence.candidate_jobs(run.store, run.shot_id, [job_id])
        reference = {"id": new_id("job"), "type": "reference_view", "status": "review", "shot_id": run.shot_id,
                     "result": {"blob": waiting["result"]["blob"]}}
        run.store.put("jobs", reference)
        with self.assertRaisesRegex(sequence.SequenceError, "not a key drawing, in-between or edit"):
            sequence.context(run.store, run.shot, reference["id"])

    def test_a_batch_waiting_for_review_is_judged_among_its_own_drawings(self):
        run = self.run_of(duration=24, walk=True)
        jobs = {}
        for f in (0, 6, 12, 18):   # four keys drawn at once, none approved yet
            run.store.put("drawings", {"id": new_id("drw"), "shot_id": run.shot_id, "layer_id": run.layer_id, "frame": f, "status": "review",
                                       "origin": "key", "level": 0, "blob": None, "job_id": None, "history": [], "placement": None})
            jobs[f] = run.candidate(f, *run.mannequin(f))
        alone = sequence.context(run.store, run.shot, jobs[12]["id"], neighbours=False)
        self.assertEqual({c["kind"]: c["status"] for c in alone["checks"]}["size"], "unchecked")   # (what it said before: too few drawings)
        self.assertEqual((alone["neighbours"], alone["waiting"]), ("approved", []))
        ctx = sequence.context(run.store, run.shot, jobs[12]["id"])
        status = {c["kind"]: c for c in ctx["checks"]}
        self.assertEqual(status["size"]["status"], "ok", status["size"]["text"])         # the others stand in their frames: a typical size
        self.assertEqual(status["pose"]["status"], "ok", status["pose"]["text"])
        self.assertEqual((ctx["before"], ctx["after"]), (6, 18))
        self.assertEqual(ctx["neighbours"], "waiting")
        self.assertEqual([(w["frame"], w["job_id"]) for w in ctx["waiting"]], [(f, jobs[f]["id"]) for f in (0, 6, 18)])   # marked as such
        self.assertIn("frames 0, 6 and 18 around it are waiting for review too", ctx["summary"])
        px = np.asarray(sequence.strip(run.store, run.shot, jobs[12]["id"]).convert("RGB"))
        self.assertGreater(int((px == np.array(sequence.UNDER_REVIEW)).all(axis=2).sum()), 300)   # this one in blue...
        self.assertGreater(int((px == np.array(sequence.WAITING)).all(axis=2).sum()), 300)         # ...the others waiting, in grey
        bad = run.candidate(6, *run.mannequin(6, recolor=swap_rb))   # a neighbour with a fault is named, and how to answer it said
        ctx = sequence.context(run.store, run.shot, jobs[12]["id"])
        colour = {c["kind"]: c for c in ctx["checks"]}["colour"]
        self.assertEqual(colour["status"], "flag", colour["text"])
        self.assertIn("frame 6, also waiting for review: reject it with the note", colour["text"])
        self.assertIn(bad["id"], [w["job_id"] for w in ctx["waiting"]])

    def test_a_placement_fixed_in_review_is_judged_again(self):
        run = self.run_of(duration=12)
        run.draw_all(range(12))
        image, window = run.mannequin(6)
        job = run.candidate(6, image, [window[0] + 40, window[1], window[2], window[3]])
        first = sequence.review(run.store, run.shot, run.layer_id, 0, 11, candidates=sequence.candidate_jobs(run.store, run.shot_id, [job["id"]]))
        self.assertIn("silhouette", kinds(first))                                  # 40 px off its place: a pop
        self.s.set_placement(window, job_id=job["id"], by="user")                 # the person drags it where it belongs
        again = sequence.review(run.store, run.shot, run.layer_id, 0, 11, candidates=sequence.candidate_jobs(run.store, run.shot_id, [job["id"]]))
        self.assertNotIn("silhouette", kinds(again), "the same frames, the new window: not the answer kept for the old one")

    def test_the_context_judges_the_drawing_among_its_neighbours_and_the_guide(self):
        run = self.run_of(duration=24, walk=True)
        run.draw_all(range(24))
        other = self.run_of(duration=24, walk=True)
        self.s.apply_preset(other.shot_id, other.cast["id"], 12, "t_pose")

        fits = run.candidate(12, *run.mannequin(12, shift=(1, 0)))          # the same drawing, a pixel to the right
        ctx = sequence.context(run.store, run.shot, fits["id"])
        self.assertEqual((ctx["frame"], ctx["frames"], ctx["shown"], ctx["before"], ctx["after"]), (12, list(range(9, 16)), [12, 12], 11, 13))
        self.assertEqual([c["kind"] for c in ctx["checks"]], ["pop", "colour", "slip", "size", "pose"])
        self.assertTrue(ctx["fits"], ctx["summary"])
        self.assertEqual({c["kind"]: c["status"] for c in ctx["checks"]}["pose"], "ok")
        self.assertGreater(ctx["overlap"], 0.6)
        self.assertIn("cannot judge acting", ctx["limits"])

        cases = {"colour": run.mannequin(12, recolor=swap_rb), "pop": run.mannequin(12, shift=(30, 0)),
                 "size": run.mannequin(12, scale=1.25), "pose": other.mannequin(12)}
        for kind, (image, window) in cases.items():
            job = run.candidate(12, image, window)
            ctx = sequence.context(run.store, run.shot, job["id"])
            status = {c["kind"]: c for c in ctx["checks"]}
            flagged = [k for k, c in status.items() if c["status"] == "flag"]
            self.assertIn("pop" if kind == "size" else kind, flagged, (kind, ctx["summary"]))   # (a drawing the wrong size pops in size)
            self.assertFalse(ctx["fits"])
            self.assertIn("before approving", ctx["summary"])
            self.assertTrue(all(f["action"]["under_review"] and f["action"]["job_id"] == job["id"] for f in ctx["flags"]
                                if f["action"]["frame"] == 12), kind)
        pose = status["pose"]
        self.assertLess(ctx["overlap"], ctx["overlap_median"] - sequence.POSE_IOU)
        self.assertIn("does not follow the guide", pose["text"])
        self.assertTrue(pose["flag"].startswith("flag"))

        # the strip: the frames as they are, then with the guide over them; the drawing under review outlined in blue
        strip = sequence.strip(run.store, run.shot, job["id"])
        one_row = sequence.sheet(run.store, run.shot, sequence._context_view(run.store, run.shot, job["id"])[1], width=1600,
                                 columns=7, frames=ctx["frames"])
        self.assertGreater(strip.height, one_row.height * 1.9)
        self.assertEqual(sequence.context(run.store, run.shot, job["id"])["flags"], ctx["flags"])   # (the same answer again)

    def test_a_key_held_for_long_asks_for_in_betweens_and_not_a_redraw(self):
        run = self.run_of(duration=40, walk=True)
        run.draw_all(range(0, 40, 8))
        job = run.candidate(16, *run.mannequin(16, shift=(1, 0)))
        ctx = sequence.context(run.store, run.shot, job["id"])
        self.assertEqual((ctx["frames"][-2:], ctx["shown"], ctx["after"]), ([23, 24], [16, 23], 24))   # (the cut to the next key is in the strip)
        pop = next(c for c in ctx["checks"] if c["kind"] == "pop")
        self.assertEqual(pop["status"], "note")
        self.assertIn("in-betweens", pop["text"])
        self.assertTrue(ctx["fits"], "the drawing itself is fine: what is missing is the drawings between")
        self.assertEqual([(g["action"]["do"], g["action"]["between"]) for g in ctx["gaps"]],
                         [("inbetween", [8, 16]), ("inbetween", [16, 24])])   # (the hold that comes to it, and the one it starts)


class SequenceRoutesTest(StudioCase):
    """The routes and the MCP tool, the way the interface and the director use them."""

    def make(self, faulty=True):
        run = Run(self.studio)
        run.draw_all(range(12), recolor=(lambda f: swap_rb if f % 2 else None) if faulty else None)
        return run

    def get(self, path):
        with urllib.request.urlopen(self.url + path, timeout=120) as r:
            return r.read(), r.headers.get("Content-Type", "")

    def test_the_review_route_answers_with_flags_and_the_sheet_and_frames_as_pictures(self):
        run = self.make()
        base = f"/api/shots/{run.shot_id}"
        body, ctype = self.get(f"{base}/sequence?layer={run.layer_id}&start=0&end=11")
        data = json.loads(body)
        self.assertEqual([f["kind"] for f in data["flags"]], ["palette"])
        self.assertEqual((data["start"], data["end"]), (0, 11))
        self.assertEqual(data["layers"][0]["rows"][3]["shown"], 3)
        sheet, ctype = self.get(f"{base}/sequence.png?layer={run.layer_id}&start=0&end=11&w=900")
        self.assertEqual(ctype, "image/png")
        self.assertLessEqual(Image.open(io.BytesIO(sheet)).width, 920)
        win = ",".join(str(x) for x in data["layers"][0]["window"])
        one, _ = self.get(f"{base}/sequence/frame.png?layer={run.layer_id}&f=3&w=400&win={win}")
        self.assertEqual(Image.open(io.BytesIO(one)).width, 400)
        over, _ = self.get(f"{base}/sequence/frame.png?layer={run.layer_id}&f=3&w=400&win={win}&overlay=1&backdrop=plain")
        self.assertNotEqual(one, over)
        for bad in (f"{base}/sequence?layer={run.layer_id}&start=5&end=99", f"{base}/sequence?layer=lyr_x&start=0&end=3",
                    f"{base}/sequence/frame.png?layer={run.layer_id}&f=3&use={'0' * 64}&at=3",
                    f"{base}/sequence/frame.png?layer={run.layer_id}&f=3&win=1,2", f"{base}/sequence/frame.png?layer={run.layer_id}&f=99"):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                self.get(bad)
            self.assertEqual(caught.exception.code, 400, bad)
            self.assertTrue(json.loads(caught.exception.read())["error"])
            caught.exception.close()

    def test_the_director_gets_the_sheet_and_the_flags_in_words(self):
        run = self.make()
        res = self.mcp.call("review_sequence", shot_id=run.shot_id, layer_id=run.layer_id, start=0, end=11)
        self.assertFalse(res.get("isError"), res)
        image, text = res["content"]
        self.assertEqual((image["type"], image["mimeType"]), ("image", "image/png"))
        shown = Image.open(io.BytesIO(__import__("base64").b64decode(image["data"])))
        self.assertGreater(shown.width, 600)
        words = text["text"]
        self.assertIn("Contact sheet", words)
        self.assertIn("Colour flicker", words)
        self.assertIn("draw_key", words)                       # a drawing made without a job: the way to redraw it is a new key
        self.assertIn("cannot judge acting", words)
        calm = Run(self.studio)
        calm.draw_all(range(12))
        says = self.mcp.call("review_sequence", shot_id=calm.shot_id, start=0, end=11, overlay=True)["content"][1]["text"]
        self.assertIn("Nothing flagged", says)
        long = self.mcp.call("review_sequence", shot_id=run.shot_id, start=0, end=60)
        self.assertTrue(long["isError"])
        self.assertIn("at most 48", long["content"][0]["text"])
        self.assertTrue(self.mcp.call("review_sequence", shot_id=run.shot_id, layer_id="lyr_nope", start=0, end=3)["isError"])

    def test_a_hold_is_answered_with_the_in_betweens_and_what_was_not_checked_is_said(self):
        run = Run(self.studio, duration=40)
        self.studio.apply_preset(run.shot_id, run.cast["id"], 24, "wave_right")
        for f in (0, 25):
            run.draw(f, *run.mannequin(f))
        data = json.loads(self.get(f"/api/shots/{run.shot_id}/sequence?layer={run.layer_id}&start=0&end=30")[0])
        self.assertEqual([(f["kind"], f["action"]["do"], f["action"]["between"]) for f in data["flags"]], [("hold", "inbetween", [0, 25])])
        self.assertEqual({u["check"] for u in data["unchecked"]}, {"pose", "size"})   # two drawings: no typical one to judge by
        self.assertIn("Not checked, and why: ", data["summary"])
        text = self.mcp.call("review_sequence", shot_id=run.shot_id, layer_id=run.layer_id, start=0, end=30)["content"][1]["text"]
        self.assertIn("Held while the pose moves on", text)
        self.assertRegex(text, r"plan_inbetweens .*start 0 end 25")        # the call that answers it, with the note as its direction
        self.assertIn("Not checked, and why: ", text)

    def test_a_drawing_with_a_job_is_redrawn_through_that_job(self):
        run = self.make()
        job = self.studio._new_job("key", "claude", shot_id=run.shot_id, layer_id=run.layer_id, frame=1, title="Bob key f1")
        doc = next(d for d in self.studio.store.list("drawings", shot_id=run.shot_id) if d["frame"] == 1)
        doc.update(approved_job=job["id"], job_id=job["id"])
        self.studio.store.put("drawings", doc)
        data = json.loads(self.get(f"/api/shots/{run.shot_id}/sequence?layer={run.layer_id}&start=0&end=11")[0])
        self.assertEqual(data["flags"][0]["action"]["job_id"], job["id"])
        text = self.mcp.call("review_sequence", shot_id=run.shot_id, layer_id=run.layer_id, start=0, end=11)["content"][1]["text"]
        self.assertIn(f"job_redraw {job['id']}", text)


    def test_a_drawing_in_review_is_shown_in_its_shot_by_the_routes(self):
        run = Run(self.studio, duration=24, walk=True)
        run.draw_all(range(24))
        job = run.candidate(12, *run.mannequin(12, shift=(30, 0)))
        body, ctype = self.get(f"/api/jobs/{job['id']}/context")
        ctx = json.loads(body)
        self.assertEqual((ctx["job_id"], ctx["frame"], ctx["fits"]), (job["id"], 12, False))
        self.assertEqual([c["kind"] for c in ctx["checks"]], ["pop", "colour", "slip", "size", "pose"])
        strip, ctype = self.get(f"/api/jobs/{job['id']}/context.png?w=1000")
        self.assertEqual(ctype, "image/png")
        self.assertLessEqual(Image.open(io.BytesIO(strip)).width, 1010)
        # the review and its pictures take the candidate by id
        base = f"/api/shots/{run.shot_id}"
        data = json.loads(self.get(f"{base}/sequence?layer={run.layer_id}&start=9&end=15&candidates={job['id']}")[0])
        self.assertEqual([c["job_id"] for c in data["candidates"]], [job["id"]])
        self.assertEqual([r.get("candidate") for r in data["layers"][0]["rows"]], [None] * 3 + [job["id"]] + [None] * 3)
        self.assertEqual(json.loads(self.get(f"{base}/sequence?layer={run.layer_id}&start=9&end=15&candidates=all")[0])["candidates"][0]["job_id"],
                         job["id"])
        win = ",".join(str(x) for x in data["layers"][0]["window"])
        frame = f"{base}/sequence/frame.png?layer={run.layer_id}&f=12&w=400&win={win}"
        self.assertNotEqual(self.get(frame)[0], self.get(frame + f"&candidates={job['id']}")[0])
        for bad in (f"/api/jobs/job_nope/context", f"{base}/sequence?layer={run.layer_id}&start=9&end=15&candidates=job_nope"):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                self.get(bad)
            self.assertIn(caught.exception.code, (400, 404), bad)
            self.assertTrue(json.loads(caught.exception.read())["error"])
            caught.exception.close()
        done = run.candidate(3, *run.mannequin(3), status="approved")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.get(f"/api/jobs/{done['id']}/context")
        self.assertEqual(caught.exception.code, 400)
        caught.exception.close()

    def test_job_get_of_an_edit_in_review_carries_it_in_its_shot_too(self):
        run = Run(self.studio, duration=24, walk=True)
        run.draw_all(range(24))
        job = run.candidate(12, *run.mannequin(12, recolor=swap_rb), kind="edit", note="legs")
        res = self.mcp.call("job_get", job_id=job["id"])
        self.assertFalse(res.get("isError"), res)
        first, image, words = res["content"]
        self.assertEqual(json.loads(first["text"])["type"], "edit")                       # the job in full, as before
        self.assertEqual((image["type"], image["mimeType"]), ("image", "image/png"))
        self.assertIn("In its shot: the edit of the drawing of frame 12", words["text"])
        self.assertIn("- Colour: [", words["text"])                                        # the colours changed against its neighbours
        self.assertIn(f"job_reject {job['id']} regenerate=true", words["text"])
        data = json.loads(self.get(f"/api/jobs/{job['id']}/context")[0])
        self.assertEqual((data["type"], data["frame"]), ("edit", 12))
        approved = run.candidate(3, *run.mannequin(3), kind="edit", status="approved")   # one that is not waiting is only the job
        self.assertEqual([c["type"] for c in self.mcp.call("job_get", job_id=approved["id"])["content"]], ["text"])

    def test_job_get_carries_the_drawing_in_its_shot_and_what_the_checks_found(self):
        run = Run(self.studio, duration=24, walk=True)
        run.draw_all(range(24))
        other = Run(self.studio, duration=24, walk=True)
        self.studio.apply_preset(other.shot_id, other.cast["id"], 12, "t_pose")
        job = run.candidate(12, *other.mannequin(12), note="arms out")
        res = self.mcp.call("job_get", job_id=job["id"])
        self.assertFalse(res.get("isError"), res)
        first, image, words = res["content"]
        self.assertEqual(json.loads(first["text"])["id"], job["id"])                       # the job in full, as before
        self.assertEqual((image["type"], image["mimeType"]), ("image", "image/png"))
        strip = Image.open(io.BytesIO(base64.b64decode(image["data"])))
        self.assertGreater(strip.width, 900)
        text = words["text"]
        self.assertIn("In its shot: the drawing of frame 12", text)
        self.assertIn("frames 9-15", text)
        self.assertIn("- Pose: [", text)                                                  # the pose does not follow the guide here
        self.assertIn("does not follow the guide", text)
        self.assertIn("- Pop: ok", text)
        self.assertIn(f"job_reject {job['id']} regenerate=true", text)                    # still in review: reject it, with the note
        self.assertIn("cannot judge acting", text)
        calm = run.candidate(12, *run.mannequin(12, shift=(1, 0)))
        says = self.mcp.call("job_get", job_id=calm["id"])["content"][2]["text"]
        self.assertIn("Nothing flagged", says)
        self.assertNotIn("job_reject", says)
        # a job that is not a drawing waiting for review is the job and nothing else
        done = run.candidate(3, *run.mannequin(3), status="approved")
        plain = self.mcp.call("job_get", job_id=done["id"])
        self.assertEqual([c["type"] for c in plain["content"]], ["text"])
        self.assertEqual(json.loads(plain["content"][0]["text"])["status"], "approved")
        self.assertEqual(self.mcp.call("job_get", job_id="job_nope")["isError"], True)
        listed = self.mcp.rpc("tools/list")["result"]["tools"]
        self.assertTrue(next(t for t in listed if t["name"] == "job_get")["annotations"]["readOnlyHint"])


if __name__ == "__main__":
    unittest.main()
