"""Rendering: pose guide, layout guide, mannequins, vector shapes, compositor and export (no model quota)."""

import json
import math
import os
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from animator import framing, compose, guide, rig, server, vector
from animator.store import new_id

BG = (242, 241, 238)
RED, GREEN, BLUE = (220, 40, 40), (40, 200, 60), (40, 80, 230)
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def arr(img):
    return np.asarray(img.convert("RGBA"), dtype=int)


def px(img, x, y):
    return tuple(int(v) for v in np.asarray(img)[int(round(y)), int(round(x))])


def solid(size, color):
    return Image.new("RGB", size, color)


def box(size, x0, y0, x1, y1, color):
    """Transparent RGBA picture with an opaque rectangle covering [x0, x1) x [y0, y1)."""
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(img).rectangle([x0, y0, x1 - 1, y1 - 1], fill=color + (255,))
    return img


def centroid(img, color, tol=30):
    """Mean (x, y) of the pixels within tol of `color`, or None."""
    ys, xs = np.nonzero(np.abs(arr(img)[..., :3] - np.array(color)).max(axis=2) <= tol)
    return (xs.mean(), ys.mean()) if len(xs) else None


def near(test, got, want, delta=1.0):
    for g, w in zip(got, want):
        test.assertAlmostEqual(g, w, delta=delta)


class StudioCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.studio = server.build(cls.tmp.name, start_engine=False)
        cls.studio.update_settings({"gen_size": [768, 512]})  # smaller stand-ins keep the tests quick

    @classmethod
    def tearDownClass(cls):
        for handle in (getattr(cls.studio.store, "_db", None), getattr(cls.studio.bus, "_log", None)):
            if handle:
                handle.close()  # so the temporary directory can go without ResourceWarnings
        cls.tmp.cleanup()

    def scene(self, **kw):
        return Scene(self.studio, **kw)


class Scene:
    """A project with one shot (a background layer, optionally one cast member) and helpers to dress it."""

    def __init__(self, studio, w=320, h=180, duration=24, cast=True):
        self.studio = studio
        self.shot_id = studio.create_shot(studio.create_project("Test", width=w, height=h, fps=24)["id"], "Shot",
                                          duration=duration)["id"]
        self.cast = studio.add_cast(self.shot_id, studio.create_asset("character", "Bob")["id"]) if cast else None

    shot = property(lambda self: self.studio.shot(self.shot_id))
    bg_id = property(lambda self: next(l["id"] for l in self.shot["layers"] if l["kind"] == "background"))
    cel_id = property(lambda self: self.cast["layer_id"])

    def blob(self, image):
        return self.studio.store.put_blob_image(image)

    def set_bg(self, image):
        self.studio.update_layer(self.shot_id, self.bg_id, {"blob": self.blob(image)})

    def draw(self, frame, image, status="approved"):
        """Put an approved drawing on the cast member's cel layer, the way an approved job would."""
        self.studio.store.put("drawings", {
            "id": new_id("drw"), "shot_id": self.shot_id, "layer_id": self.cel_id, "frame": frame, "status": status,
            "origin": "key", "level": 0, "blob": self.blob(image) if image else None, "job_id": None, "history": []})

    def add_image(self, image, **props):
        return self.studio.add_layer(self.shot_id, "image", "Image", blob=self.blob(image), **props)["id"]

    def render(self, f, mode="final", **kw):
        return compose.render_frame(self.studio.store, self.shot, f, mode=mode, **kw)


