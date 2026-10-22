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

from animator import framing, compose, guide, guide_mesh, rig, server, vector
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

    def along(self, sc, a, b, t=0.5, f=0, cid=None):
        """Canvas position a fraction t of the way along the bone from joint a to joint b. The bones are diamonds that
        come to a point at their joints, so the colors are probed on their bodies."""
        (ax, ay), (bx, by) = self.screen(sc, a, f, cid), self.screen(sc, b, f, cid)
        return ax + (bx - ax) * t, ay + (by - ay) * t

    @staticmethod
    def patch(img, x, y, r=2):
        """Median color of the square around a canvas position: a facet edge running through it does not matter."""
        x, y = int(round(x)), int(round(y))
        return tuple(int(v) for v in np.median(arr(img)[y - r:y + r + 1, x - r:x + r + 1, :3].reshape(-1, 3), axis=0))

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
        left = self.patch(img, *self.along(sc, "l_shoulder", "l_elbow"))
        right = self.patch(img, *self.along(sc, "r_shoulder", "r_elbow"))
        chest = self.patch(img, *self.along(sc, "spine", "chest"))
        self.assertGreater(left[2] - left[0], 45)     # character-left limbs are blue
        self.assertGreater(right[0] - right[2], 45)   # character-right limbs are red
        self.assertLess(max(chest) - min(chest), 45)  # the torso is neutral: gray with a cream front panel
        self.assertGreater(self.screen(sc, "l_wrist")[0], self.screen(sc, "r_wrist")[0])  # facing the camera, left is screen right

    def head_view(self, yaw):
        """A guide with the body turned by `yaw`: (number of light face-disc pixels over the head, their mean offset from
        the head center in head radii, how far the head reaches right minus left of its center at eye level in pixels:
        the nose cone sticks out toward the facing direction)."""
        sc = self.scene()
        self.studio.set_pose_key(sc.shot_id, sc.cast["id"], 0, root={"yaw": yaw})
        shot, member = sc.shot, sc.shot["cast"][0]
        world = rig.solve(rig.evaluate(member["keys"], 0), member["body"])
        head = next(b for b in rig.bones(world, member["body"]) if b["kind"] == "head")
        x, y, z = self.canvas(shot, head["center"])
        r = head["radii"][1] * guide._camera(shot, 0, self.SIZE).focal / z
        a = arr(guide.render_pose_guide(shot, 0, size=self.SIZE))
        win = a[int(y - r):int(y + r), int(x - r):int(x + r), :3]
        ys, xs = np.nonzero((win.mean(axis=2) > 175) & (win[..., 0] - win[..., 2] >= 6))
        cols = np.nonzero((np.abs(a[int(y) - 3:int(y) + 4, :, :3] - BG).max(axis=2) > 14).any(axis=0))[0]  # above the horizon
        return len(xs), ((xs.mean() + int(x - r) - x) / r if len(xs) else None), (cols.max() + 1 - x) - (x - cols.min())

    def test_face_direction_is_legible(self):
        v = {yaw: self.head_view(yaw) for yaw in (0, 45, -45, 90, -90, 135, 180)}
        self.assertGreater(v[0][0], 60)
        self.assertLess(abs(v[0][1]), 0.2)  # facing the camera: the disc is centered ...
        self.assertLess(abs(v[0][2]), 2)    # ... and the nose points at the lens
        self.assertGreater(v[45][1], 0.3)   # yaw 45 faces screen right: the disc moves that way
        self.assertLess(v[-45][1], -0.3)
        self.assertGreater(v[90][2], 3)     # in profile the nose cone points the way the character faces
        self.assertLess(v[-90][2], -3)
        self.assertLess(v[135][0], 5)       # facing away: no face disc
        self.assertLess(v[180][0], 5)
        self.assertLess(abs(v[180][2]), 2)  # and the nose is hidden behind the head

    def test_onion_ghosts(self):
        sc = self.scene()
        self.studio.apply_preset(sc.shot_id, sc.cast["id"], 12, "wave_right")
        plain = guide.render_pose_guide(sc.shot, 0, size=self.SIZE)
        ghost = guide.render_pose_guide(sc.shot, 0, size=self.SIZE, onion=[12])
        same = guide.render_pose_guide(sc.shot, 0, size=self.SIZE, onion=[0])
        self.assertEqual(arr(plain).tolist(), arr(same).tolist())  # the current frame is never ghosted
        self.assertGreater((np.abs(arr(plain) - arr(ghost)).max(axis=2) > 6).sum(), 300)
        wx, wy = self.along(sc, "r_elbow", "r_wrist", f=12)  # where the waving forearm will be
        before, after = self.patch(plain, wx, wy, 1), self.patch(ghost, wx, wy, 1)
        self.assertLess(max(abs(before[i] - BG[i]) for i in range(3)), 4)
        self.assertGreater(after[0] - after[2], 8)  # a faint red tint ...
        self.assertGreater(min(after), 150)         # ... at about 30 % opacity
        lx, ly = self.along(sc, "l_shoulder", "l_elbow")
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
        ax, ay = self.along(sc, "l_knee", "l_ankle", 0.45)
        shin = self.patch(free, ax, ay)
        self.assertGreater(shin[1] - shin[0], 45)  # a green (left leg) shin without the table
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
        lx, ly = (int(round(v)) for v in self.along(sc, "l_shoulder", "l_elbow"))
        self.assertEqual(a[ly, lx, 3], 255)
        self.assertGreater(a[ly, lx, 2] - a[ly, lx, 0], 45)
        self.assertIsNone(guide.render_mannequins(sc.shot, 0, self.SIZE, cast_ids=[]).getbbox())
        part = a[(a[..., 3] >= 64) & (a[..., 3] < 255)]
        self.assertGreater(len(part), 100)  # antialiased edges ...
        # ... without dark fringes: a blended edge pixel is never darker than the darkest (outline) pixel of the figure
        darkest = min(a[a[..., 3] == 255][:, :3].sum(axis=1).min(), sum(guide_mesh.HAIR) * 0.55 * 0.68)  # hair at the rim
        self.assertGreaterEqual(part[:, :3].sum(axis=1).min(), darkest - 12)

    def test_projection_matches_rig(self):
        for cam in (rig.CAMERA_DEFAULT, {"pos": [3, 2, 4], "target": [0, 1, 0], "fov": 50},
                    {"pos": [0, 9, 0.5], "target": [0, 0, 0], "fov": 30}):
            c = guide._Cam(cam, 800, 600)
            for p in ([0, 0, 0], [1, 1.7, -2], [-2, 0.5, 1]):
                for a, b in zip(c.project(p), rig.project(cam, p, 800, 600)):
                    self.assertAlmostEqual(a, b, places=6)

    def test_bones_are_octahedral_diamonds(self):
        """Eight faces; the square cross-section sits 0.22 L from the parent joint, as wide as the bone's radius (at
        most 0.35 L) and turned with the parent joint."""
        for radius, half in ((0.05, 0.05), (0.9, 0.35)):
            tris, normals = guide_mesh.bone_mesh([0, 1, 0], [0, 0, 0], rig.IDENTITY, radius)  # a bone hanging from y = 1
            self.assertEqual((tris.shape, normals.shape), ((8, 3, 3), (8, 3)))
            verts = {tuple(round(float(c), 6) for c in v) for t in tris for v in t}
            self.assertEqual(len(verts), 6)  # the two joints and four corners
            self.assertLessEqual({(0.0, 1.0, 0.0), (0.0, 0.0, 0.0)}, verts)
            corners = np.array(sorted(verts - {(0.0, 1.0, 0.0), (0.0, 0.0, 0.0)}))
            self.assertTrue(np.allclose(corners[:, 1], 0.78))                    # 0.22 of the way from the parent
            self.assertTrue(np.allclose(np.hypot(corners[:, 0], corners[:, 2]), half))
            self.assertAlmostEqual(abs(corners[:, 0]).max(), half)               # spanned by the parent's x axis
            self.assertGreater(((tris.mean(axis=1) - [0, 0.78, 0]) * normals).sum(axis=1).min(), 0)  # faces point outward
        tris, _ = guide_mesh.bone_mesh([0, 1, 0], [0, 0, 0], rig.rot_y(45), 0.05)  # a parent twisted by 45 degrees
        twisted = np.array([v for t in tris for v in t if abs(v[1] - 0.78) < 1e-6])
        self.assertAlmostEqual(abs(twisted[:, 0]).max(), 0.05 * math.cos(math.radians(45)))
        tris, _ = guide_mesh.bone_mesh([0, 0, 0], [1, 0, 0], rig.IDENTITY, 0.05)  # along the parent's x axis: uses z
        self.assertTrue(np.allclose(sorted({round(float(v[0]), 6) for t in tris for v in t}), [0, 0.22, 1]))

    def test_depth_shading_runs_along_a_limb_reaching_at_the_lens(self):
        """Near parts are brighter and far parts darker, so a limb pointing toward or away from the camera shades along
        its length (a forearm, nearer or farther than the upper arm, against the upper arm's own facets)."""
        sc = self.scene()
        self.studio.set_camera3d_key(sc.shot_id, 0, pos=[3.2, 1.7, 4.6], target=[0, 1.0, 0], fov=35)
        ratio = {}
        for name, swing in (("toward", 90), ("away", -90)):  # the left arm raised forward / backward
            self.studio.set_pose_key(sc.shot_id, sc.cast["id"], 0, joints={"l_shoulder": [swing, 0, 0], "l_elbow": [0, 0, 0]})
            img = guide.render_pose_guide(sc.shot, 0, size=self.SIZE)
            upper = sum(self.patch(img, *self.along(sc, "l_shoulder", "l_elbow")))
            ratio[name] = sum(self.patch(img, *self.along(sc, "l_elbow", "l_wrist"))) / upper
        # The forearm is a lighter shade than the upper arm by design; the depth shading still separates them.
        self.assertGreater(ratio["toward"], ratio["away"] * 1.15)

    def test_facets_have_edges(self):
        """Thin darker lines outline every facet: the ridge between a thigh's two visible faces, and its outline."""
        sc = self.scene()
        img = arr(guide.render_pose_guide(sc.shot, 0, size=self.SIZE))
        x, y = self.along(sc, "l_hip", "l_knee")
        mid = int(round(x))  # the ridge runs down the middle of the thigh, seen from the front
        row = img[int(round(y)), mid - 20:mid + 21, :3].mean(axis=1)
        win = img[int(round(y)), mid - 20:mid + 21, :3]
        thigh = np.nonzero(win[:, 2] - win[:, 0] > 15)[0]  # the blue pixels of the left thigh, outline included
        inside = row[thigh.min() + 3:thigh.max() - 2]
        faces = float(np.median(inside))
        self.assertLess(inside.min(), 0.9 * faces)  # a darker line between two of the thigh's facets
        self.assertLess(min(row[thigh.min() + 1], row[thigh.max() - 1]), 0.9 * faces)  # and one around the silhouette

    def test_hand_in_front_of_the_face_hides_it(self):
        """Everything shares one z-buffer: a hand nearer than the head covers the face disc it passes over."""
        sc = self.scene()
        free = guide.render_pose_guide(sc.shot, 0, size=self.SIZE)
        self.studio.set_pose_key(sc.shot_id, sc.cast["id"], 0, joints={"r_shoulder": [60, 0, 0], "r_elbow": [100, -30, 0]})
        raised = guide.render_pose_guide(sc.shot, 0, size=self.SIZE)
        for t in (0.5, 0.6):  # along the hand, in front of the face
            hand = self.patch(raised, *self.along(sc, "r_wrist", "r_hand", t), 1)
            self.assertGreater(hand[0] - hand[2], 60, f"hand at {t}")
        self.assertGreater(min(self.patch(free, *self.along(sc, "r_wrist", "r_hand", 0.6), 1)), 200)  # the light disc

    def test_nearer_figure_hides_a_farther_one_whatever_the_cast_order(self):
        sc = self.scene()
        near = sc.cast["id"]  # first in the cast, but 1.6 m closer to the camera than Ann, who comes second
        self.studio.set_pose_key(sc.shot_id, near, 0, root={"pos": [0, 0, 1.6]})
        far = self.studio.add_cast(sc.shot_id, self.studio.create_asset("character", "Ann")["id"], pos=[0, 0, 0])["id"]
        shot = sc.shot
        both = arr(guide.render_pose_guide(shot, 0, size=self.SIZE))
        alone = arr(guide.render_pose_guide(shot, 0, size=self.SIZE, cast_ids=[near]))
        solid = np.asarray(guide.render_mannequins(shot, 0, self.SIZE, cast_ids=[near]).getchannel("A")) == 255
        inner = solid.copy()
        for dy in range(-3, 4):  # away from the near figure's own outline
            for dx in range(-3, 4):
                inner &= np.roll(np.roll(solid, dy, axis=0), dx, axis=1)
        behind = np.asarray(guide.render_mannequins(shot, 0, self.SIZE, cast_ids=[far]).getchannel("A")) > 0
        self.assertGreater((behind & inner).sum(), 100)                 # the far figure does stand behind the near one
        self.assertGreater((np.abs(both - alone).max(axis=2) > 6).sum(), 300)  # and shows where it is not hidden
        self.assertEqual(both[inner].tolist(), alone[inner].tolist())   # but nothing of it shows through the near one

    def test_sizes_speed_and_odd_cameras(self):
        sc = self.scene()
        self.studio.add_object(sc.shot_id, "table", "box", pos=[1.3, 0, 0.6], size=[1.4, 0.75, 0.8])
        self.studio.add_object(sc.shot_id, "wall", "box", pos=[0, 0, 5.9], size=[12, 3, 0.2])
        for size in ((1024, 1536), (333, 217), (64, 48)):
            self.assertEqual(guide.render_pose_guide(sc.shot, 0, size=size).size, size)
        self.assertRaises(ValueError, guide.render_pose_guide, sc.shot, 0, size=(4, 4))
        t = time.perf_counter()
        guide.render_pose_guide(sc.shot, 0)  # default 1536x1024, with blocks
        took = time.perf_counter() - t
        print(f"\n  pose guide 1536x1024: {took:.3f} s")
        self.assertLess(took, 0.5)
        for key in ({"pos": [0, 9, 0.01], "target": [0, 0, 0], "fov": 40}, {"pos": [0, -1, 6], "target": [0, 1, 0], "fov": 35},
                    {"pos": [0.3, 1.4, 1.0], "target": [0, 1.2, 0], "fov": 60}, {"pos": [0, 1.2, -0.3], "target": [0, 1.2, -5], "fov": 60},
                    {"pos": [0.02, 1.2, 0.05], "target": [0, 1.2, -5], "fov": 70}, {"pos": [0, 1.65, 0.0], "target": [0, 1.0, 0.2], "fov": 90}):
            self.studio.set_camera3d_key(sc.shot_id, 0, **key)  # top-down, under the floor, close, looking away, inside the body
            shot = sc.shot
            self.assertEqual(guide.render_pose_guide(shot, 0, size=(256, 170)).size, (256, 170))
            guide.render_layout(shot, 0, (256, 170))
            guide.render_mannequins(shot, 0, (256, 170))

    def test_cutout_guide_speed_with_onion_ghosts(self):
        """What the studio sends for a drawing: a tight window on a 1024 x 1536 canvas, with faint start / end ghosts."""
        sc = self.scene(w=1920, h=1080)
        for f, name in ((6, "crouch"), (12, "run_stride")):
            self.studio.apply_preset(sc.shot_id, sc.cast["id"], f, name)
        shot = sc.shot
        window, size = framing.fit_window(rig.screen_bounds(shot, shot["cast"][0], 0, 1920, 1080))
        took = {}
        for name, onion in (("alone", ()), ("with ghosts", (6, 12))):
            guide.render_pose_guide(shot, 0, size=size, window=window, onion=onion)
            t = time.perf_counter()
            guide.render_pose_guide(shot, 0, size=size, window=window, onion=onion)
            took[name] = time.perf_counter() - t
        print(f"\n  cut-out guide {size[0]}x{size[1]}: {took['alone']:.3f} s, with two onion ghosts {took['with ghosts']:.3f} s")
        self.assertLess(took["alone"], 0.5)
        self.assertLess(took["with ghosts"], 1.5)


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
