"""Sequence review (animator/sequence.py): a run of frames judged from the drawn pixels, in frame space, against the rig.

The drawings here are made of the mannequin itself (guide.render_mannequins, cropped to the figure and put back at its window,
exactly as an approved drawing is stored), so a clean run follows the rig to the pixel; faults are then made on purpose: a
colour swapped, a drawing moved or scaled, a figure that drifts off its planted feet. No model turn is started."""

import io
import json
import math
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import numpy as np
from PIL import Image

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

    def test_a_held_drawing_dragged_along_by_carry_slides_the_foot(self):
        run = self.run_of(duration=24, walk=True)
        self.s.update_layer(run.shot_id, run.layer_id, {"carry": True})
        for f in (0, 12):
            run.draw(f, *run.mannequin(f))
        result = run.review()
        flags = [f for f in result["flags"] if f["kind"] == "contact"]
        self.assertTrue(flags)
        for flag in flags:
            self.assertTrue(flag["numbers"]["held"])
            self.assertEqual(flag["action"]["do"], "draw")      # not a redraw of the held drawing: a drawing of its own there
            self.assertIn("carry off", flag["action"]["note"])
        for pop in (f for f in result["flags"] if f["kind"] == "silhouette" and f["numbers"].get("hold")):   # a cause is said once
            for flag in flags:
                self.assertFalse(pop["frames"][0] <= flag["frames"][1] + 1 and flag["frames"][0] - 1 <= pop["frames"][1], (pop, flag))

    def test_feet_that_stay_put_do_not_slip_while_the_body_sways(self):
        run = self.run_of(duration=12)
        run.draw_all(range(12), shift=lambda f: (0, 0))
        self.assertEqual(run.review()["flags"], [])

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

    def test_every_character_layer_is_reviewed_when_none_is_named(self):
        run = self.run_of()
        run.draw_all(range(12), recolor=lambda f: swap_rb if f % 2 else None)
        result = run.review(layer=False)
        self.assertEqual([x["id"] for x in result["layers"]], [run.layer_id])
        self.assertEqual(kinds(result), ["palette"])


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


if __name__ == "__main__":
    unittest.main()