# Guides -------------------------------------------------------------------------------------------
class GuideTest(StudioCase):
    SIZE = (768, 512)

    def screen(self, sc, name, f=0, cid=None):
        """Canvas position of a joint: pose_at gives shot-frame coordinates; the guide canvas shows the frame plus
        overscan (framing.frame_window)."""
        x, y = self.studio.pose_at(sc.shot_id, cid or sc.cast["id"], f)["screen"][name]
        shot = sc.shot
        W, H = shot["width"], shot["height"]
        win = framing.frame_window(W, H, self.SIZE)
        k = self.SIZE[0] / win[2]
        return (x * W - win[0]) * k, (y * H - win[1]) * k

    def canvas(self, shot, p, f=0):
        """Canvas position and depth of a world point on a default guide of SIZE."""
        return guide._camera(shot, f, self.SIZE).project(p)

    def test_joint_colors_follow_pose_at(self):
        sc = self.scene()
        img = guide.render_pose_guide(sc.shot, 0, size=self.SIZE)
        self.assertEqual((img.size, img.mode), (self.SIZE, "RGB"))
        a = arr(img)
        self.assertGreater((np.abs(a[..., :3] - BG).max(axis=2) > 12).mean(), 0.05)  # not blank: floor, grid, figure
        self.assertEqual(px(img, 5, 5), BG)  # sky is the flat guide background
        hx, hy = self.screen(sc, "head")
        win = a[int(hy) - 14:int(hy) + 14, int(hx) - 14:int(hx) + 14, :3]
        lum = win.mean(axis=2)
        grey = (np.abs(win[..., 0] - win[..., 1]) < 14) & (np.abs(win[..., 1] - win[..., 2]) < 24) & (lum > 95) & (lum < 160)
        self.assertGreater(grey.sum(), 80)  # the gray head surrounds the projected head joint
        (lx, ly), (rx, ry), (cx, cy) = (self.screen(sc, n) for n in ("l_wrist", "r_wrist", "chest"))
        left, right, chest = px(img, lx, ly), px(img, rx, ry), px(img, cx, cy)
        self.assertGreater(left[2] - left[0], 60)    # character-left limbs are blue
        self.assertGreater(right[0] - right[2], 60)  # character-right limbs are red
        self.assertGreater(lx, rx)                   # facing the camera, the character's left is on screen right
        self.assertLess(max(chest) - min(chest), 30)  # the torso is gray

    def face_pixels(self, yaw):
        """(count, offset in head radii) of the light face-disc pixels over the head for a given body yaw."""
        sc = self.scene()
        self.studio.set_pose_key(sc.shot_id, sc.cast["id"], 0, root={"yaw": yaw})
        shot, member = sc.shot, sc.shot["cast"][0]
        world = rig.solve(rig.evaluate(member["keys"], 0), member["body"])
        head = next(b for b in rig.bones(world, member["body"]) if b["kind"] == "head")
        x, y, z = self.canvas(shot, head["center"])
        r = head["radii"][1] * guide._camera(shot, 0, self.SIZE).focal / z
        win = arr(guide.render_pose_guide(shot, 0, size=self.SIZE))[int(y - r):int(y + r), int(x - r):int(x + r), :3]
        lum = win.mean(axis=2)
        ys, xs = np.nonzero((lum > 190) & (lum < 232) & (win[..., 0] - win[..., 2] >= 6))
        return len(xs), ((xs.mean() + int(x - r) - x) / r if len(xs) else None)

    def test_face_direction_is_legible(self):
        (n0, d0), (n90, d90), (nm, dm), (n180, _) = (self.face_pixels(y) for y in (0, 90, -90, 180))
        self.assertGreater(n0, 60)
        self.assertLess(abs(d0), 0.2)   # facing the camera: the disc is centered
        self.assertGreater(n90, 8)
        self.assertGreater(d90, 0.3)    # yaw 90 faces screen right
        self.assertGreater(nm, 8)
        self.assertLess(dm, -0.3)       # yaw -90 faces screen left
        self.assertLess(n180, 5)        # facing away: no face disc

    def test_onion_ghosts(self):
        sc = self.scene()
        self.studio.apply_preset(sc.shot_id, sc.cast["id"], 12, "wave_right")
        plain = guide.render_pose_guide(sc.shot, 0, size=self.SIZE)
        ghost = guide.render_pose_guide(sc.shot, 0, size=self.SIZE, onion=[12])
        same = guide.render_pose_guide(sc.shot, 0, size=self.SIZE, onion=[0])
        self.assertEqual(arr(plain).tolist(), arr(same).tolist())  # the current frame is never ghosted
        self.assertGreater((np.abs(arr(plain) - arr(ghost)).max(axis=2) > 6).sum(), 300)
        wx, wy = self.screen(sc, "r_wrist", f=12)  # where the waving hand will be
        before, after = px(plain, wx, wy), px(ghost, wx, wy)
        self.assertLess(max(abs(before[i] - BG[i]) for i in range(3)), 4)
        self.assertGreater(after[0] - after[2], 8)  # a faint red tint ...
        self.assertGreater(min(after), 150)         # ... at about 30 % opacity
        lx, ly = self.screen(sc, "l_wrist")
        self.assertEqual(px(plain, lx, ly), px(ghost, lx, ly))  # the current pose is drawn on top

    def test_other_cast_ghost_or_hidden(self):
        sc = self.scene()
        ann = self.studio.add_cast(sc.shot_id, self.studio.create_asset("character", "Ann")["id"], pos=[-1.6, 0, 0])
        hx, hy = self.screen(sc, "head", cid=ann["id"])
        shot, bob = sc.shot, [sc.cast["id"]]
        self.assertEqual(px(guide.render_pose_guide(shot, 0, size=self.SIZE, cast_ids=bob), hx, hy), BG)
        p = px(guide.render_pose_guide(shot, 0, size=self.SIZE, cast_ids=bob, others="ghost"), hx, hy)
        self.assertNotEqual(p, BG)
        self.assertLess(max(p) - min(p), 25)  # gray, not tinted
        self.assertGreater(min(p), 150)       # and faint
        self.assertLess(max(px(guide.render_pose_guide(shot, 0, size=self.SIZE), hx, hy)), 170)  # solid when all selected

    def test_layout_render_and_blocks(self):
        sc = self.scene()
        floor = arr(guide.render_layout(sc.shot, 0, self.SIZE))
        self.assertGreater((np.abs(floor[300:, :, :3] - BG).max(axis=2) > 8).sum(), 800)  # the grid
        for shape, x in (("box", -1.8), ("cylinder", 0.0), ("sphere", 1.8)):
            self.studio.add_object(sc.shot_id, shape, shape, pos=[x, 0, 0], size=[0.8, 1.2, 0.8], rot_y=30, color="#6a9955")
        self.studio.add_object(sc.shot_id, "crate", "box", pos=[0.9, 0, -2.0], size=[1, 1, 1], color="#c04040")
        shot = sc.shot
        img = guide.render_layout(shot, 0, self.SIZE)
        for x in (-1.8, 0, 1.8):
            c = px(img, *self.canvas(shot, [x, 0.6, 0])[:2])
            self.assertGreater(c[1] - c[2], 25, f"block at x={x}")  # each shape shows its color, not the background
        c = px(img, *self.canvas(shot, [0.9, 0.5, -1.5])[:2])  # middle of the crate's front face
        self.assertGreater(c[0] - c[2], 50)
        self.assertEqual(int(((arr(img)[..., 2] - arr(img)[..., 0]) > 60).sum()), 0)  # no mannequin in the layout

    def test_block_hides_figure_behind_it(self):
        sc = self.scene()
        free = guide.render_pose_guide(sc.shot, 0, size=self.SIZE)
        ax, ay = self.screen(sc, "l_ankle")
        self.assertGreater(px(free, ax, ay)[2] - px(free, ax, ay)[0], 60)  # a blue ankle without the table
        self.studio.add_object(sc.shot_id, "table", "box", pos=[0, 0, 1.6], size=[2, 0.8, 0.7], color="#b08968")
        covered = guide.render_pose_guide(sc.shot, 0, size=self.SIZE)
        self.assertGreater(px(covered, ax, ay)[0] - px(covered, ax, ay)[2], 20)  # the table in front hides the leg
        hx, hy = self.screen(sc, "head")
        self.assertEqual(px(covered, hx, hy), px(free, hx, hy))  # but not the head above it

    def test_mannequins_on_transparency(self):
        sc = self.scene()
        img = guide.render_mannequins(sc.shot, 0, self.SIZE)
        self.assertEqual((img.size, img.mode), (self.SIZE, "RGBA"))
        a = arr(img)
        self.assertEqual((a[0, 0, 3], a[-1, -1, 3]), (0, 0))
        hx, hy = self.screen(sc, "head")
        self.assertEqual(a[int(hy), int(hx), 3], 255)
        lx, ly = self.screen(sc, "l_wrist")
        self.assertGreater(a[int(ly), int(lx), 2] - a[int(ly), int(lx), 0], 60)
        self.assertIsNone(guide.render_mannequins(sc.shot, 0, self.SIZE, cast_ids=[]).getbbox())
        edge = a[(a[..., 3] > 0) & (a[..., 3] < 255)]
        self.assertGreater(len(edge), 100)                       # antialiased edges ...
        self.assertGreater(edge[:, :3].sum(axis=1).min(), 150)   # ... without dark fringes

    def test_projection_matches_rig(self):
        for cam in (rig.CAMERA_DEFAULT, {"pos": [3, 2, 4], "target": [0, 1, 0], "fov": 50},
                    {"pos": [0, 9, 0.5], "target": [0, 0, 0], "fov": 30}):
            c = guide._Cam(cam, 800, 600)
            for p in ([0, 0, 0], [1, 1.7, -2], [-2, 0.5, 1]):
                for a, b in zip(c.project(p), rig.project(cam, p, 800, 600)):
                    self.assertAlmostEqual(a, b, places=6)

    def test_sizes_speed_and_odd_cameras(self):
        sc = self.scene()
        self.studio.add_object(sc.shot_id, "table", "box", pos=[1.3, 0, 0.6], size=[1.4, 0.75, 0.8])
        self.studio.add_object(sc.shot_id, "wall", "box", pos=[0, 0, 5.9], size=[12, 3, 0.2])
        for size in ((1024, 1536), (333, 217), (64, 48)):
            self.assertEqual(guide.render_pose_guide(sc.shot, 0, size=size).size, size)
        self.assertRaises(ValueError, guide.render_pose_guide, sc.shot, 0, size=(4, 4))
        t = time.time()
        guide.render_pose_guide(sc.shot, 0)  # default 1536x1024, with blocks
        print(f"\n  pose guide 1536x1024: {time.time() - t:.3f} s")
        self.assertLess(time.time() - t, 1.5)
        for key in ({"pos": [0, 9, 0.01], "target": [0, 0, 0], "fov": 40}, {"pos": [0, -1, 6], "target": [0, 1, 0], "fov": 35},
                    {"pos": [0.3, 1.4, 1.0], "target": [0, 1.2, 0], "fov": 60}, {"pos": [0, 1.2, -0.3], "target": [0, 1.2, -5], "fov": 60}):
            self.studio.set_camera3d_key(sc.shot_id, 0, **key)  # top-down, under the floor, close, looking away
            shot = sc.shot
            self.assertEqual(guide.render_pose_guide(shot, 0, size=(256, 170)).size, (256, 170))
            guide.render_layout(shot, 0, (256, 170))
            guide.render_mannequins(shot, 0, (256, 170))


