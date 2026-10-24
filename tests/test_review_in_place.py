"""Reviewing in the shot (docs/design.md "Reviewing in the shot"): drawings waiting for review seen in place, edits of one part of a drawing
(the image model is given a crop; the studio pastes its answer back under a feathered mark, so nothing outside the mark can change), the two
fixes that need no model, placement fixes, and the review policy through all of it. No model turn is ever started: the queue runs the offline
fake Codex (tests/fake_codex.py), which answers an edit crop with the same picture drifted a few pixels and the marked area painted red."""

import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from animator import compose, framing, regions, server, sees
from animator.studio import Forbidden, StudioError
from tests.test_engine import FAKE, drain
from tests.test_face_layers import FaceCase, mask as color_mask
from tests.test_mcp import StudioCase

VIEWS = ("front", "side", "back", "three_quarter_bust")
SKIN, SHIRT, GLOVE = (240, 205, 175), (60, 90, 170), (212, 160, 138)   # (a hand a little off, as a model draws one)


def png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def figure(shirt=SHIRT, hand=SKIN, hand_x=842) -> Image.Image:
    """A line-art character on a 1024 x 1536 cut-out canvas: head, body, legs, one hand held out at (hand_x, 700)."""
    im = Image.new("RGBA", (1024, 1536), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    line = (24, 22, 30, 255)
    d.polygon([(392, 520), (632, 520), (652, 1020), (372, 1020)], fill=shirt + (255,), outline=line)
    d.rectangle((402, 1020, 504, 1450), fill=(52, 56, 76, 255), outline=line, width=7)
    d.rectangle((520, 1020, 622, 1450), fill=(52, 56, 76, 255), outline=line, width=7)
    d.ellipse((382, 250, 642, 520), fill=SKIN + (255,), outline=line, width=7)
    d.line([(632, 545), (hand_x - 40, 700)], fill=shirt + (255,), width=52)
    d.ellipse((hand_x - 62, 638, hand_x + 62, 762), fill=hand + (255,), outline=line, width=7)
    return im


class ReviewCase(unittest.TestCase):
    """Mara (every view approved), a one-second shot with her cast, a window for her drawings. The previs gate is off."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ.pop("FAKE_CODEX_MODE", None)
        self.s = s = server.build(self.tmp.name, start_engine=False)
        s.update_settings({"codex_command": FAKE, "require_previs": False})
        self.mara = s.create_asset("character", "Mara", "courier with a green scarf")
        for v in VIEWS:
            s.import_view(self.mara["id"], v, png(figure()))
        self.project = s.create_project("Pilot")
        self.shot = s.create_shot(self.project["id"], "Leap", "Mara holds out her hand", seconds=2)
        self.cast = s.add_cast(self.shot["id"], self.mara["id"])
        self.layer = self.cast["layer_id"]
        self.win = [560.0, 90.0, 683.33, 1025.0]   # the window of the frame her drawings are placed in (1024 x 1536 into it)

    def tearDown(self):
        self.s.engine.stop()
        self.tmp.cleanup()

    # -- makers -----------------------------------------------------------------------------------------------------------------------------
    def drawing(self, frame, img=None, placement=None, origin="key", status="approved"):
        """A drawing with an approved picture and the job that approved it (status 'review': a candidate: the job waits)."""
        s = self.s
        shot = s.shot(self.shot["id"])
        d = s._new_drawing(shot, s._layer(shot, self.layer), frame, origin)
        blob = s.store.put_blob_image(img or figure())
        placement = list(placement or self.win)
        fields = dict(shot_id=self.shot["id"], layer_id=self.layer, drawing_id=d["id"], frame=frame, review_class=origin, title=f"Mara · {origin} f{frame}",
                      result={"blob": blob, "placement": placement}, frozen={"placement": placement, "images": [], "prompt": "", "size": [1024, 1536]})
        job = s._new_job(origin, "claude", status=status, **fields)
        job["events"] = [{"ts": 100.0, "status": "running", "by": "codex-1", "message": ""}, {"ts": 160.0, "status": "review", "by": "codex-1", "message": ""}]
        s.store.put("jobs", job)
        if status == "approved":
            d.update({"blob": blob, "status": "approved", "placement": placement, "approved_job": job["id"], "job_id": job["id"]})
            s.store.put("drawings", d)
        return s.store.get("drawings", d["id"]), job

    def frame_px(self, f, **kw):
        return np.asarray(compose.render_frame(self.s.store, self.s.shot(self.shot["id"]), f, mode="final", size=(480, 270), **kw)).astype(int)

    def hand_region(self, pad=0):
        """The hand of figure() as a rectangle of frame pixels (the window maps 1024 x 1536 image pixels onto it)."""
        x, y, w, h = self.win
        k = w / 1024
        return {"x": x + (780 - pad) * k, "y": y + (576 - pad) * k, "w": (124 + 2 * pad) * k, "h": (124 + 2 * pad) * k}


class CandidatesInPlaceTest(ReviewCase):
    def test_a_candidate_is_drawn_in_place_only_when_asked_and_never_exported(self):
        s = self.s
        self.drawing(0, figure(shirt=(200, 30, 30)))
        cand_win = [self.win[0] + 80, self.win[1], self.win[2], self.win[3]]
        d, job = self.drawing(12, figure(shirt=(30, 200, 30)), cand_win, origin="inbetween", status="review")
        plain, shown = self.frame_px(12), self.frame_px(12, candidates=True)
        self.assertGreater(shown[150, 245 + 20, 1] - shown[150, 245 + 20, 0], 100, "green: the candidate's shirt, 80 frame pixels to the right")
        self.assertGreater(plain[150, 225, 0] - plain[150, 225, 1], 100, "red: the approved drawing's shirt, held")
        self.assertLess(plain[150, 245 + 20, 1], 100, "and nothing of the candidate without the flag")
        # it holds through the frames after it, like an approved drawing, until the next drawing; before it the layer shows what it showed
        self.assertGreater(self.frame_px(20, candidates=True)[150, 265, 1], 150)
        self.assertGreater(self.frame_px(6, candidates=True)[150, 225, 0], 150)
        # marked: an outline in amber round what it draws, and the words "IN REVIEW" above it
        amber = ((shown[..., 0] > 240) & (shown[..., 1] > 170) & (shown[..., 1] < 210) & (shown[..., 2] < 80))
        self.assertGreater(int(amber.sum()), 200)
        self.assertEqual(int(((plain[..., 0] > 240) & (plain[..., 1] > 170) & (plain[..., 1] < 210) & (plain[..., 2] < 80)).sum()), 0)
        # exports never show it: every frame of a PNG export is the plain render
        out = Path(self.tmp.name) / "exp.zip"
        compose.export(s.store, s.shot(self.shot["id"]), out, fmt="png", mode="final")
        import zipfile
        with zipfile.ZipFile(out) as z:
            frame12 = np.asarray(Image.open(io.BytesIO(z.read("frame_0012.png"))).convert("RGB").resize((480, 270))).astype(int)
        self.assertLess(abs(frame12 - plain).mean(), 3.0)
        self.assertGreater(abs(frame12 - shown).mean(), 1.0)
        # once approved it is just a drawing: shown without the flag, and no longer marked
        s.approve(job["id"], "user")
        after = self.frame_px(12)
        self.assertGreater(after[150, 265, 1], 150)
        self.assertEqual(int(((after[..., 0] > 240) & (after[..., 1] > 170) & (after[..., 1] < 210) & (after[..., 2] < 80)).sum()), 0)

    def test_the_frame_route_and_the_director_tool_take_the_flag(self):
        s = self.s
        self.drawing(0, figure(shirt=(200, 30, 30)))
        self.drawing(12, figure(shirt=(30, 200, 30)), None, origin="inbetween", status="review")
        route = next(fn for m, rx, fn in server.ROUTES if m == "GET" and rx.match(f"/api/shots/{self.shot['id']}/frame.png"))
        q = {"f": "12", "mode": "final", "w": "240"}
        plain = np.asarray(Image.open(io.BytesIO(route(s, {"id": self.shot["id"]}, q, {}, "claude").data)).convert("RGB")).astype(int)
        shown = np.asarray(Image.open(io.BytesIO(route(s, {"id": self.shot["id"]}, {**q, "candidates": "1"}, {}, "claude").data)).convert("RGB")).astype(int)
        self.assertGreater(abs(plain - shown).mean(), 0.5)
        from animator import mcp
        self.assertIn("candidates", mcp.TOOLS["render_frame"]["def"]["inputSchema"]["properties"])
        self.assertIn("region", mcp.TOOLS["job_redraw"]["def"]["inputSchema"]["properties"])

    def test_candidates_say_where_they_will_sit_and_what_they_replace(self):
        s = self.s
        old, _ = self.drawing(12, figure(shirt=(200, 30, 30)))
        moved = [self.win[0] + 40, self.win[1] + 10, self.win[2], self.win[3]]
        _d, redo = self.drawing(24, figure(), moved, origin="key", status="review")
        s.store.put("drawings", {**old})   # (a redraw of frame 12: a second job for its drawing, in review)
        new_blob = s.store.put_blob_image(figure(shirt=(30, 200, 30)))
        job = s._new_job("key", "claude", status="review", shot_id=self.shot["id"], layer_id=self.layer, drawing_id=old["id"], frame=12, review_class="key",
                         title="Mara · key f12 (again)", result={"blob": new_blob}, frozen={"images": [], "prompt": "", "size": [1024, 1536],
                                                                                                "placement": self.win})
        got = s.candidates(self.shot["id"])
        self.assertEqual([c["frame"] for c in got], [12, 24])
        by = {c["job_id"]: c for c in got}
        self.assertEqual(by[job["id"]]["placement"], self.win, "the window the job was frozen with, as approve would store it")
        self.assertEqual(by[job["id"]]["base"]["blob"], old["blob"], "what it would replace: the approved drawing")
        self.assertEqual(by[job["id"]]["base"]["label"], "the current drawing")
        self.assertIsNone(by[redo["id"]]["base"], "a first drawing replaces nothing")
        self.assertEqual(by[redo["id"]]["placement"], moved, "registration's own window (result.placement) wins")
        self.assertEqual((by[redo["id"]]["who"], by[redo["id"]]["review_class"]), ("Mara", "key"))
        self.assertEqual(s.approve(redo["id"], "user")["status"], "approved")
        self.assertEqual([c["frame"] for c in s.candidates(self.shot["id"])], [12], "an approved drawing is no candidate")


class PlatesInPlaceTest(ReviewCase):
    """A background plate waiting for review stands on its layer as approving it would put it, outlined and marked, only when asked."""

    def bg(self):
        return next(l["id"] for l in self.s.shot(self.shot["id"])["layers"] if l["kind"] == "background")

    def plate(self, img, placement=None, projection=None, frame=0):
        s = self.s
        job = s._new_job("background", "claude", status="review", shot_id=self.shot["id"], layer_id=self.bg(), frame=frame, review_class="background",
                         title="Leap · Background", result={"blob": s.store.put_blob_image(img)},
                         frozen={"placement": list(placement or [-96, -54, 2112, 1188]), "projection": projection, "images": [], "prompt": ""})
        job["events"] = [{"ts": 100.0, "status": "review", "by": "codex-1", "message": ""}]
        s.store.put("jobs", job)
        return job

    @staticmethod
    def amber(px):
        return (px[..., 0] > 240) & (px[..., 1] > 170) & (px[..., 1] < 210) & (px[..., 2] < 80)

    def test_a_plate_stands_on_its_layer_only_when_asked_and_is_approved_as_shown(self):
        s = self.s
        s.update_layer(self.shot["id"], self.bg(), {"blob": s.store.put_blob_image(Image.new("RGB", (1920, 1080), (30, 40, 200)))})
        job = self.plate(Image.new("RGB", (768, 432), (200, 40, 40)))
        plain, shown = self.frame_px(0), self.frame_px(0, candidates=True)
        self.assertGreater(plain[200, 100, 2], 150, "without the flag: the approved plate")
        self.assertGreater(shown[200, 100, 0], 150, "with it: the plate waiting for review, where approving it would put it")
        self.assertGreater(int(self.amber(shown).sum()), 200, "outlined")
        self.assertGreater(int(self.amber(shown[:30]).sum()), 60, "and marked, inside the frame (the plate reaches past its top)")
        self.assertEqual(int(self.amber(plain).sum()), 0)
        self.assertGreater(self.frame_px(30, candidates=True)[200, 100, 0], 150, "on every frame")
        cands = [c for c in s.candidates(self.shot["id"]) if c["type"] == "background"]
        self.assertEqual(len(cands), 1)
        c = cands[0]
        self.assertEqual((c["job_id"], c["layer_id"], c["drawing_id"], c["placement"], c["who"]), (job["id"], self.bg(), None, [-96, -54, 2112, 1188], "Background"))
        self.assertEqual((c["base"]["label"], c["base"]["blob"]), ("the current background", s.shot(self.shot["id"])["layers"][0]["blob"]))
        out = Path(self.tmp.name) / "plates.zip"   # exports never hold it
        compose.export(s.store, s.shot(self.shot["id"]), out, fmt="png", mode="final")
        import zipfile
        with zipfile.ZipFile(out) as z:
            first = np.asarray(Image.open(io.BytesIO(z.read("frame_0000.png"))).convert("RGB").resize((480, 270))).astype(int)
        self.assertLess(abs(first - plain).mean(), 3.0)
        s.approve(job["id"], "user")
        after = self.frame_px(0)
        self.assertLess(abs(after - shown).astype(float)[~self.amber(shown)].mean(), 1.5, "approved: what was shown, without the marks")
        self.assertEqual(int(self.amber(after).sum()), 0)
        self.assertEqual([c for c in s.candidates(self.shot["id"]) if c["type"] == "background"], [])

    def test_a_camera_mapped_plate_is_reprojected_and_a_holdout_of_it_shows_it(self):
        from animator import rig
        s = self.s
        shot = s.shot(self.shot["id"])
        cam = {**rig.camera_at(shot, 0), "roll": 0.0}
        img = Image.new("RGB", (768, 432), (200, 40, 40))
        img.paste(Image.new("RGB", (384, 432), (40, 200, 40)), (384, 0))   # left half red, right half green
        self.plate(img, [-480, -270, 2880, 1620], {"camera": cam, "depth": None, "feather": 0, "cover": [0, 47]})
        s.set_camera3d_key(self.shot["id"], 40, pos=[cam["pos"][0] + 0.0, cam["pos"][1], cam["pos"][2]],
                           target=[cam["target"][0] + 1.5, cam["target"][1], cam["target"][2]], ease="linear")   # it turns to the right
        at0, at40 = self.frame_px(0, candidates=True), self.frame_px(40, candidates=True)
        self.assertGreater(at0[150, 200, 0], 150)
        self.assertGreater(at0[150, 280, 1], 150, "the plate's middle at the frame's middle, as it was painted")
        self.assertGreater(at40[150, 200, 1], 150, "re-projected: the camera turned right, so the green half fills more of the frame")
        self.assertEqual(int(self.amber(self.frame_px(0)).sum()), 0)
        block = s.add_object(self.shot["id"], "Counter", "box", pos=[0.0, 0.0, 0.0], size=[1.2, 1.0, 0.6])
        hold = s.add_layer(self.shot["id"], "image", "Counter in front", matte={"layer_id": self.bg(), "objects": [block["id"]], "grow": 0})
        trace = []
        compose.render_frame(s.store, s.shot(self.shot["id"]), 0, "final", size=(480, 270), trace=trace, candidates=True)
        got = next(t for t in trace if t["layer"]["id"] == hold["id"])
        self.assertTrue(got["box"][2] > got["box"][0], "the holdout cut from that layer shows the plate waiting for review")
        plain = []
        compose.render_frame(s.store, s.shot(self.shot["id"]), 0, "final", size=(480, 270), trace=plain)
        self.assertNotIn(hold["id"], [t["layer"]["id"] for t in plain], "(without the flag the layer has no picture to cut from)")


class MaskCompositingTest(unittest.TestCase):
    def test_nothing_outside_the_feather_changes_by_a_single_byte(self):
        rng = np.random.default_rng(7)
        base = Image.fromarray(rng.integers(0, 256, (300, 400, 4), dtype=np.uint8), "RGBA")
        new = Image.fromarray(rng.integers(0, 256, (300, 400, 4), dtype=np.uint8), "RGBA")
        mask = Image.new("L", (400, 300), 0)
        ImageDraw.Draw(mask).ellipse((150, 100, 260, 200), fill=255)
        for sigma in (1.5, 3.0, 6.0):
            out, band = regions.composite(base, new, mask, sigma)
            B, N, O = (np.asarray(x) for x in (base, new, out))
            r = regions.radius(sigma)
            x0, y0, x1, y1 = regions.mask_box(mask)
            outside = np.ones((300, 400), bool)
            outside[max(0, y0 - r):y1 + r, max(0, x0 - r):x1 + r] = False   # the mark's box grown by what the feather reaches
            self.assertTrue((B[outside] == O[outside]).all(), f"sigma {sigma}: a pixel outside the feather changed")
            self.assertEqual(band, [max(0, x0 - r), max(0, y0 - r), min(400, x1 + r), min(300, y1 + r)])
            w, _ = regions.weights(mask, sigma)
            self.assertEqual(float(w[~outside].max() if (~outside).any() else 0) > 0, True)
            self.assertTrue((w[outside] == 0).all(), "no weight beyond the feather's reach")
            inner = np.asarray(mask.filter(ImageFilter.MinFilter(2 * r + 1))) > 127
            self.assertTrue(inner.any())
            self.assertTrue((N[inner][:, 3] == O[inner][:, 3]).all(), "deep inside the mark it is the model's picture, exactly")
            seen = N[inner][:, 3] > 0
            self.assertTrue((N[inner][seen] == O[inner][seen]).all())
            # a soft edge: between the two, a mix; nothing jumps by more than the two pictures differ
            ring = (w > 0) & (w < 1)
            self.assertGreater(int(ring.sum()), 50)

    def test_a_piece_with_less_alpha_blends_premultiplied_and_empty_stays_empty(self):
        base = Image.new("RGBA", (60, 60), (255, 0, 0, 255))
        new = Image.new("RGBA", (60, 60), (0, 0, 255, 0))   # the model took the part away: transparent
        mask = Image.new("L", (60, 60), 0)
        ImageDraw.Draw(mask).rectangle((20, 20, 40, 40), fill=255)
        out, _ = regions.composite(base, new, mask, 1.5)
        a = np.asarray(out)
        self.assertEqual(int(a[30, 30, 3]), 0, "the marked part is gone")
        self.assertEqual(tuple(a[5, 5]), (255, 0, 0, 255))
        self.assertTrue(0 < a[19, 30, 3] < 255, "and the edge is soft")
        self.assertEqual(int(a[19, 30, 2]), 0)
        self.assertEqual(int(a[19, 30, 0]), 255, "the colour of what is left is still the base's, not smeared with blue")

    def test_region_forms_and_crop_windows(self):
        placement = [100, 50, 200, 300]   # a 1000 x 1500 picture drawn into this window of the frame
        rect = regions.region_mask({"x": 150, "y": 100, "w": 50, "h": 60}, (1000, 1500), placement)
        self.assertEqual(regions.mask_box(rect), [250, 250, 500, 550])
        poly = regions.region_mask([[120, 70], [180, 70], [150, 140]], (1000, 1500), placement)
        self.assertEqual(regions.mask_box(poly)[:2], [100, 100])
        self.assertEqual(regions.region_mask({"points": [[120, 70], [180, 70], [150, 140]]}, (1000, 1500), placement).tobytes(), poly.tobytes())
        for bad in ({"x": 1}, [[1, 2], [3, 4]], "a hand", {"x": "a", "y": 1, "w": 2, "h": 3}, [[0, 0], [1, 1], ["x", 3]]):
            with self.assertRaises(StudioError):
                regions.region_mask(bad, (1000, 1500), placement)
        win, canvas = regions.crop_window(regions.mask_box(rect), (1000, 1500))
        self.assertIn(canvas, framing.CANVASES)
        self.assertAlmostEqual(win[2] / win[3], canvas[0] / canvas[1], delta=0.01)
        bx = regions.mask_box(rect)
        self.assertTrue(win[0] <= bx[0] and win[1] <= bx[1] and win[0] + win[2] >= bx[2] and win[1] + win[3] >= bx[3], "the mark is inside the crop")
        self.assertTrue(0 <= win[0] and 0 <= win[1] and win[0] + win[2] <= 1000 and win[1] + win[3] <= 1500, "slid inside the drawing where it fits")
        self.assertGreaterEqual(max(win[2], win[3]), 0.22 * 1500 - 1, "a hand alone says too little: some of what surrounds it")
        # a mark at the very corner still has its crop inside the picture
        corner = regions.mask_box(regions.region_mask({"x": 100, "y": 50, "w": 10, "h": 10}, (1000, 1500), placement))
        w2, _ = regions.crop_window(corner, (1000, 1500))
        self.assertEqual((w2[0], w2[1]), (0, 0))

    def test_alignment_finds_the_drift_of_a_model_answer(self):
        crop = figure().crop((700, 560, 860, 720))
        for dx, dy in ((3, -2), (-4, 5), (0, 0), (6, 6)):
            drifted, _ = regions.shifted(crop, dx, dy)
            gx, gy, info = regions.align(drifted, crop, self.small_mark(crop.size))
            self.assertEqual((gx, gy), (-dx, -dy), f"drift {(dx, dy)}: {info}")

    @staticmethod
    def small_mark(size):
        m = Image.new("L", size, 0)
        ImageDraw.Draw(m).ellipse((size[0] // 2 - 20, size[1] // 2 - 20, size[0] // 2 + 20, size[1] // 2 + 20), fill=255)
        return m


class EditTest(ReviewCase):
    def setUp(self):
        super().setUp()
        self.old, self.base_job = self.drawing(12)
        self.base_blob = self.old["blob"]

    def test_an_edit_job_freezes_the_exact_picture_a_mask_a_crop_and_the_references(self):
        s = self.s
        job = s.redraw(self.base_job["id"], "open the hand, palm toward us", "user", self.hand_region())
        self.assertEqual((job["type"], job["status"], job["review_class"]), ("edit", "waiting", "key"))
        self.assertEqual((job["drawing_id"], job["frame"], job["layer_id"]), (self.old["id"], 12, self.layer))
        self.assertEqual(job["request"]["base"]["blob"], self.base_blob, "the exact blob of the drawing, pinned when it was asked for")
        self.assertEqual(job["request"]["note"], "open the hand, palm toward us")
        self.assertEqual(s._get("drawings", self.old["id"])["job_id"], self.base_job["id"], "an edit leaves its drawing as it is")
        self.assertIn("open the hand", s._get("jobs", self.base_job["id"])["feedback"][0]["text"], "the words are kept on the job it was made from")
        s.update_settings({"queue_paused": True})   # (prepared, not started)
        s.engine._tick()
        job = s._get("jobs", job["id"])
        self.assertEqual(job["status"], "queued")
        fz = job["frozen"]
        labels = [i["label"] for i in fz["images"]]
        self.assertTrue(labels[0].startswith("EDIT CROP of Mara, frame 12"), labels)
        self.assertTrue(labels[1].startswith("MASK of the edit"))
        self.assertTrue(labels[2].startswith("WHOLE DRAWING with the area to change outlined"))
        self.assertTrue(all(l.startswith("Model sheet of Mara") for l in labels[3:6]), "then the character references")
        e = fz["edit"]
        self.assertEqual((e["base"], e["placement"]), (self.base_blob, self.win))
        self.assertIn(tuple(fz["size"]), framing.CANVASES, "a canvas the model draws well")
        crop = Image.open(s.store.blob_path(fz["images"][0]["blob"]))
        self.assertEqual(crop.size, tuple(fz["size"]))
        self.assertAlmostEqual(e["window"][2] / e["window"][3], fz["size"][0] / fz["size"][1], delta=0.01)
        mask = Image.open(s.store.blob_path(e["mask"]))
        self.assertEqual(mask.size, (1024, 1536))
        hand = regions.mask_box(mask)
        self.assertTrue(all(abs(a - b) <= 2 for a, b in zip(hand, [780, 576, 904, 700])), hand)   # the hand's box in the drawing's own pixels
        # the mask the model is shown is the mark cut out at the crop's scale: white inside, black round it
        shown = np.asarray(Image.open(s.store.blob_path(fz["images"][1]["blob"])).convert("L"))
        self.assertEqual((int(shown.max()), int(shown.min())), (255, 0))
        self.assertAlmostEqual((shown > 127).mean(), (mask.getbbox() and (np.asarray(mask) > 127).sum()) / (e["window"][2] * e["window"][3]), delta=0.02)
        # the words: what to change, what to leave alone, and the instruction itself
        p = fz["prompt"]
        self.assertTrue(p.startswith("Edit one part of an existing animation drawing of Mara (frame 12"))
        self.assertIn("open the hand, palm toward us", p)
        self.assertIn("Change ONLY what the white area of the mask covers", p)
        self.assertIn("must stay exactly as it is in Image 1", p)
        for i, label in enumerate(labels, 1):
            self.assertIn(f"Image {i}: {label}", p)
        # "What the model sees" knows every picture and paragraph of it (the tables of sees.py)
        got = s.job_inputs(job["id"])
        self.assertEqual([i["kind"] for i in got["images"][:3]], ["edit_crop", "edit_mask", "edit_whole"])
        self.assertTrue(got["images"][1]["reading_only"] and not got["images"][0]["reading_only"])
        self.assertTrue(all(i["kind"] != "other" for i in got["images"]), [i["name"] for i in got["images"]])
        titles = [part["title"] for part in got["parts"]]
        self.assertIn("What to change, and what to leave alone", titles)
        self.assertIn("Matching the drawing", titles)
        self.assertEqual(got["about"]["verb"], "edit")
        self.assertNotIn(None, titles, "every paragraph is recognised")
        self.assertTrue(set(i["kind"] for i in got["images"]) <= set(sees.kind_names()))

    def test_the_region_may_be_a_rectangle_a_polygon_or_a_painted_picture(self):
        s = self.s
        r = self.hand_region()
        poly = [[r["x"], r["y"]], [r["x"] + r["w"], r["y"]], [r["x"] + r["w"] / 2, r["y"] + r["h"]]]
        for region in (r, poly, {"points": poly}):
            job = s.redraw(self.base_job["id"], "a glove", "claude", region)
            self.assertEqual(job["type"], "edit")
        painted = Image.new("RGBA", (1024, 1536), (0, 0, 0, 0))
        ImageDraw.Draw(painted).ellipse((780, 576, 904, 700), fill=(255, 255, 255, 255))
        blob = s.store.put_blob_image(painted)
        job = s.redraw(self.base_job["id"], "a glove", "user", {"mask": blob})
        self.assertEqual(job["request"]["region"], {"mask": blob})
        self.assertTrue(all(abs(a - b) <= 1 for a, b in zip(regions.mask_box(Image.open(s.store.blob_path(job["request"]["mask"]))), [780, 576, 905, 701])))
        for bad, why in ((None, "region"), ({"x": 5000, "y": 5000, "w": 10, "h": 10}, "empty or outside"), ({"mask": "0" * 64}, "not stored")):
            if bad is None:
                continue
            with self.assertRaisesRegex(StudioError, why):
                s.redraw(self.base_job["id"], "a glove", "user", bad)
        with self.assertRaisesRegex(StudioError, "say what should change"):
            s.redraw(self.base_job["id"], "  ", "user", r)
        ref = s.request_sheet(self.mara["id"], ["front"])[0]
        with self.assertRaisesRegex(StudioError, "only a drawing"):
            s.redraw(ref["id"], "x", "user", r)
        waiting = s.request_key(self.shot["id"], self.layer, 30)
        with self.assertRaisesRegex(StudioError, "waiting for review or an approved"):
            s.redraw(waiting["id"], "x", "user", r)

    def edit_to_review(self, note="make the hand a red glove", region=None, by="user"):
        s = self.s
        job = s.redraw(self.base_job["id"], note, by, region or self.hand_region())
        drain(s.engine)
        return s._get("jobs", job["id"])

    def test_the_model_answer_is_aligned_and_pasted_in_and_nothing_else_changes(self):
        s = self.s
        job = self.edit_to_review()
        self.assertEqual(job["status"], "review", job.get("error"))
        res = job["result"]
        self.assertNotIn("raw_blob", res, "re-registration must not take the crop for the whole drawing")
        self.assertEqual(res["placement"], self.win)
        base = np.asarray(Image.open(s.store.blob_path(self.base_blob)).convert("RGBA"))
        out = np.asarray(Image.open(s.store.blob_path(res["blob"])).convert("RGBA"))
        self.assertEqual(base.shape, out.shape)
        x0, y0, x1, y1 = res["edit"]["band"]
        outside = np.ones(base.shape[:2], bool)
        outside[y0:y1, x0:x1] = False
        self.assertTrue((base[outside] == out[outside]).all(), "every pixel outside the feather is the drawing's own")
        changed = (base != out).any(axis=2)
        self.assertGreater(int(changed.sum()), 8000)
        mask = np.asarray(Image.open(s.store.blob_path(job["request"]["mask"]))) > 127
        self.assertEqual(int((out[mask][:, 0] > 190).mean() * 100) >= 85, True, "inside the mark: the model's red")
        self.assertTrue(((out[620:650, 840:860, 0] > 190) & (out[620:650, 840:860, 1] < 90)).mean() > 0.9)
        # the model drifted its answer by (3, 2) pixels at the canvas' scale: the studio found it and put it back
        a = res["edit"]["align"]
        self.assertNotEqual((a["dx"], a["dy"]), (0, 0), a)
        self.assertLess(a["error_after"], a["error_before"])
        self.assertTrue(s.store.has_blob(res["edit"]["raw_blob"]))
        # the drawing is untouched until someone approves; the edit waits in review, in place of nothing
        self.assertEqual(s._get("drawings", self.old["id"])["blob"], self.base_blob)
        got = s.candidates(self.shot["id"])
        self.assertEqual([(c["type"], c["mode"], c["base"]["blob"], c["base"]["label"]) for c in got], [("edit", "model", self.base_blob, "before the edit")])
        self.assertEqual(got[0]["note"], "make the hand a red glove")
        self.assertEqual(s.frame_states(self.shot["id"])[self.layer]["states"][12], "review")

    def test_approving_an_edit_makes_a_new_version_and_rejecting_leaves_the_drawing_alone(self):
        s = self.s
        job = self.edit_to_review()
        again = self.edit_to_review("a blue glove instead")
        s.reject(again["id"], "no", "user")
        d = s._get("drawings", self.old["id"])
        self.assertEqual((d["blob"], d["status"], len(d["history"])), (self.base_blob, "approved", 0), "rejected: the base is untouched")
        self.assertEqual(s._get("jobs", again["id"])["status"], "rejected")
        s.approve(job["id"], "user")
        d = s._get("drawings", self.old["id"])
        self.assertEqual(d["blob"], job["result"]["blob"])
        self.assertEqual(d["history"], [{"blob": self.base_blob, "job": self.base_job["id"], "placement": self.win}], "the version before it is kept")
        self.assertEqual((d["approved_job"], d["job_id"], d["placement"], d["status"]), (job["id"], job["id"], self.win, "approved"))
        self.assertEqual(s._get("jobs", job["id"])["status"], "approved")
        # and the edit of the new version starts from the new version
        edit2 = s.redraw(job["id"], "and a ring", "user", self.hand_region())
        self.assertEqual(edit2["request"]["base"]["blob"], job["result"]["blob"])

    def test_an_edit_of_a_drawing_that_changed_since_is_refused_not_applied(self):
        s = self.s
        job = self.edit_to_review()
        other = s.store.put_blob_image(figure(shirt=(10, 10, 10)))
        d = s._get("drawings", self.old["id"])
        d["blob"] = other   # something else was approved for this frame meanwhile
        s.store.put("drawings", d)
        with self.assertRaisesRegex(StudioError, "changed after this edit was asked for"):
            s.approve(job["id"], "user")
        self.assertEqual(s._get("jobs", job["id"])["status"], "review")
        self.assertEqual(s._get("drawings", self.old["id"])["blob"], other)

    def test_an_edit_of_a_waiting_candidate_replaces_it_when_approved(self):
        s = self.s
        d, cand = self.drawing(30, figure(shirt=(30, 200, 30)), status="review")
        job = s.redraw(cand["id"], "a red glove", "user", self.hand_region())
        self.assertEqual(job["request"]["base"]["blob"], cand["result"]["blob"], "made from the candidate's own result")
        self.assertEqual(job["request"]["base"]["job_id"], cand["id"])
        drain(s.engine)
        job = s._get("jobs", job["id"])
        self.assertEqual(job["status"], "review")
        self.assertEqual([c["frame"] for c in s.candidates(self.shot["id"])], [30, 30], "both wait; the newest is the one shown")
        s.approve(job["id"], "user")
        self.assertEqual(s._get("jobs", cand["id"])["status"], "rejected", "the candidate it was made from is replaced")
        self.assertEqual(s._get("jobs", cand["id"])["review"]["note"], "Replaced by its edited version")
        self.assertEqual(s._get("drawings", d["id"])["blob"], job["result"]["blob"])
        self.assertEqual(s.candidates(self.shot["id"]), [])

    def test_an_edited_drawing_is_still_made_from_what_it_was_drawn_for_and_is_drawn_again_by_the_job_that_drew_it(self):
        """Outdated drawings (studio_outdated.py): an edit of a part does not change what the drawing was drawn for, and when that changes
        drawing it again is the job that drew it, not the edit repeated."""
        s = self.s
        made = {"v": 1, "frame": 12, "asset": self.mara["id"], "pose": "0123456789abcdef"}   # a pose that is not the one at frame 12 now
        d = s._get("drawings", self.old["id"])
        d["made_from"] = made
        s.store.put("drawings", d)
        job = self.edit_to_review()
        s.approve(job["id"], "user")
        d = s._get("drawings", self.old["id"])
        self.assertEqual((d["approved_job"], d["made_from"]), (job["id"], made))
        self.assertEqual(s.drawn_by(job["id"]), self.base_job["id"])
        self.assertEqual(s.drawn_by(self.base_job["id"]), self.base_job["id"])
        self.assertIsNone(s.drawn_by(None))
        self.assertEqual(s.outdated(self.shot["id"])[self.layer][12]["job"], self.base_job["id"], "asked for again through the job that drew it")
        out = s.redraw_outdated(self.shot["id"], by="user")
        self.assertEqual([(q["frame"], q["layer_id"]) for q in out["queued"]], [(12, self.layer)], out)
        again = s._get("jobs", out["queued"][0]["job_id"])
        self.assertEqual((again["type"], again["previous"]), ("key", self.base_job["id"]))

    def test_an_edit_that_replaces_a_waiting_candidate_takes_what_the_candidate_was_drawn_for(self):
        s = self.s
        d, cand = self.drawing(30, figure(shirt=(30, 200, 30)), status="review")
        made = {"v": 1, "frame": 30, "asset": self.mara["id"], "pose": "fedcba9876543210"}
        cand["frozen"]["made_from"] = made
        s.store.put("jobs", cand)
        job = s.redraw(cand["id"], "a red glove", "user", self.hand_region())
        drain(s.engine)
        s.approve(s._get("jobs", job["id"])["id"], "user")
        self.assertEqual(s._get("drawings", d["id"])["made_from"], made)

    def test_the_review_policy_and_the_persons_role_decide_who_approves_an_edit(self):
        s = self.s
        job = self.edit_to_review(by="claude")
        self.assertEqual(job["requested_by"], "claude")
        with self.assertRaises(Forbidden):
            s.approve(job["id"], "claude")                         # key drawings are the person's: the edit has its drawing's class
        with self.assertRaises(Forbidden):
            s.reject(job["id"], "no", "claude")
        s.update_settings({"review_policy": {**s.settings()["review_policy"], "key": "agent"}})
        self.assertEqual(s.approve(job["id"], "claude")["status"], "approved")
        # automatic: an edit is approved the moment it arrives, like the drawing it edits
        s.update_settings({"review_policy": {**s.settings()["review_policy"], "key": "auto"}})
        auto = self.edit_to_review("a ring")
        self.assertEqual((auto["status"], auto["review"]["by"]), ("approved", "auto"))
        self.assertEqual(s._get("drawings", self.old["id"])["blob"], auto["result"]["blob"])

    def test_the_words_the_person_said_stay_on_the_job(self):
        s = self.s
        with self.assertRaisesRegex(StudioError, "say what is wrong"):
            s.note_job(self.base_job["id"], "  ", "edit")
        job = s.note_job(self.base_job["id"], "the sleeve lost its cuff", "director", "user")
        self.assertEqual([(f["text"], f["action"], f["by"]) for f in job["feedback"]], [("the sleeve lost its cuff", "director", "user")])
        _d, cand = self.drawing(30, status="review")
        s.note_job(cand["id"], "too small", "placement")
        self.assertEqual(s.candidates(self.shot["id"])[0]["feedback"][0]["text"], "too small")


class PlacementTest(ReviewCase):
    def test_a_waiting_drawing_is_moved_and_the_place_is_used_when_it_is_approved(self):
        s = self.s
        d, job = self.drawing(12, status="review")
        new = [self.win[0] + 33.3, self.win[1] - 12.5, self.win[2] * 1.2, self.win[3] * 1.2]
        out = s.set_placement(new, job_id=job["id"], by="user")
        self.assertEqual(out["result"]["placement"], [round(v, 2) for v in new])
        self.assertEqual(s.candidates(self.shot["id"])[0]["placement"], [round(v, 2) for v in new])
        self.assertEqual(s.job_placement(s._get("jobs", job["id"])), [round(v, 2) for v in new])
        s.approve(job["id"], "user")
        self.assertEqual(s._get("drawings", d["id"])["placement"], [round(v, 2) for v in new])
        for bad in ([1, 2, 3], [0, 0, 0, 5], ["a", 1, 2, 3], [0, 0, self.win[2] * 40, self.win[3] * 40]):
            _d2, j2 = self.drawing(20, status="review")
            with self.assertRaises(StudioError):
                s.set_placement(bad, job_id=j2["id"])
        with self.assertRaisesRegex(StudioError, "only a drawing waiting for review"):
            s.set_placement(new, job_id=job["id"])
        # the candidate is shown there in a render
        _d3, j3 = self.drawing(40, figure(shirt=(30, 200, 30)), status="review")
        self.assertGreater(self.frame_px(40, candidates=True)[150, 225, 1], 150)
        s.set_placement([self.win[0] + 200, self.win[1], self.win[2], self.win[3]], job_id=j3["id"])
        px = self.frame_px(40, candidates=True)
        self.assertLess(px[150, 225, 1], 100, "no longer where it was")
        self.assertGreater(px[150, 225 + 50, 1], 150, "the shirt moved right with its window (200 frame pixels, 50 in this picture)")

    def test_an_approved_drawing_is_moved_with_the_old_place_kept_and_the_reason_asked_for(self):
        s = self.s
        d, job = self.drawing(12)
        new = [self.win[0] - 50, self.win[1] + 20, self.win[2], self.win[3]]
        out = s.set_placement(new, drawing_id=d["id"], by="user")
        self.assertEqual(out["placement"], [round(v, 2) for v in new])
        self.assertEqual(out["history"], [{"blob": d["blob"], "job": job["id"], "placement": self.win}])
        self.assertEqual(out["blob"], d["blob"], "only where it sits changed")
        acts = s.recent_actions(0)
        self.assertTrue(any("Moved or resized the drawing of Mara at frame 12" in a["message"] for a in acts), "the director reads it")
        with self.assertRaises(Forbidden):
            s.set_placement(self.win, drawing_id=d["id"], by="claude")      # key drawings are the person's
        s.update_settings({"review_policy": {**s.settings()["review_policy"], "key": "agent"}})
        self.assertEqual(s.set_placement(self.win, drawing_id=d["id"], by="claude")["placement"], [round(v, 2) for v in self.win])
        # the person's change needs their reason, like every other edit of a shot's content
        self.assertTrue(server.is_edit("POST", f"/api/shots/{self.shot['id']}/drawings/{d['id']}/placement"))
        self.assertFalse(server.is_edit("POST", f"/api/jobs/{job['id']}/placement"), "a drawing still waiting is not an approved one")


class FixesWithoutTheModelTest(ReviewCase):
    def figure_with(self, hand):
        return figure(hand=hand)

    def test_match_the_colours_of_the_part_to_the_character_sheet(self):
        s = self.s
        old, job = self.drawing(12, self.figure_with(GLOVE))
        fix = s.fix_region(job["id"], "colors", self.hand_region(pad=12), "user")
        self.assertEqual((fix["type"], fix["status"], fix["worker"], fix["review_class"]), ("edit", "review", "studio", "key"))
        self.assertEqual(fix["request"]["mode"], "colors")
        self.assertIn("no image model", fix["frozen"]["note"])
        self.assertIn("no image model", s.job_inputs(fix["id"])["note"])
        base = np.asarray(Image.open(s.store.blob_path(old["blob"])).convert("RGBA")).astype(int)
        out = np.asarray(Image.open(s.store.blob_path(fix["result"]["blob"])).convert("RGBA")).astype(int)
        hand = out[700, 842, :3]
        self.assertLess(np.abs(hand - np.array(SKIN)).max(), 12, f"the hand is skin again: {hand}")
        self.assertEqual(tuple(out[700, 842 - 62 + 3, :3]), tuple(base[700, 842 - 62 + 3, :3]), "the dark line round it is left alone")
        x0, y0, x1, y1 = fix["result"]["edit"]["band"]
        outside = np.ones(base.shape[:2], bool)
        outside[y0:y1, x0:x1] = False
        self.assertTrue((base[outside] == out[outside]).all())
        self.assertEqual(s._get("drawings", old["id"])["blob"], old["blob"], "waits in review like any drawing")
        self.assertEqual(s.candidates(self.shot["id"])[0]["mode"], "colors")
        with self.assertRaisesRegex(StudioError, "already match"):
            clean, cj = self.drawing(30)
            s.fix_region(cj["id"], "colors", self.hand_region(pad=12), "user")
        with self.assertRaisesRegex(StudioError, "colors.*take"):
            s.fix_region(job["id"], "polish", self.hand_region(), "user")

    def test_take_the_part_from_another_frame_lined_up_by_where_both_sit(self):
        s = self.s
        good, _ = self.drawing(0, figure(hand=(200, 40, 40)))                      # the hand as it should be: red
        old, job = self.drawing(12, figure(hand=(40, 200, 40)))                    # frame 12 has it wrong: green
        fix = s.fix_region(job["id"], "take", self.hand_region(pad=12), "user", from_frame=0)
        self.assertEqual((fix["request"]["mode"], fix["request"]["from_frame"], fix["status"]), ("take", 0, "review"))
        out = np.asarray(Image.open(s.store.blob_path(fix["result"]["blob"])).convert("RGBA")).astype(int)
        self.assertLess(np.abs(out[700, 842, :3] - np.array((200, 40, 40))).max(), 6, "the part is the other drawing's")
        self.assertEqual(tuple(out[300, 500, :3]), tuple(np.asarray(Image.open(s.store.blob_path(old["blob"])).convert("RGBA"))[300, 500, :3]), "the rest is not")
        # lined up by placement: a source drawn into another window still lands on the same part
        # (another window of the frame, with the figure drawn 150 pixels further left in it: the hand stands where it stood in the shot)
        far, _ = self.drawing(24, figure(hand=(200, 40, 40), hand_x=842 - 150), [self.win[0] + 100, self.win[1], self.win[2], self.win[3]])
        moved = s.fix_region(job["id"], "take", self.hand_region(pad=12), "user", from_frame=24)
        self.assertTrue(moved["result"]["edit"]["align"], moved["result"]["edit"])
        out2 = np.asarray(Image.open(s.store.blob_path(moved["result"]["blob"])).convert("RGBA")).astype(int)
        self.assertGreater(int((out2[690:710, 830:850, 0] > 150).mean() * 100), 80, "the red hand is where the green one was")
        with self.assertRaisesRegex(StudioError, "which frame"):
            s.fix_region(job["id"], "take", self.hand_region(), "user")
        with self.assertRaisesRegex(StudioError, "no approved drawing of this layer at frame 7"):
            s.fix_region(job["id"], "take", self.hand_region(), "user", from_frame=7)
        with self.assertRaisesRegex(StudioError, "different frame"):
            s.fix_region(job["id"], "take", self.hand_region(), "user", from_frame=12)

    def test_the_fixes_follow_the_review_policy_like_any_drawing(self):
        s = self.s
        old, job = self.drawing(12, self.figure_with(GLOVE))
        s.update_settings({"review_policy": {**s.settings()["review_policy"], "key": "auto"}})
        fix = s.fix_region(job["id"], "colors", self.hand_region(pad=12), "claude")
        self.assertEqual((fix["status"], fix["review"]["by"]), ("approved", "auto"))
        self.assertEqual(s._get("drawings", old["id"])["blob"], fix["result"]["blob"])


class FaceCandidatesTest(FaceCase):
    """Face layers (docs/design.md "Face layers"): a mouth or eyes drawing waiting for review is shown on the head drawing it is cut from, as
    it will be once approved, and an approved edit of one reaches the frames that show the same picture."""

    YELLOW = (230, 230, 30)

    def mouth_job(self, frame=0, on=0, status="review"):
        """A mouth waiting for review: a picture as large as the head drawing's, in its pixels, with a 40 x 30 yellow patch (at (940, 430) of the frame)."""
        s = self.s
        shot = s.shot(self.sid)
        d = s._new_drawing(shot, s._layer(shot, self.mouth), frame, "key")
        img = Image.new("RGBA", (300, 300), (0, 0, 0, 0))
        img.paste(Image.new("RGBA", (40, 30), self.YELLOW + (255,)), (140, 180))
        blob = s.store.put_blob_image(img)
        window = list(self.HEAD)
        job = s._new_job("key", "claude", shot_id=self.sid, layer_id=self.mouth, drawing_id=d["id"], frame=frame, review_class="key", status=status,
                         title=f"Mara · mouth f{frame}", result={"blob": blob, "placement": window},
                         frozen={"placement": window, "images": [], "prompt": "", "size": [256, 192], "face": self.face("mouth", frame, on=on)})
        return d, job

    def render(self, f=0, **kw):
        return compose.render_frame(self.s.store, self.s.shot(self.sid), f, "final", **kw)

    def test_a_mouth_waiting_for_review_is_glued_to_its_head_drawing_where_it_will_be_once_approved(self):
        s = self.s
        d, job = self.mouth_job()
        plain, shown = self.render(), self.render(candidates=True)
        self.assertEqual(int(color_mask(plain, self.YELLOW).sum()), 0, "nothing of it without the flag")
        self.assertGreater(int(color_mask(shown, self.YELLOW).sum()), 900, "40 x 30 pixels, cut to the outline of the head it is cut from")
        amber = (abs(np.asarray(shown).astype(int) - (255, 190, 40)).sum(axis=2) < 12)
        self.assertGreater(int(amber.sum()), 50, "outlined and marked like any candidate")
        s.approve(job["id"], "user")
        after = self.render()
        (ya, xa), (yb, xb) = np.nonzero(color_mask(after, self.YELLOW)), np.nonzero(color_mask(shown, self.YELLOW))
        self.assertAlmostEqual(float(xa.mean()), float(xb.mean()), delta=1.0)
        self.assertAlmostEqual(float(ya.mean()), float(yb.mean()), delta=1.0)
        self.assertLess(int(color_mask(shown, self.YELLOW).sum()), int(color_mask(after, self.YELLOW).sum()), "(the outline and the label cover some of it)")
        self.assertGreater(int(color_mask(shown, self.YELLOW).sum()), 0.6 * int(color_mask(after, self.YELLOW).sum()))

    def test_the_candidates_say_what_a_face_drawing_was_made_for_and_what_it_is_drawn_on(self):
        s = self.s
        d, job = self.mouth_job(frame=0, on=0)
        got = s.candidates(self.sid)
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0]["face"]["part"], got[0]["face"]["on"], got[0]["made_for"]), ("mouth", 0, 0))
        head = [c for c in got if c["layer_id"] == self.head]
        self.assertEqual(head, [])

    def test_an_approved_edit_of_a_mouth_reaches_the_frames_that_show_the_same_picture(self):
        s = self.s
        s.update_settings({"codex_command": FAKE, "queue_paused": False})
        d, job = self.mouth_job()
        s.approve(job["id"], "user")
        shot = s.shot(self.sid)
        root = s._get("drawings", d["id"])
        s._reuse_drawing(shot, next(l for l in shot["layers"] if l["id"] == self.mouth), shot["cast"][0], 6, root)
        again = next(x for x in s.drawings(self.sid, self.mouth) if x["frame"] == 6)
        self.assertEqual((again["reuse_of"], again["blob"]), (root["id"], root["blob"]), "frame 6 shows the picture drawn for frame 0")
        edit = s.redraw(job["id"], "a wider smile", "user", {"x": 944, "y": 434, "w": 30, "h": 20})
        drain(s.engine)
        edit = s._get("jobs", edit["id"])
        self.assertEqual(edit["status"], "review", edit.get("error"))
        self.assertEqual(s.candidates(self.sid)[0]["face"]["part"], "mouth", "an edit is what its drawing was made for")
        s.approve(edit["id"], "user")
        root, again = s._get("drawings", root["id"]), s._get("drawings", again["id"])
        self.assertEqual(root["blob"], edit["result"]["blob"])
        self.assertEqual(again["blob"], root["blob"], "the frame that shows it again follows")
        self.assertEqual(again["history"][-1]["blob"], job["result"]["blob"])