# Vector shapes ------------------------------------------------------------------------------------
class VectorTest(unittest.TestCase):
    W, H = 200, 120

    def render(self, *shapes, f=0, step=2, **kw):
        return vector.render_shapes({"id": "lyr", "kind": "vector", "step": step, "shapes": list(shapes)}, f, self.W, self.H, **kw)

    def test_rect_ellipse_and_strokes(self):
        rect = {"type": "rect", "x": 10, "y": 10, "w": 80, "h": 60, "fill": "#ff0000"}
        sharp, rounded = self.render(rect), self.render(dict(rect, radius=20))
        self.assertEqual((sharp.size, sharp.mode), ((self.W, self.H), "RGBA"))
        self.assertEqual(sharp.getpixel((12, 12)), (255, 0, 0, 255))
        self.assertEqual(rounded.getpixel((12, 12))[3], 0)  # the corner is rounded off
        self.assertEqual(rounded.getpixel((50, 40)), (255, 0, 0, 255))
        oval = self.render({"type": "ellipse", "cx": 100, "cy": 60, "rx": 40, "ry": 20, "fill": "#00ff00",
                            "stroke": "#0000ff", "stroke_width": 6})
        self.assertEqual(oval.getpixel((100, 60)), (0, 255, 0, 255))
        self.assertEqual(oval.getpixel((100, 40))[:3], (0, 0, 255))  # the stroke is centered on the outline
        self.assertEqual(oval.getpixel((100, 70))[:3], (0, 255, 0))
        self.assertEqual((oval.getpixel((100, 90))[3], oval.getpixel((152, 60))[3]), (0, 0))

    def test_lines_polygons_and_paths(self):
        img = self.render(
            {"type": "line", "points": [[10, 10], [110, 10]], "stroke": "#00ff00", "stroke_width": 6},
            {"type": "polyline", "points": [[10, 40], [60, 80], [110, 40]], "stroke": "#ffff00", "stroke_width": 4},
            {"type": "polygon", "points": [[130, 10], [190, 10], [130, 70]], "fill": "#ff00ff"},
            {"type": "line", "points": [[10, 100], [100, 100]]},
            {"type": "path", "fill": "#ff0000", "commands": [["M", 100, 118], ["Q", 145, 60, 190, 118], ["Z"]]})
        at = img.getpixel
        self.assertEqual(at((60, 10)), (0, 255, 0, 255))
        self.assertEqual((at((60, 25))[3], at((60, 50))[3]), (0, 0))  # a polyline is stroked, not filled
        self.assertEqual(at((60, 80))[:3], (255, 255, 0))
        self.assertEqual((at((140, 20)), at((180, 60))[3]), ((255, 0, 255, 255), 0))
        self.assertEqual(at((50, 100)), (255, 255, 255, 255))         # a line is white unless told otherwise
        self.assertEqual(at((145, 110)), (255, 0, 0, 255))            # under the quadratic arch ...
        self.assertEqual(at((145, 78))[3], 0)                         # ... which peaks near y = 89
        curve = self.render({"type": "path", "fill": "#00ff00", "commands": [["M", 100, 10], ["C", 100, 60, 190, 60, 190, 10], ["Z"]]})
        self.assertEqual((curve.getpixel((145, 30)), curve.getpixel((105, 50))[3]), ((0, 255, 0, 255), 0))
        ring = self.render({"type": "path", "fill": "#0000ff", "commands": [
            ["M", 10, 10], ["L", 90, 10], ["L", 90, 55], ["L", 10, 55], ["Z"], ["M", 30, 25], ["L", 70, 25], ["L", 70, 40], ["L", 30, 40], ["Z"]]})
        self.assertEqual((ring.getpixel((20, 15)), ring.getpixel((50, 32))[3]), ((0, 0, 255, 255), 0))  # even-odd hole

    def test_text(self):
        def span(align):
            return self.render({"type": "text", "x": 100, "y": 60, "text": "Hello", "font_size": 30, "align": align}).getchannel("A").getbbox()
        left, center, right = span("left"), span("center"), span("right")
        self.assertLessEqual(abs(left[0] - 100), 4)
        self.assertLessEqual(abs(right[2] - 100), 4)
        self.assertLessEqual(abs((center[0] + center[2]) / 2 - 100), 4)
        self.assertLessEqual(abs((center[1] + center[3]) / 2 - 60), 12)  # vertically centered on y
        self.assertGreater(center[3] - center[1], 15)                    # sized by font_size

    def test_keys_visibility_opacity_and_scale(self):
        rect = {"type": "rect", "x": 0, "y": 20, "w": 20, "h": 20, "fill": "#ff0000",
                "keys": {"x": [{"f": 0, "v": 0, "ease": "linear"}, {"f": 10, "v": 100}]}}
        self.assertEqual(self.render(rect, f=0).getpixel((10, 30)), (255, 0, 0, 255))
        mid = self.render(rect, f=5)
        self.assertEqual((mid.getpixel((60, 30)), mid.getpixel((10, 30))[3]), ((255, 0, 0, 255), 0))  # x = 50 mid-way
        self.assertEqual(self.render(rect, f=30).getpixel((110, 30)), (255, 0, 0, 255))                # holds the last key
        windowed = {"type": "rect", "x": 0, "y": 0, "w": 50, "h": 50, "fill": "#ff0000", "from": 4, "to": 8}
        self.assertEqual([self.render(windowed, f=f).getpixel((10, 10))[3] for f in (3, 4, 7, 8)], [0, 255, 255, 0])
        r, g, b, a = self.render(dict(windowed, opacity=0.5, **{"from": None, "to": None})).getpixel((10, 10))
        self.assertLessEqual(abs(a - 128), 2)
        self.assertGreater(r, 250)
        half = self.render({"type": "rect", "x": 100, "y": 60, "w": 40, "h": 40, "fill": "#00ff00"}, scale=0.5)
        self.assertEqual(half.size, (100, 60))
        self.assertEqual((half.getpixel((60, 40)), half.getpixel((40, 20))[3]), ((0, 255, 0, 255), 0))  # coordinates scale

    def test_speedlines_rerandomize_each_cadence_step(self):
        lines = {"type": "speedlines", "cx": 100, "cy": 60, "count": 30, "inner": 20, "outer": 150, "width": 5,
                 "color": "#111111", "seed": 5}
        a, b, c = (arr(self.render(lines, f=f)) for f in (0, 1, 2))
        self.assertGreater((a[..., 3] > 0).mean(), 0.03)
        self.assertEqual(a.tolist(), b.tolist())                      # frames 0 and 1 share a step on twos
        self.assertGreater((a != c).any(axis=2).sum(), 200)           # frame 2 is a new drawing
        self.assertEqual(a.tolist(), arr(self.render(lines, f=0)).tolist())  # deterministic
        self.assertGreater((a != arr(self.render(dict(lines, seed=6)))).any(axis=2).sum(), 200)
        self.assertGreater((a != arr(self.render(lines, f=1, step=1))).any(axis=2).sum(), 200)  # on ones it changes every frame
        self.assertEqual(a[60, 100, 3], 0)                            # the center stays clear (inner radius)

    def test_malformed_shapes_are_skipped(self):
        img = self.render({"type": "rect", "x": "oops", "w": None}, {"type": "polygon", "points": "no"},
                          {"type": "nonsense"}, {"type": "rect", "x": 0, "y": 0, "w": 10, "h": 10, "fill": "#ff0000"})
        self.assertEqual(img.getpixel((5, 5)), (255, 0, 0, 255))
        self.assertIsNone(vector.render_shapes({"shapes": []}, 0, 10, 10).getbbox())


# Compositor ---------------------------------------------------------------------------------------
class ComposeTest(StudioCase):
    def red_cel(self, sc, frame=0, color=RED):
        sc.draw(frame, box((640, 360), 280, 140, 360, 220, color))  # fits to a 40 px square at the frame center

    def test_cel_over_background_and_scaled_output(self):
        sc = self.scene()
        sc.set_bg(solid((640, 360), BLUE))
        self.red_cel(sc)
        img = sc.render(0)
        self.assertEqual((img.size, px(img, 160, 90), px(img, 5, 5)), ((320, 180), RED, BLUE))
        self.assertEqual(sc.render(0, size=(160, 90)).size, (160, 90))
        self.assertRaises(ValueError, sc.render, 0, size=(2, 2))

    def test_keyed_x_moves_the_subject(self):
        sc = self.scene()
        sc.set_bg(solid((640, 360), BLUE))
        self.red_cel(sc)
        self.studio.set_layer_key(sc.shot_id, sc.cel_id, "x", 0, 0, ease="linear")
        self.studio.set_layer_key(sc.shot_id, sc.cel_id, "x", 12, 100, ease="linear")
        for f, want in ((0, 160), (6, 210), (12, 260), (20, 260)):
            self.assertAlmostEqual(centroid(sc.render(f), RED)[0], want, delta=1.0)
        for f, want in ((0, 160), (6, 210), (12, 260)):  # pixel offsets scale with the output size
            self.assertAlmostEqual(centroid(sc.render(f, size=(160, 90)), RED)[0] * 2, want, delta=2.0)

    def test_x_sheet_hold_and_cycle(self):
        sc = self.scene()
        sc.set_bg(solid((640, 360), BLUE))
        self.red_cel(sc, 0, RED)
        self.red_cel(sc, 4, GREEN)
        sc.draw(8, None, status="planned")  # no approved pixels yet: it does not expose
        frames = [sc.render(f) for f in range(8)]
        self.assertEqual([px(im, 160, 90) for im in frames], [RED] * 4 + [GREEN] * 4)
        self.assertEqual(arr(frames[0]).tolist(), arr(frames[3]).tolist())  # a hold is the same picture
        self.studio.update_layer(sc.shot_id, sc.cel_id, {"cycle": {"start": 0, "end": 4, "until": 12}})
        self.assertEqual([px(sc.render(f), 160, 90) for f in (3, 4, 5, 9, 12)], [RED, RED, RED, RED, GREEN])

    def test_camera_pan_zoom_and_parallax(self):
        sc = self.scene(cast=False)
        sc.add_image(box((320, 180), 180, 60, 190, 120, RED), parallax=1.0)
        sc.add_image(box((320, 180), 200, 60, 210, 120, BLUE), parallax=0.0)
        sc.add_image(box((320, 180), 250, 60, 260, 120, GREEN), parallax=0.5)
        self.studio.set_camera_key(sc.shot_id, 0, {"pan_x": 0}, ease="linear")
        self.studio.set_camera_key(sc.shot_id, 10, {"pan_x": 40, "zoom": 2}, ease="linear")
        at = lambda f, c: centroid(sc.render(f), c)[0]  # noqa: E731
        self.assertAlmostEqual(at(0, RED), 184.5, delta=1)
        # x' = 160 + (x - 160 - pan * p) * zoom_p, with zoom_p = 1 + (zoom - 1) * p
        self.assertAlmostEqual(at(5, RED), 160 + (184.5 - 160 - 20) * 1.5, delta=1.5)
        self.assertAlmostEqual(at(5, BLUE), 204.5, delta=1)  # parallax 0: fixed to the screen
        self.assertAlmostEqual(at(5, GREEN), 160 + (254.5 - 160 - 10) * 1.25, delta=1.5)
        self.assertAlmostEqual(at(10, RED), 160 + (184.5 - 160 - 40) * 2.0, delta=1.5)
        self.assertAlmostEqual(at(10, GREEN), 160 + (254.5 - 160 - 20) * 1.5, delta=1.5)

    def test_rotation_skew_scale_anchor_and_fit(self):
        sc = self.scene(cast=False)
        lid = sc.add_image(box((320, 180), 190, 80, 210, 100, RED))
        base = lambda lid_, **v: self.studio.update_layer(sc.shot_id, lid_, {"transform": {"base": v}})  # noqa: E731
        near(self, centroid(sc.render(0), RED), (200, 90))
        base(lid, rotation=90)  # clockwise on screen: right of center swings to below it
        near(self, centroid(sc.render(0), RED), (160, 130), 1.5)
        base(lid, rotation=0)
        self.studio.set_camera_key(sc.shot_id, 0, {"rotation": 90}, ease="linear")  # camera roll is R(-roll)
        near(self, centroid(sc.render(0), RED), (160, 50), 1.5)
        self.studio.set_camera_key(sc.shot_id, 0, {"rotation": 0}, ease="linear")
        self.studio.delete_layer(sc.shot_id, lid)
        skewed = sc.add_image(box((320, 180), 150, 130, 170, 150, GREEN))  # centered 50 px below the layer center
        base(skewed, skew_x=45)  # K(45, 0): x grows with y by tan(45 deg)
        near(self, centroid(sc.render(0), GREEN), (160 + 50, 140), 1.5)
        pin = sc.add_image(box((320, 180), 150, 80, 170, 100, BLUE), anchor=[0, 0], fit="none")
        base(pin, scale_x=0.5, scale_y=0.5)  # the image origin sits at the frame center, at half size
        near(self, centroid(sc.render(0), BLUE), (160 + 160 * 0.5, 90 + 90 * 0.5), 1.5)
        sc.add_image(Image.new("RGBA", (640, 180), RED + (255,)), fit="contain")  # fits inside, centered
        img = sc.render(0)
        self.assertEqual((px(img, 160, 90), px(img, 160, 20)), (RED, (0, 0, 0)))

    def test_opacity_and_blend_modes(self):
        sc = self.scene(cast=False)
        sc.set_bg(solid((320, 180), (100, 150, 200)))
        lid = sc.add_image(solid((320, 180), (200, 100, 50)))

        def center(f=0, **props):
            self.studio.update_layer(sc.shot_id, lid, props)
            return px(sc.render(f), 160, 90)
        near(self, center(), (200, 100, 50))
        near(self, center(opacity=0.5), (150, 125, 125))
        near(self, center(opacity=1.0, blend="multiply"), (78.4, 58.8, 39.2))
        near(self, center(blend="screen"), (221.6, 191.2, 210.8))
        near(self, center(blend="add"), (255, 250, 250))
        near(self, center(blend="normal", opacity=0.5), (150, 125, 125))
        self.studio.set_layer_key(sc.shot_id, lid, "opacity", 0, 1.0, ease="linear")
        self.studio.set_layer_key(sc.shot_id, lid, "opacity", 12, 0.0, ease="linear")
        near(self, center(6), (125, 137.5, 162.5))  # layer 0.5 x keyed 0.5 = 0.25
        near(self, center(12), (100, 150, 200))
        near(self, center(0, visible=False), (100, 150, 200))

    def test_flash_and_shake_effects(self):
        sc = self.scene()
        sc.set_bg(solid((640, 360), BLUE))
        self.red_cel(sc)
        self.studio.update_layer(sc.shot_id, sc.cel_id, {"effects": [{"type": "flash", "f": 2, "frames": 4, "color": "#ffffff"}]})
        self.assertEqual((px(sc.render(1), 160, 90), px(sc.render(2), 160, 90)), (RED, (255, 255, 255)))
        self.assertAlmostEqual(px(sc.render(4), 160, 90)[1], (RED[1] + 255) / 2, delta=2)  # half way back
        self.assertEqual((px(sc.render(4), 5, 5), px(sc.render(6), 160, 90)), (BLUE, RED))  # only the layer's own pixels
        self.studio.update_layer(sc.shot_id, sc.cel_id, {"effects": [
            {"type": "shake", "amplitude": 10, "frequency": 2, "start": 0, "end": 6}]})
        base = centroid(sc.render(7), RED)
        for f in (1, 3):
            t = f / 24
            x, y = centroid(sc.render(f), RED)
            self.assertAlmostEqual(x - base[0], 10 * math.sin(2 * math.pi * 2 * t), delta=1.0)
            self.assertAlmostEqual(y - base[1], 10 * math.sin(2 * math.pi * 2 * 1.37 * t + 1.7), delta=1.0)
        self.assertEqual(centroid(sc.render(6), RED), base)  # shake runs for start <= f < end only

    def test_transitions_fade_from_and_to_black(self):
        sc = self.scene(cast=False, duration=24)
        sc.set_bg(solid((320, 180), (200, 100, 50)))
        self.studio.update_shot(sc.shot_id, {"transition_in": {"type": "fade", "frames": 4},
                                             "transition_out": {"type": "fade", "frames": 4}})
        near(self, [px(sc.render(f), 10, 10)[0] for f in (0, 2, 4, 12, 21, 23)], (0, 100, 200, 200, 100, 0))
        self.studio.update_shot(sc.shot_id, {"transition_in": {"type": "cut", "frames": 4}, "transition_out": {"type": "cut", "frames": 0}})
        self.assertEqual(px(sc.render(0), 10, 10)[0], 200)

    def test_animatic_fills_gaps_and_final_does_not(self):
        sc = self.scene(w=480, h=270)
        a = arr(sc.render(0, mode="animatic"))
        self.assertGreater((np.abs(a[..., :3] - BG).max(axis=2) < 6).mean(), 0.2)  # the layout guide behind
        self.assertGreater(((a[..., 2] - a[..., 0]) > 60).sum(), 100)             # blue mannequin limbs
        self.assertGreater(((a[..., 0] - a[..., 2]) > 60).sum(), 100)             # red mannequin limbs
        self.assertEqual(int(arr(sc.render(0, mode="final"))[..., :3].max()), 0)   # nothing to show: black
        self.red_cel(sc, 10)  # approved drawing from frame 10
        self.assertIsNotNone(centroid(sc.render(10, mode="animatic"), RED, 20))
        before = arr(sc.render(3, mode="animatic"))
        self.assertGreater(((before[..., 2] - before[..., 0]) > 60).sum(), 100)    # before it: the mannequin again
        self.assertRaises(ValueError, sc.render, 0, mode="draft")

    def test_premultiplied_edges_and_missing_blobs(self):
        sc = self.scene()
        sc.set_bg(solid((320, 180), (255, 255, 255)))
        sc.add_image(box((640, 360), 281, 141, 359, 219, RED))  # half-pixel edges after the 0.5 scale
        self.assertGreaterEqual(int(arr(sc.render(0))[..., :3].sum(axis=2).min()), sum(RED) - 3)  # no dark halo
        self.red_cel(sc)
        cache = {}
        self.assertEqual(arr(sc.render(0, cache=cache)).tolist(), arr(sc.render(0)).tolist())
        self.assertTrue(cache)
        for d in self.studio.store.list("drawings", shot_id=sc.shot_id):
            os.remove(self.studio.store.blob_path(d["blob"]))
        self.assertEqual(sc.render(0).size, (320, 180))  # a drawing whose picture is gone is just not shown