class OverTheWireTest(StudioCase):
    """The same through HTTP and the MCP tools: job_redraw with a region, the routes' answers, who is asked for a reason."""

    def setUp(self):
        s = self.studio
        s.update_settings({"require_previs": False})
        self.mara = s.create_asset("character", "Mara", "courier")
        for v in VIEWS:
            s.import_view(self.mara["id"], v, png(figure()))
        project = s.create_project("Pilot")
        self.shot = s.create_shot(project["id"], "Leap", "x", seconds=1)
        self.cast = s.add_cast(self.shot["id"], self.mara["id"])
        self.win = [560.0, 90.0, 683.33, 1025.0]
        shot = s.shot(self.shot["id"])
        self.d = s._new_drawing(shot, s._layer(shot, self.cast["layer_id"]), 12, "key")
        blob = s.store.put_blob_image(figure())
        self.job = s._new_job("key", "claude", status="review", shot_id=self.shot["id"], layer_id=self.cast["layer_id"], drawing_id=self.d["id"], frame=12,
                              review_class="key", title="Mara · key f12", result={"blob": blob, "placement": self.win},
                              frozen={"placement": self.win, "images": [], "prompt": "", "size": [1024, 1536]})

    def http(self, method, path, body=None, why=None, agent="user"):
        headers = {"X-Animator-Agent": agent, "Content-Type": "application/json"}
        if why:
            headers["X-Animator-Why"] = why
        req = urllib.request.Request(self.url + path, json.dumps(body).encode() if body is not None else None, headers, method=method)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_job_redraw_with_a_region_queues_an_edit(self):
        r = {"x": 580 + 560 * 0, "y": 400, "w": 100, "h": 100}
        got = self.mcp.data("job_redraw", job_id=self.job["id"], note="open the hand", region=r)
        self.assertEqual((got["type"], got["status"], got["review_class"]), ("edit", "waiting", "key"))
        stored = self.studio._get("jobs", got["id"])
        self.assertEqual(stored["request"]["region"], r)
        self.assertEqual(stored["requested_by"], "claude-test")
        bad = self.mcp.call("job_redraw", job_id=self.job["id"], note="x", region={"x": 1})
        self.assertTrue(bad["isError"])
        self.assertIn("region is {x, y, w, h}", bad["content"][0]["text"])
        plain = self.mcp.data("job_redraw", job_id=self.job["id"], note="the whole thing again")
        self.assertEqual(plain["type"], "key", "without a region it is the redraw it always was")
        self.studio.cancel(got["id"])
        self.studio.cancel(plain["id"])

    def test_the_render_tool_shows_candidates_in_place(self):
        out = self.mcp.call("render_frame", shot_id=self.shot["id"], frame=12, mode="final", candidates=True, width=256)
        self.assertFalse(out.get("isError"), out)
        self.assertTrue(any(c.get("type") == "image" for c in out["content"]))

    def test_the_routes(self):
        code, cands = self.http("GET", f"/api/shots/{self.shot['id']}/candidates")
        self.assertEqual((code, [c["job_id"] for c in cands]), (200, [self.job["id"]]))
        # words kept on the job
        code, job = self.http("POST", f"/api/jobs/{self.job['id']}/feedback", {"text": "too far right", "action": "placement"})
        self.assertEqual((code, job["feedback"][0]["action"]), (200, "placement"))
        self.assertEqual(self.http("POST", f"/api/jobs/{self.job['id']}/feedback", {"text": " "})[0], 400)
        # moving a drawing that waits needs no reason; the same move of an approved drawing does (the person's edit of the shot)
        code, job = self.http("POST", f"/api/jobs/{self.job['id']}/placement", {"placement": [600, 100, 683.33, 1025]})
        self.assertEqual((code, job["result"]["placement"]), (200, [600, 100, 683.33, 1025]))
        self.studio.approve(self.job["id"], "user")
        path = f"/api/shots/{self.shot['id']}/drawings/{self.d['id']}/placement"
        code, err = self.http("POST", path, {"placement": [640, 100, 683.33, 1025]})
        self.assertEqual(code, 428, "no reason, no change")
        self.assertEqual(self.studio._get("drawings", self.d["id"])["placement"], [600, 100, 683.33, 1025])
        code, d = self.http("POST", path, {"placement": [640, 100, 683.33, 1025]}, why="she should stand nearer the door")
        self.assertEqual((code, d["placement"]), (200, [640, 100, 683.33, 1025]))
        code, err = self.http("POST", path, {"placement": [640, 100, 683.33, 1025]}, agent="claude-test")
        self.assertEqual(code, 403, "key drawings are the person's by the review policy")
        self.assertEqual(self.http("POST", f"/api/shots/{self.shot['id']}/drawings/{self.d['id']}/placement", {"placement": "left"}, why="x")[0], 400)

    def test_fixes_over_http(self):
        r = {"x": 580, "y": 400, "w": 100, "h": 100}
        code, err = self.http("POST", f"/api/jobs/{self.job['id']}/fix", {"kind": "take", "region": r})
        self.assertEqual((code, "which frame" in err["error"]), (400, True))
        code, err = self.http("POST", f"/api/jobs/{self.job['id']}/fix", {"kind": "dance", "region": r})
        self.assertEqual(code, 400)
        code, job = self.http("POST", f"/api/jobs/{self.job['id']}/redraw", {"note": "open the hand", "region": r})
        self.assertEqual((code, job["type"]), (200, "edit"))
        self.studio.cancel(job["id"])


if __name__ == "__main__":
    unittest.main()