# Export -------------------------------------------------------------------------------------------
def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames", "-show_entries",
                          "stream=codec_name,width,height,pix_fmt,nb_read_frames", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)["streams"][0]


class ExportTest(StudioCase):
    def moving_scene(self, **kw):
        sc = self.scene(duration=12, **kw)
        sc.set_bg(solid((640, 360), BLUE))
        sc.draw(0, box((640, 360), 280, 140, 360, 220, RED))
        self.studio.set_layer_key(sc.shot_id, sc.cel_id, "x", 0, 0, ease="linear")
        self.studio.set_layer_key(sc.shot_id, sc.cel_id, "x", 11, 110, ease="linear")
        return sc

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg is not installed")
    def test_mp4_export(self):
        sc = self.moving_scene()
        out, calls = Path(self.tmp.name) / "out" / "shot.mp4", []
        self.assertEqual(compose.export(self.studio.store, sc.shot, out, fmt="mp4", mode="final",
                                        progress=lambda d, n: calls.append((d, n))), out)
        self.assertGreater(out.stat().st_size, 1500)
        self.assertEqual((calls[0], calls[-1], len(calls)), ((1, 12), (12, 12), 12))
        info = probe(out)
        self.assertEqual((info["codec_name"], info["pix_fmt"], info["width"], info["height"]), ("h264", "yuv420p", 320, 180))
        self.assertEqual(int(info["nb_read_frames"]), 12)
        self.assertEqual(list(out.parent.glob("*.part")), [])
        odd = self.moving_scene(w=321, h=181)  # yuv420p needs even sizes
        compose.export(self.studio.store, odd.shot, Path(self.tmp.name) / "odd.mp4")
        self.assertEqual((probe(Path(self.tmp.name) / "odd.mp4")["width"], probe(Path(self.tmp.name) / "odd.mp4")["height"]), (322, 182))

    def test_png_zip_export(self):
        sc = self.moving_scene()
        out, calls = Path(self.tmp.name) / "frames.zip", []
        compose.export(self.studio.store, sc.shot, out, fmt="png", progress=lambda d, n: calls.append(d))
        self.assertEqual(calls, list(range(1, 13)))
        with zipfile.ZipFile(out) as z:
            names = z.namelist()
            self.assertEqual((names[:2], sorted(names)[-2:], len(names)), (["frame_0000.png", "frame_0001.png"], ["frame_0011.png", "timing.json"], 13))
            self.assertEqual(json.loads(z.read("timing.json")), {"fps": 24, "duration": 12, "width": 320, "height": 180})
            first, last = (Image.open(z.open(n)).convert("RGB") for n in ("frame_0000.png", "frame_0011.png"))
        self.assertEqual(first.size, (320, 180))
        self.assertLess(centroid(first, RED)[0] + 100, centroid(last, RED)[0])  # the subject moved across the shot

    def test_ffmpeg_failures_are_reported(self):
        sc = self.moving_scene()
        saved, empty = os.environ["PATH"], tempfile.mkdtemp(dir=self.tmp.name)
        try:
            os.environ["PATH"] = empty
            with self.assertRaisesRegex(compose.ExportError, "ffmpeg was not found"):
                compose.export(self.studio.store, sc.shot, Path(self.tmp.name) / "a.mp4")
            fake = Path(empty) / "ffmpeg"
            fake.write_text("#!/bin/sh\necho 'boom: no encoder' >&2\nexit 3\n")
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
            with self.assertRaisesRegex(compose.ExportError, r"exit 3.*boom: no encoder"):
                compose.export(self.studio.store, sc.shot, Path(self.tmp.name) / "b.mp4")
        finally:
            os.environ["PATH"] = saved
        self.assertEqual([p.name for p in Path(self.tmp.name).glob("b.mp4*")], [])  # nothing half-written is left behind
        self.assertRaises(ValueError, compose.export, self.studio.store, sc.shot, Path(self.tmp.name) / "x.gif", fmt="gif")
        self.assertRaises(compose.ExportError, compose.export, self.studio.store, dict(sc.shot, duration=0),
                          Path(self.tmp.name) / "x.zip", fmt="png")

    def test_frame_timing_is_practical(self):
        sc = self.moving_scene(w=1280, h=720)
        sc.set_bg(solid((1536, 1024), BLUE))
        sc.draw(0, box((1536, 1024), 600, 200, 900, 800, RED))
        cache, t = {}, time.time()
        for f in range(6):
            compose.render_frame(self.studio.store, sc.shot, f, mode="final", cache=cache)
        print(f"\n  composite 1280x720, 2 layers: {(time.time() - t) / 6:.3f} s per frame")
        self.assertLess((time.time() - t) / 6, 1.0)


if __name__ == "__main__":
    unittest.main()
