"""The lit look (docs/design.md "Lit look"): colour, light and mood judged in 3D before anything is drawn. Offline: no model turn ever starts.

  * the data: look, block colours, palettes, a cut's own look and lights; validation; the routes and tools that carry them; the previs
    fingerprint; the studio setting and the call's flag that choose lit or plain
  * the renderer (animator/lit_render.py): colours, lights, emissive blocks, fog, bloom, sky and glass each change the pixels they should
    and only those; a shot with no look and no lights is drawn as it always was; a lit 1280x720 frame of 6 mannequins and 60 blocks is fast
  * the browser's twins under node (web/js/lit-data.js, lit-geom.js, lit-cpu.js, compositor-lit.js, lit-view.js, scene-cams.js): the same data,
    geometry and picture as Python, within a tolerance. The GPU renderer (lit-gl.js) is looked at by hand in headless Firefox: it needs a GL
    context, and it is the same arithmetic as lit-cpu.js (its measured difference from Python is in docs/design.md)."""

import base64
import concurrent.futures
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_mcp import StudioCase  # noqa: E402

from animator import compose, lights, lit, lit_geom, lit_render, model, previs, rig, scenes, server  # noqa: E402
from animator.studio import StudioError  # noqa: E402

NODE = shutil.which("node")
JS = ROOT / "web" / "js"
STAND = rig.preset("stand")["joints"]


# ---- scenes to draw ------------------------------------------------------------------------------------------------------------------
def person(i, name, x, z, yaw, palette=None, preset="stand", height=1.7, **extra):
    p = rig.preset(preset)
    return {"id": f"c{i}", "name": name, "body": {"height_m": height}, "layer_id": f"l{i}", **({"palette": palette} if palette else {}), **extra,
            "keys": [{"f": 0, "root": {"pos": [x, 0, z], "yaw": yaw}, "joints": p["joints"], "ease": "linear"}]}


def block(i, name, shape, pos, size, color, rot_y=0, **extra):
    return {"id": f"o{i}", "name": name, "shape": shape, "pos": pos, "size": size, "rot_y": rot_y, "color": color, **extra}


RED = {"skin": "#e0a583", "hair": "#2a1d33", "body": "#c8423b", "accent": "#f2c14e"}
KEY = {"name": "Key", "role": "key", "color": "#fff2e0", "intensity": 0.9, "dir": [-0.5, 0.6, 0.6]}
FILL = {"name": "Fill", "role": "fill", "color": "#7a8fd0", "intensity": 0.4, "dir": [0.6, 0.2, 0.6]}
SHADOW = {"name": "Shadow", "role": "ambient", "color": "#303a66", "intensity": 0.6}


def stage(w=320, h=180, **over):
    """A character between two crates, a far wall, a sign in the sky: the camera at 7 m looks a little down at the horizon."""
    shot = {"id": "s", "width": w, "height": h, "duration": 24, "fps": 24, "layers": [], "cast": [person(0, "Mara", 0, 0, 0, RED)],
            "objects": [block(0, "Left", "box", [-2.4, 0, -0.5], [1.2, 1.2, 1.2], "#d04040"),
                        block(1, "Right", "box", [2.4, 0, -0.5], [1.2, 1.2, 1.2], "#40b050"),
                        block(2, "Far", "box", [-0.5, 0, -30], [6, 6, 1], "#8080ff")],
            "camera3d": {"keys": [{"f": 0, "pos": [0, 1.5, 7], "target": [0, 1.0, 0], "fov": 40, "ease": "linear"}]},
            "lights": [dict(KEY), dict(FILL), dict(SHADOW)], "look": {"sky": ["#103060", "#4068a8"]}}
    shot.update(over)
    return shot


def draw(shot, f=0, size=None, **kw):
    size = size or (shot["width"], shot["height"])
    return lit_render.render(shot, f, size, mouths=kw.pop("mouths", {}), eyes=kw.pop("eyes", {}), **kw)


def rgb(img):
    return np.asarray(img)[..., :3].astype(int)


def moved(a, b, tol=2):
    """Which pixels differ between two pictures by more than tol levels."""
    return np.abs(rgb(a) - rgb(b)).max(axis=2) > tol


def where(m):
    ys, xs = np.nonzero(m)
    return (xs.min(), ys.min(), xs.max(), ys.max()) if len(xs) else None


def box_of(shot, o, pad=0):
    """The pixels (x0, y0, x1, y1) a layout block covers (a box: its eight corners projected)."""
    cam, (w, h) = rig.camera_at(shot, 0), (shot["width"], shot["height"])
    x, y, z = o["pos"]
    sx, sy, sz = o["size"]
    pts = [rig.project(cam, [x + a * sx / 2, y + b * sy, z + c * sz / 2], w, h) for a in (-1, 1) for b in (0, 1) for c in (-1, 1)]
    return (int(min(p[0] for p in pts)) - pad, int(min(p[1] for p in pts)) - pad, int(max(p[0] for p in pts)) + pad, int(max(p[1] for p in pts)) + pad)


def figure_box(shot, i=0, pad=0):
    """The pixels a character covers: its triangles projected."""
    cam, (w, h) = rig.camera_at(shot, 0), (shot["width"], shot["height"])
    fg = lit_geom.Figure(shot["cast"][i], 0, i, None, False)
    pts = [rig.project(cam, v, w, h) for tri in fg.tri for v in tri]
    pts = [p for p in pts if p[0] is not None]
    return (int(min(p[0] for p in pts)) - pad, int(min(p[1] for p in pts)) - pad, int(max(p[0] for p in pts)) + pad, int(max(p[1] for p in pts)) + pad)


def inside(m, box):
    """Whether every changed pixel of the mask m is in the box."""
    out = m.copy()
    out[max(0, box[1]):max(0, box[3] + 1), max(0, box[0]):max(0, box[2] + 1)] = False
    return not out.any()


# ---- the data --------------------------------------------------------------------------------------------------------------------------
class DataTest(unittest.TestCase):
    """animator/lit.py: what is accepted, what is stored, what a renderer reads back."""

    def test_colours_are_checked_and_lowercased(self):
        self.assertEqual(lit.hex_color("FFAA00"), "#ffaa00")
        self.assertEqual(lit.hex_color(" #FfAa00 "), "#ffaa00")
        self.assertEqual(lit.hex_color("#F80"), "#ff8800")                 # (a short color is its long one)
        for bad in ("red", "#12345", "#gg0000", "", None, 5):
            with self.assertRaises(ValueError):
                lit.hex_color(bad)

    def test_look_is_merged_by_key_and_null_takes_a_key_or_the_whole_look_off(self):
        look = lit.merge_look(None, {"sky": ["#102030", "#405060"], "bloom": 0.5})
        self.assertEqual(look, {"sky": ["#102030", "#405060"], "bloom": 0.5})
        look = lit.merge_look(look, {"fog": {"color": "#8090A0", "near": 5, "far": 50}})
        self.assertEqual(look["fog"], {"color": "#8090a0", "near": 5.0, "far": 50.0})
        self.assertEqual(look["bloom"], 0.5)                              # the keys not given stay
        look = lit.merge_look(look, {"bloom": None})
        self.assertNotIn("bloom", look)
        self.assertEqual(lit.merge_look(look, {"fog": None, "sky": None}), None)   # nothing left: no look
        self.assertIsNone(lit.merge_look(look, None))
        self.assertEqual(lit.merge_look(None, {"sky": "#112233"})["sky"], ["#112233", "#112233"])   # one color is both
        self.assertEqual(lit.merge_look(None, {"fog": {}})["fog"], {"near": 4.0, "far": 60.0})     # the fog's color is the horizon's unless given

    def test_a_bad_look_says_what_is_wrong(self):
        for bad, words in (({"sky": ["#000000"]}, "two colors"), ({"sky": ["#000000", "blue"]}, "color"), ({"bloom": 2}, "0 to 1"),
                           ({"bloom": "lots"}, "number"), ({"fog": {"near": 10, "far": 5}}, "farther"), ({"fog": {"colour": "#fff"}}, "colour"),
                           ({"mist": 1}, "mist"), ("grim", "look is")):
            with self.assertRaises(ValueError, msg=bad) as e:
                lit.merge_look(None, bad)
            self.assertIn(words, str(e.exception))

    def test_palette_is_merged_and_checked(self):
        p = lit.merge_palette(None, {"body": "#AA0000", "skin": "#e0a583"})
        self.assertEqual(p, {"body": "#aa0000", "skin": "#e0a583"})
        p = lit.merge_palette(p, {"hair": "#101010", "body": None})
        self.assertEqual(p, {"skin": "#e0a583", "hair": "#101010"})
        self.assertIsNone(lit.merge_palette(p, None))
        for bad in ({"shoes": "#000000"}, {"body": "teal"}, "red"):
            with self.assertRaises(ValueError):
                lit.merge_palette(None, bad)

    def test_a_block_has_a_color_an_emissive_and_an_opacity(self):
        self.assertEqual(lit.check_block({"color": "#ABCDEF", "emissive": 0.5, "opacity": 0.25}), {"color": "#abcdef", "emissive": 0.5, "opacity": 0.25})
        self.assertEqual(lit.check_block({"color": None, "emissive": None, "opacity": None}), {"color": lit.DEFAULT_BLOCK, "emissive": None, "opacity": None})
        for bad in ({"color": "mauve"}, {"emissive": 2}, {"opacity": -0.1}, {"emissive": "x"}):
            with self.assertRaises(ValueError):
                lit.check_block(bad)
        o = block(0, "x", "box", [0, 0, 0], [1, 1, 1], "#808080", emissive=0.4, opacity=0.5)
        got = lit.block_look(o)
        self.assertEqual((got["emissive"], got["opacity"]), (0.4, 0.5))
        self.assertAlmostEqual(got["color"][0], (128 / 255) ** 2)           # (lit in a space that squares what is stored)
        self.assertEqual(lit.block_look({}), {"color": lit.lin(lit.parse(lit.DEFAULT_BLOCK)), "emissive": 0.0, "opacity": 1.0})

    def test_a_palette_defaults_go_round_with_the_place_in_the_cast(self):
        a, b = lit.palette_of({}, 0), lit.palette_of({}, 1)
        self.assertNotEqual(a["body"], b["body"])                       # two characters with no palettes are told apart
        self.assertEqual(lit.palette_of({}, 0)["body"], lit.palette_of({}, len(lit.BODY_CYCLE))["body"])
        self.assertIsNone(a["accent"])                                  # no accent unless the palette has one
        own = lit.palette_of({"palette": {"body": "#ff0000", "accent": "#00ff00"}}, 3)
        self.assertEqual(own["body"], (1.0, 0.0, 0.0))
        self.assertEqual(own["accent"], (0.0, 1.0, 0.0))
        self.assertEqual(own["skin"], lit.lin(lit.parse(lit.DEFAULT_SKIN)))

    def test_the_look_a_renderer_reads_has_defaults_and_never_raises(self):
        plain = lit.effective_look({})
        self.assertFalse(plain["has_sky"])
        self.assertIsNone(plain["fog"])
        self.assertEqual(plain["bloom"], 0.0)
        odd = lit.effective_look({"look": {"sky": ["#zzz", None], "fog": {"near": "x", "far": 1}, "bloom": "much"}})
        self.assertEqual(odd["bloom"], 0.0)
        self.assertEqual(odd["fog"]["near"], 4.0)
        fog = lit.effective_look({"look": {"sky": ["#000000", "#ff0000"], "fog": {"near": 3, "far": 3}}})["fog"]
        self.assertGreater(fog["far"], fog["near"])
        self.assertEqual(fog["color"], (1.0, 0.0, 0.0))                 # (linear) the horizon's, as no color was given

    def test_lights_default_to_a_key_fill_and_rim_from_the_camera_side(self):
        cam = {"pos": [0, 1.5, 7], "target": [0, 1, 0], "fov": 40}
        rig_ = lit.lights_at({}, 0, cam)
        self.assertEqual([L["role"] for L in rig_], ["key", "fill", "rim"])
        for L in rig_:
            self.assertAlmostEqual(math.sqrt(sum(c * c for c in L["dir"])), 1.0)
        self.assertGreater(rig_[0]["dir"][2], 0)                        # the key is on the camera's side (+z: the camera looks toward -z)
        self.assertLess(rig_[2]["dir"][2], 0)                           # the rim is behind the subject
        own = lit.lights_at({"lights": [KEY]}, 0, cam)
        self.assertEqual([L["role"] for L in own], ["key"])
        many = lit.lights_at({"lights": [dict(KEY, name=str(i)) for i in range(12)]}, 0, cam)
        self.assertEqual(len(many), lit.MAX_LIGHTS)
        # a scene keyed for many cuts: the lights on at a frame get the places, wherever they are in the rig
        keyed = [dict(KEY, name=f"off {i}", intensity=0.0) for i in range(10)] + [dict(KEY, name="on"), dict(FILL, name="fill")]
        self.assertEqual([L["role"] for L in lit.lights_at({"lights": keyed}, 0, cam)], ["key", "fill"])
        # an ambient light that is off still makes the shadows black when no other ambient is on, and is dropped when one is
        self.assertEqual([(L["role"], L["intensity"]) for L in lit.lights_at({"lights": [dict(SHADOW, intensity=0.0), dict(SHADOW, intensity=0.0), KEY]}, 0, cam)],
                         [("ambient", 0.0), ("key", KEY["intensity"])])
        self.assertEqual([L["role"] for L in lit.lights_at({"lights": [dict(SHADOW, intensity=0.0), dict(SHADOW), KEY]}, 0, cam)], ["ambient", "key"])
        broken = lit.lights_at({"lights": [{"role": "key", "color": "#ffffff"}, {"role": "practical", "pos": [0, 1, 1], "color": "#ff0000"}]}, 0, cam)
        self.assertEqual([L["role"] for L in broken], ["practical"])   # a light with no direction or position is left out
        self.assertAlmostEqual(broken[0]["radius"], 3.0)

    def test_light_keys_blend_color_and_move(self):
        shot = {"lights": [{"role": "practical", "color": "#000000", "intensity": 1.0, "pos": [0, 2, 0],
                            "keys": [{"f": 0, "color": "#000000", "intensity": 0.0, "pos": [0, 2, 0]}, {"f": 10, "color": "#ff8000", "intensity": 2.0, "pos": [4, 2, 0]}]}]}
        mid = lit.lights_at(shot, 5)[0]
        self.assertAlmostEqual(mid["intensity"], 1.0)
        self.assertEqual(mid["pos"], [2.0, 2.0, 0.0])
        self.assertAlmostEqual(mid["rgb"][0], (128 / 255) ** 2, places=3)

    def test_what_is_lit_when(self):
        unlit, with_look, with_lights = {"id": "a"}, {"look": {"bloom": 0.1}}, {"lights": [KEY]}
        self.assertFalse(lit.is_lit(unlit))
        self.assertTrue(lit.is_lit(with_look) and lit.is_lit(with_lights))
        self.assertFalse(lit.is_lit(with_look, "plain"))                # the call says plain
        self.assertTrue(lit.is_lit(unlit, "lit"))                       # the call says lit
        self.assertFalse(lit.is_lit(with_look, None, "plain"))          # the studio's setting
        self.assertTrue(lit.is_lit(unlit, None, "lit"))
        self.assertTrue(lit.is_lit(with_look, "lit", "plain"))          # the call over the setting
        self.assertFalse(lit.is_lit(with_look, "plain", "lit"))
        self.assertTrue(lit.is_lit(with_look, "auto", "plain") and not lit.is_lit(unlit, "auto", "lit"))   # auto asks the shot
        self.assertFalse(lit.is_lit(unlit, "nonsense", "nonsense"))

    def test_a_cuts_look_goes_over_the_scenes_and_comes_back_out(self):
        scene_look = {"sky": ["#000000", "#102040"], "fog": {"near": 4.0, "far": 40.0}, "bloom": 0.2}
        over = lit.check_cut_look({"fog": None, "bloom": 0.9})
        self.assertEqual(over, {"bloom": 0.9, "fog": None})             # a null stays: no fog in this cut
        shown = lit.over_look(scene_look, over)
        self.assertEqual(shown, {"sky": scene_look["sky"], "bloom": 0.9})
        self.assertEqual(lit.diff_look(scene_look, shown), over)        # what a shot writes back is what the cut said
        self.assertIsNone(lit.diff_look(scene_look, scene_look))
        self.assertEqual(lit.over_look(scene_look, None), scene_look)
        with self.assertRaises(ValueError):
            lit.check_cut_look({"mist": 1})
        with self.assertRaises(ValueError):
            lit.check_cut_look({"bloom": 3})
        with self.assertRaises(ValueError):
            lit.check_cut_lights("bright")
        self.assertIsNone(lit.check_cut_lights([]))


# ---- the studio ------------------------------------------------------------------------------------------------------------------------
class StudioTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = server.build(Path(self.tmp.name) / "data", start_engine=False)
        self.s.update_settings({"require_previs": False}, "user")
        self.p = self.s.create_project("Film", width=320, height=180)
        self.shot = self.s.create_shot(self.p["id"], "Night", duration=48)
        self.sid = self.shot["id"]
        self.cast = self.s.add_cast(self.sid, self.s.create_asset("character", "Bob", "runner")["id"], pos=[0, 0, 0])

    def tearDown(self):
        self.s.engine.stop()
        self.tmp.cleanup()

    def test_a_shots_look_is_stored_merged_and_removed(self):
        s = self.s
        self.assertNotIn("look", s.shot(self.sid))
        s.update_shot(self.sid, {"look": {"sky": ["#0b1233", "#3A4A8C"], "bloom": 0.6}})
        self.assertEqual(s.shot(self.sid)["look"], {"sky": ["#0b1233", "#3a4a8c"], "bloom": 0.6})
        s.update_shot(self.sid, {"look": {"fog": {"color": "#27305a", "near": 6, "far": 40}}})
        self.assertEqual(set(s.shot(self.sid)["look"]), {"sky", "bloom", "fog"})
        s.update_shot(self.sid, {"look": {"bloom": None}})
        self.assertEqual(set(s.shot(self.sid)["look"]), {"sky", "fog"})
        s.update_shot(self.sid, {"look": None})
        self.assertNotIn("look", s.shot(self.sid))
        with self.assertRaises(StudioError):
            s.update_shot(self.sid, {"look": {"bloom": 7}})

    def test_blocks_take_color_emissive_and_opacity(self):
        s = self.s
        o = s.add_object(self.sid, "Sign", "box", [0, 2, -3], [2, 0.5, 0.1], color="#FF4FA3", emissive=1.0)
        self.assertEqual((o["color"], o["emissive"]), ("#ff4fa3", 1.0))
        self.assertNotIn("opacity", o)                                   # none stored when it is the default
        g = s.add_object(self.sid, "Window", "box", [0, 0, 0], [1, 1, 0.1], opacity=0.3)
        self.assertEqual(g["opacity"], 0.3)
        self.assertNotIn("emissive", g)
        s.update_object(self.sid, o["id"], {"color": "#00ff00", "emissive": 0.5, "opacity": 0.8})
        got = next(x for x in s.shot(self.sid)["objects"] if x["id"] == o["id"])
        self.assertEqual((got["color"], got["emissive"], got["opacity"]), ("#00ff00", 0.5, 0.8))
        s.update_object(self.sid, o["id"], {"emissive": None, "opacity": 1})
        got = next(x for x in s.shot(self.sid)["objects"] if x["id"] == o["id"])
        self.assertNotIn("emissive", got)
        self.assertNotIn("opacity", got)
        s.update_object(self.sid, o["id"], {"color": None})
        self.assertEqual(next(x for x in s.shot(self.sid)["objects"] if x["id"] == o["id"])["color"], lit.DEFAULT_BLOCK)
        for bad in ({"color": "pink"}, {"emissive": 1.5}, {"opacity": "glass"}):
            with self.assertRaises(StudioError, msg=bad):
                s.update_object(self.sid, o["id"], bad)
        with self.assertRaises(StudioError):
            s.add_object(self.sid, "Bad", "box", color="nope")

    def test_blocks_that_move_keep_their_colors(self):
        s = self.s
        o = s.add_object(self.sid, "Ball", "sphere", [0, 0, 0], [0.4, 0.4, 0.4], color="#ffcc00", emissive=0.7)
        s.set_object_key(self.sid, o["id"], 0, pos=[0, 0, 0])
        s.set_object_key(self.sid, o["id"], 24, pos=[2, 1, 0])
        shot = s.shot(self.sid)
        at = rig.object_at(shot, next(x for x in shot["objects"] if x["id"] == o["id"]), 12)
        self.assertEqual((at["color"], at["emissive"]), ("#ffcc00", 0.7))
        self.assertEqual(at["pos"], [1.0, 0.5, 0.0])                     # (halfway: the ease is a straight line only at its middle)

    def test_a_cast_member_has_a_palette(self):
        s = self.s
        s.update_cast(self.sid, self.cast["id"], {"palette": {"body": "#C8423B", "skin": "#e0a583"}})
        self.assertEqual(s.shot(self.sid)["cast"][0]["palette"], {"body": "#c8423b", "skin": "#e0a583"})
        s.update_cast(self.sid, self.cast["id"], {"palette": {"hair": "#101010", "skin": None}})
        self.assertEqual(s.shot(self.sid)["cast"][0]["palette"], {"body": "#c8423b", "hair": "#101010"})
        s.update_cast(self.sid, self.cast["id"], {"palette": None})
        self.assertNotIn("palette", s.shot(self.sid)["cast"][0])
        with self.assertRaises(StudioError):
            s.update_cast(self.sid, self.cast["id"], {"palette": {"body": "blue"}})
        with self.assertRaises(StudioError):
            s.update_cast(self.sid, self.cast["id"], {"palette": {"cape": "#000000"}})

    def test_a_scenes_look_is_shared_by_its_shots_and_edited_from_any_of_them(self):
        s = self.s
        sc = s.scene_from_shot(self.sid)
        cam_a = sc["cameras"][0]["id"]
        s.update_scene(sc["id"], {"look": {"sky": ["#000011", "#223355"], "bloom": 0.4}})
        self.assertEqual(s.shot(self.sid)["look"], {"sky": ["#000011", "#223355"], "bloom": 0.4})
        cam_b = s.add_camera(sc["id"], "Side")["id"]
        out = s.set_cuts(sc["id"], [{"camera_id": cam_a, "start": 0, "end": 24}, {"camera_id": cam_b, "start": 24, "end": 48}])
        second = out["shots"][1]
        self.assertEqual(s.shot(second)["look"], s.shot(self.sid)["look"])
        s.update_shot(second, {"look": {"fog": {"near": 3, "far": 30}}})   # from the other shot: the scene's, for all
        self.assertEqual(s.shot(self.sid)["look"]["fog"], {"near": 3.0, "far": 30.0})
        self.assertEqual(s.store.get("scenes", sc["id"])["look"]["bloom"], 0.4)
        # and a shot made a scene carries its look along
        shot2 = self.s.create_shot(self.p["id"], "Day", duration=12)["id"]
        s.update_shot(shot2, {"look": {"bloom": 0.3}})
        sc2 = s.scene_from_shot(shot2)
        self.assertEqual(sc2["look"], {"bloom": 0.3})

    def test_a_cut_may_have_a_look_and_lights_of_its_own(self):
        s = self.s
        sc = s.scene_from_shot(self.sid)
        cam = sc["cameras"][0]["id"]
        s.update_scene(sc["id"], {"look": {"sky": ["#000011", "#223355"], "fog": {"near": 3, "far": 30}, "bloom": 0.2}})
        s.update_shot(self.sid, {"lights": [KEY]})
        flash = {"name": "Flash", "role": "key", "color": "#ffffff", "intensity": 2.0, "dir": [0, 1, 0.2],
                 "keys": [{"f": 28, "intensity": 0.0}, {"f": 30, "intensity": 2.0}, {"f": 36, "intensity": 0.0}]}
        out = s.set_cuts(sc["id"], [{"camera_id": cam, "start": 0, "end": 24},
                                    {"camera_id": cam, "start": 24, "end": 48, "look": {"fog": None, "bloom": 0.9}, "lights": [flash]}])
        first, second = out["shots"]
        a, b = s.shot(first), s.shot(second)
        self.assertEqual(a["look"]["fog"], {"near": 3.0, "far": 30.0})   # the first cut: the scene's
        self.assertEqual([L["name"] for L in a["lights"]], ["Key"])
        self.assertNotIn("fog", b["look"])                               # the second: no fog, more glow, its own rig
        self.assertEqual((b["look"]["bloom"], b["look"]["sky"]), (0.9, ["#000011", "#223355"]))
        self.assertEqual([L["name"] for L in b["lights"]], ["Flash"])
        self.assertEqual([k["f"] for k in b["lights"][0]["keys"]], [4, 6, 12])    # (shot frames: the cut starts at scene frame 24)
        self.assertEqual(out["scene"]["cuts"][1]["look"], {"bloom": 0.9, "fog": None})
        # a cut that leaves them out keeps them; null takes them off
        out = s.set_cuts(sc["id"], [{"camera_id": cam, "start": 0, "end": 24}, {"camera_id": cam, "start": 24, "end": 48}])
        self.assertEqual(out["scene"]["cuts"][1]["look"], {"bloom": 0.9, "fog": None})
        self.assertEqual(out["scene"]["cuts"][1]["lights"][0]["name"], "Flash")
        out = s.set_cuts(sc["id"], [{"camera_id": cam, "start": 0, "end": 24}, {"camera_id": cam, "start": 24, "end": 48, "look": None, "lights": None}])
        self.assertNotIn("look", out["scene"]["cuts"][1])
        self.assertNotIn("lights", out["scene"]["cuts"][1])
        self.assertEqual(s.shot(second)["look"]["fog"], {"near": 3.0, "far": 30.0})
        # edits through a shot go to its cut when the cut has its own, to the scene when it has not
        s.set_cuts(sc["id"], [{"camera_id": cam, "start": 0, "end": 24}, {"camera_id": cam, "start": 24, "end": 48, "look": {"bloom": 0.9}, "lights": [flash]}])
        s.update_shot(second, {"look": {"bloom": 0.7}})
        self.assertEqual(s.store.get("scenes", sc["id"])["cuts"][1]["look"], {"bloom": 0.7})
        self.assertEqual(s.store.get("scenes", sc["id"])["look"]["bloom"], 0.2)
        s.update_shot(first, {"look": {"bloom": 0.3}})
        self.assertEqual(s.store.get("scenes", sc["id"])["look"]["bloom"], 0.3)
        self.assertEqual(s.shot(second)["look"]["bloom"], 0.7)
        with self.assertRaises(StudioError):
            s.set_cuts(sc["id"], [{"camera_id": cam, "start": 0, "end": 48, "look": {"bloom": 5}}])
        with self.assertRaises(StudioError):
            s.set_cuts(sc["id"], [{"camera_id": cam, "start": 0, "end": 48, "lights": "dark"}])

    def test_a_cuts_own_look_is_part_of_what_the_person_approves_for_that_cut(self):
        s = self.s
        sc = s.scene_from_shot(self.sid)
        cam = sc["cameras"][0]["id"]
        first, second = s.set_cuts(sc["id"], [{"camera_id": cam, "start": 0, "end": 24}, {"camera_id": cam, "start": 24, "end": 48}])["shots"]

        def lights_parts():
            scene = s.store.get("scenes", sc["id"])
            return [previs.parts(s.store.get("shots", i), scene)["lights"] for i in (first, second)]

        before = lights_parts()
        s.set_cuts(sc["id"], [{"camera_id": cam, "start": 0, "end": 24}, {"camera_id": cam, "start": 24, "end": 48, "look": {"bloom": 0.5}}])
        after = lights_parts()
        self.assertEqual(after[0], before[0])                            # the first cut is as it was
        self.assertNotEqual(after[1], before[1])                         # the second is another picture now
        s.set_cuts(sc["id"], [{"camera_id": cam, "start": 0, "end": 24}, {"camera_id": cam, "start": 24, "end": 48, "look": {"bloom": 0.5}, "lights": [KEY]}])
        self.assertNotEqual(lights_parts()[1], after[1])

    def test_the_setting_animatic_look_is_checked(self):
        self.assertEqual(self.s.settings()["animatic_look"], "auto")
        for mode in ("lit", "plain", "auto"):
            self.s.update_settings({"animatic_look": mode}, "user")
            self.assertEqual(self.s.settings()["animatic_look"], mode)
        with self.assertRaises(StudioError):
            self.s.update_settings({"animatic_look": "shiny"}, "user")

    def test_the_previs_fingerprint_is_what_it_was_until_a_look_or_a_palette_is_given(self):
        doc = {"cast": [{"id": "c1", "keys": [{"f": 0}]}], "objects": [], "lights": [KEY], "camera3d": {"keys": []}, "duration": 24, "fps": 24,
               "width": 320, "height": 180}
        base = previs.parts(doc)
        self.assertEqual(base["lights"], previs.digest([KEY]))          # a shot with neither keeps the digest it always had
        self.assertEqual(previs.parts({**doc, "lights": []})["lights"], previs.digest([]))
        with_look = previs.parts({**doc, "look": {"bloom": 0.5}})
        self.assertNotEqual(with_look["lights"], base["lights"])        # the mood is part of what the person approves
        self.assertEqual({k: v for k, v in with_look.items() if k != "lights"}, {k: v for k, v in base.items() if k != "lights"})
        doc["cast"][0]["palette"] = {"body": "#ff0000"}
        painted = previs.parts(doc)
        self.assertNotEqual(painted["lights"], base["lights"])          # the costume colours too, but they do not move the poses
        self.assertEqual(painted["poses"], base["poses"])
        doc["cast"][0]["palette"] = {"body": "#00ff00"}
        self.assertNotEqual(previs.parts(doc)["lights"], painted["lights"])
        self.assertNotEqual(previs.parts({**doc, "look": {"bloom": 0.5}})["lights"], previs.parts({**doc, "look": {"bloom": 0.6}})["lights"])


class ToolsTest(StudioCase):
    """The tools and routes that carry the look (extended, not new: the manual has a size to keep to)."""

    def setUp(self):
        s = self.studio
        p = s.create_project("Look", width=320, height=180)
        self.sid = s.create_shot(p["id"], "S", duration=24)["id"]
        self.cast = s.add_cast(self.sid, s.create_asset("character", "Bob", "runner")["id"], pos=[0, 0, 0])

    def test_the_tools_set_the_look_the_colors_and_the_palette(self):
        m = self.mcp
        m.data("shot_update", shot_id=self.sid, look={"sky": ["#102030", "#405060"], "fog": {"color": "#8090a0", "near": 5, "far": 50}, "bloom": 0.5})
        self.assertEqual(self.studio.shot(self.sid)["look"]["bloom"], 0.5)
        obj = m.data("object_add", shot_id=self.sid, name="Sign", color="#ff4fa3", emissive=1, opacity=0.9)
        self.assertEqual((obj["color"], obj["emissive"], obj["opacity"]), ("#ff4fa3", 1.0, 0.9))
        m.data("object_update", shot_id=self.sid, object_id=obj["id"], color="#00ffff", emissive=0.25)
        got = next(o for o in self.studio.shot(self.sid)["objects"] if o["id"] == obj["id"])
        self.assertEqual((got["color"], got["emissive"]), ("#00ffff", 0.25))
        m.data("cast_update", shot_id=self.sid, cast_id=self.cast["id"], palette={"body": "#2f7f9e", "accent": "#e8e3d0"})
        self.assertEqual(self.studio.shot(self.sid)["cast"][0]["palette"], {"body": "#2f7f9e", "accent": "#e8e3d0"})
        bad = m.call("shot_update", shot_id=self.sid, look={"bloom": 9})
        self.assertTrue(bad["isError"])
        self.assertIn("bloom", bad["content"][0]["text"])
        bad = m.call("cast_update", shot_id=self.sid, cast_id=self.cast["id"], palette={"body": "teal"})
        self.assertTrue(bad["isError"])
        self.assertIn("palette.body", bad["content"][0]["text"])

    def test_the_tools_say_it_in_their_schemas(self):
        tools = {t["name"]: t for t in self.mcp.rpc("tools/list")["result"]["tools"]}
        self.assertIn("look", tools["shot_update"]["inputSchema"]["properties"])
        self.assertIn("palette", tools["cast_update"]["inputSchema"]["properties"])
        for name in ("object_add", "object_update"):
            props = tools[name]["inputSchema"]["properties"]
            self.assertTrue({"color", "emissive", "opacity"} <= set(props), name)
        self.assertIn("look", tools["scene_cuts"]["description"])
        self.assertLess(len(json.dumps(list(tools.values()))), 60_000)

    def test_a_frame_is_lit_or_plain_as_the_call_and_the_setting_say(self):
        s = self.studio
        s.update_shot(self.sid, {"look": {"sky": ["#ff0000", "#ff0000"]}})
        get = lambda q: np.asarray(Image.open(urllib.request.urlopen(f"{self.url}/api/shots/{self.sid}/frame.png?f=0&mode=animatic&w=160{q}")).convert("RGB"))  # noqa: E731
        auto, plain, lit_ = get(""), get("&look=plain"), get("&look=lit")
        self.assertTrue((auto == lit_).all())                            # a shot with a look is lit unless it is told plain
        self.assertFalse((auto == plain).all())
        self.assertGreater(auto[2, 80, 0], 200)                          # the red sky at the top of the picture
        s.update_settings({"animatic_look": "plain"}, "user")
        self.addCleanup(s.update_settings, {"animatic_look": "auto"}, "user")
        self.assertTrue((get("") == plain).all())                        # the setting
        self.assertTrue((get("&look=lit") == lit_).all())                # the call over the setting
        with self.assertRaises(urllib.error.HTTPError):
            get("&look=shiny")


# ---- the pictures ----------------------------------------------------------------------------------------------------------------------
class RenderTest(unittest.TestCase):
    """Each ingredient of the lit picture changes the pixels it should, and no others (bloom, fog and the sky are off unless a test is about them)."""

    def test_the_picture_is_rgba_the_size_asked_and_opaque_with_its_scene(self):
        img = draw(stage())
        self.assertEqual((img.size, img.mode), ((320, 180), "RGBA"))
        self.assertEqual(np.asarray(img)[..., 3].min(), 255)
        part = draw(stage(), scene=False)                                # the characters alone: transparency elsewhere
        a = np.asarray(part)[..., 3]
        self.assertEqual(a[0, 0], 0)
        self.assertGreater(a.max(), 200)
        self.assertLess((a > 0).mean(), 0.2)
        with self.assertRaises(ValueError):
            lit_render.render(stage(), 0, (4, 4))

    def test_a_palette_colors_the_character_and_only_the_character(self):
        shot = stage()
        a = draw(shot)
        shot2 = stage(cast=[person(0, "Mara", 0, 0, 0, {**RED, "body": "#2040e0"})])
        b = draw(shot2)
        m = moved(a, b)
        self.assertGreater(m.sum(), 200)
        self.assertTrue(inside(m, figure_box(shot, 0, 2)))
        # blue in the body color makes the coat bluer: the middle of the torso
        x0, y0, x1, y1 = figure_box(shot, 0)
        torso = (slice(y0 + (y1 - y0) // 3, y0 + (y1 - y0) // 2), slice(x0 + (x1 - x0) // 2 - 2, x0 + (x1 - x0) // 2 + 3))
        self.assertGreater(rgb(b)[torso][..., 2].mean(), rgb(a)[torso][..., 2].mean() + 20)
        self.assertGreater(rgb(a)[torso][..., 0].mean(), rgb(b)[torso][..., 0].mean() + 20)
        # skin and hair are their own colors: changing them leaves the coat alone
        c = draw(stage(cast=[person(0, "Mara", 0, 0, 0, {**RED, "skin": "#40ff40", "hair": "#ffffff"})]))
        mc = moved(a, c)
        self.assertTrue(mc.any())
        self.assertFalse(mc[torso].any())
        # the accent is on the neck and the shoes, and only there
        d = draw(stage(cast=[person(0, "Mara", 0, 0, 0, {**RED, "accent": "#00ffff"})]))
        md = moved(a, d)
        self.assertTrue(md.any())
        self.assertFalse(md[torso].any())
        self.assertLess(md.sum(), 0.5 * m.sum())

    def test_characters_without_palettes_are_told_apart(self):
        shot = stage(cast=[person(0, "A", -1, 0, 0), person(1, "B", 1, 0, 0)])
        img = rgb(draw(shot))
        coat = []
        for i in (0, 1):
            x0, y0, x1, y1 = figure_box(shot, i)
            cx, cy = (x0 + x1) // 2, y0 + int(0.38 * (y1 - y0))
            coat.append(img[cy - 1:cy + 2, cx - 1:cx + 2].reshape(-1, 3).mean(axis=0))
        self.assertGreater(np.abs(coat[0] - coat[1]).max(), 25)          # two coats of two colors

    def test_a_blocks_color_changes_that_block_alone(self):
        shot = stage()
        a = draw(shot)
        shot2 = stage(objects=[{**shot["objects"][0], "color": "#2040d0"}, *shot["objects"][1:]])
        m = moved(a, draw(shot2))
        self.assertGreater(m.sum(), 300)
        self.assertTrue(inside(m, box_of(shot, shot["objects"][0], 2)))
        x0, y0, x1, y1 = box_of(shot, shot["objects"][0])
        mid = ((y0 + y1) // 2, (x0 + x1) // 2)
        self.assertGreater(rgb(a)[mid][0], rgb(a)[mid][2] + 40)          # red before
        self.assertGreater(rgb(draw(shot2))[mid][2], rgb(draw(shot2))[mid][0] + 40)   # blue after

    def test_a_block_is_two_tones_a_face_in_the_light_and_a_face_in_shadow(self):
        shot = stage(lights=[dict(KEY, dir=[-1, 0.3, -0.2], intensity=1.0), dict(SHADOW, intensity=0.3)])
        img = rgb(draw(shot))
        x0, y0, x1, y1 = box_of(shot, shot["objects"][1])                # the right crate: the key comes from the left, so its left face is lit, its front in shadow
        y = (y0 + y1) // 2
        row = img[y, x0 + 2:x1 - 2]
        self.assertLessEqual(len({tuple(c) for c in row.tolist()}), 4)   # flat faces, not a gradient: a face is one color
        self.assertGreater(np.abs(row.max(axis=0) - row.min(axis=0)).max(), 40)

    def test_the_lights_color_the_scene_and_color_temperature_tells_it(self):
        warm = draw(stage(lights=[dict(KEY, color="#ffb060", intensity=1.2), dict(SHADOW, color="#202020", intensity=0.3)]))
        cold = draw(stage(lights=[dict(KEY, color="#6090ff", intensity=1.2), dict(SHADOW, color="#202020", intensity=0.3)]))
        m = moved(warm, cold, 6)
        self.assertGreater(m.mean(), 0.1)
        lower = (slice(100, 180), slice(0, 320))                          # the floor and the crates, not the sky
        redness = lambda img: (rgb(img)[lower][..., 0] - rgb(img)[lower][..., 2]).mean()  # noqa: E731
        self.assertGreater(redness(warm) - redness(cold), 40)             # the warm picture is the redder one, by a good deal
        self.assertGreater(redness(warm), 0)
        self.assertLess(redness(cold), 0)

    def test_a_light_from_the_other_side_lights_the_other_faces(self):
        left = draw(stage(lights=[dict(KEY, dir=[-1, 0.3, -0.2], intensity=1.0), dict(SHADOW, intensity=0.2)]))
        right = draw(stage(lights=[dict(KEY, dir=[1, 0.3, -0.2], intensity=1.0), dict(SHADOW, intensity=0.2)]))
        shot = stage()
        x0, y0, x1, y1 = box_of(shot, shot["objects"][1])                # (the camera is left of this crate: it sees its left face, its front and its top)
        y = (y0 + y1) // 2
        self.assertGreater(rgb(left)[y, x0 + 4].sum(), rgb(right)[y, x0 + 4].sum() + 80)    # the crate's left face is lit by the left light only
        top = y0 + 2
        self.assertGreater(rgb(left)[top, (x0 + x1) // 2].sum(), 100)       # (both lights come from above: the top is lit by either)
        self.assertGreater(rgb(right)[top, (x0 + x1) // 2].sum(), 100)

    def test_ambient_is_the_color_of_the_shadows(self):
        base = [dict(KEY, dir=[-1, 0.3, -0.2], intensity=0.8)]
        dark = draw(stage(lights=base + [dict(SHADOW, color="#000000", intensity=0.1)]))
        blue = draw(stage(lights=base + [dict(SHADOW, color="#0000ff", intensity=1.0)]))
        shot = stage()
        x0, y0, x1, y1 = box_of(shot, shot["objects"][1])
        y = (y0 + y1) // 2
        self.assertGreater(rgb(blue)[y, x1 - 4][2], rgb(dark)[y, x1 - 4][2] + 40)    # the shadow side of the crate (its front) takes the ambient
        self.assertGreater(rgb(blue)[y, x1 - 4][2], rgb(blue)[y, x1 - 4][0] + 40)    # in its color: blue
        self.assertLess(abs(int(rgb(blue)[y, x0 + 4][0]) - int(rgb(dark)[y, x0 + 4][0])), 30)   # the lit side is the key's, red or not

    def test_a_practical_light_lights_what_is_near_it_by_position(self):
        grey = [{**o, "color": "#a0a0a0"} for o in stage()["objects"][:2]]   # (two crates of one color: what a lamp gives each is then down to where it is)
        shot = stage(objects=grey, lights=[dict(SHADOW, intensity=0.3), {"name": "Lamp", "role": "practical", "color": "#ffa030", "intensity": 1.5, "pos": [3.6, 1.0, 0.8]}])
        near, far = shot["objects"][1], shot["objects"][0]               # the right crate is by the lamp, the left one is 6 m from it
        with_lamp, without = draw(shot), draw({**shot, "lights": [shot["lights"][0]]})
        gain = lambda img, o: (rgb(img) - rgb(without))[box_of(shot, o)[1]:box_of(shot, o)[3], box_of(shot, o)[0]:box_of(shot, o)[2]].reshape(-1, 3).mean(axis=0)  # noqa: E731
        d_near, d_far = gain(with_lamp, near), gain(with_lamp, far)
        self.assertGreater(d_near.sum(), 20)                              # it lights what it is by ...
        self.assertGreater(d_near.sum(), 1.4 * d_far.sum())               # ... more than what is far from it (the light fades gently)
        self.assertGreater(d_near[0], d_near[2] + 10)                     # and it is warm where it lights
        # it is a position, not a direction: moved to the other crate it lights that one instead
        moved_lamp = draw({**shot, "lights": [shot["lights"][0], {**shot["lights"][1], "pos": [-3.6, 1.0, 0.8]}]})
        self.assertGreater(gain(moved_lamp, far).sum(), 1.4 * gain(moved_lamp, near).sum())

    def test_a_rim_light_edges_the_characters_and_round_blocks_alone(self):
        base = [dict(KEY), dict(FILL), dict(SHADOW)]
        shot = stage(lights=base)
        rim = {"name": "Rim", "role": "rim", "color": "#ffd080", "intensity": 1.5, "dir": [0.4, 0.5, -0.8]}
        a, b = draw(shot), draw(stage(lights=base + [rim]))
        m = moved(a, b, 3)
        self.assertTrue(m.any())
        self.assertTrue(inside(m, figure_box(shot, 0, 2)))               # the boxes have no rim: nothing of them changes
        # a thin band: it lights the edge of the figure and leaves its middle alone
        x0, y0, x1, y1 = figure_box(shot, 0)
        self.assertLess(m.sum(), 0.35 * (x1 - x0) * (y1 - y0))
        sphere = block(5, "Ball", "sphere", [-1.0, 0.0, 2.0], [0.8, 0.8, 0.8], "#808080")
        c = draw(stage(lights=base, objects=[sphere]))
        d = draw(stage(lights=base + [rim], objects=[sphere]))
        self.assertTrue(moved(c, d, 3).any())                             # a round block is edged like a character

    def test_emissive_blocks_are_unlit_and_at_full_color(self):
        sign = block(3, "Sign", "box", [2.6, 2.6, -2.0], [1.4, 0.8, 0.1], "#33ccff", emissive=1.0)
        shot = stage(objects=[sign], look={"sky": ["#103060", "#4068a8"], "bloom": 0})
        x0, y0, x1, y1 = box_of(shot, sign)
        mid = ((y0 + y1) // 2, (x0 + x1) // 2)
        a = rgb(draw(shot))[mid]
        self.assertTrue(all(abs(int(a[i]) - v) <= 3 for i, v in enumerate((0x33, 0xcc, 0xff))), a)
        dark = rgb(draw({**shot, "lights": [dict(SHADOW, color="#000000", intensity=0.05)]}))[mid]    # in the dark it is as bright
        self.assertEqual(a.tolist(), dark.tolist())
        # the same block not glowing is shaded: it goes dark in the dark
        plain_sign = {**sign, "emissive": 0.0}
        unlit = rgb(draw({**shot, "objects": [plain_sign], "lights": [dict(SHADOW, color="#000000", intensity=0.05)]}))[mid]
        self.assertLess(unlit.sum(), a.sum() - 150)
        # half glowing is in between
        half = rgb(draw({**shot, "objects": [{**sign, "emissive": 0.5}], "lights": [dict(SHADOW, color="#000000", intensity=0.05)]}))[mid]
        self.assertTrue(unlit.sum() < half.sum() < a.sum())

    def test_an_emissive_block_lights_nothing_by_itself_but_glows(self):
        sign = block(3, "Sign", "box", [2.6, 2.6, -2.0], [1.4, 0.8, 0.1], "#ffffff", emissive=1.0)
        shot = stage(objects=[sign], cast=[], lights=[dict(SHADOW)])      # (nothing else in the picture is bright)
        sx0, sy0, sx1, sy1 = box_of(shot, sign)
        off = draw({**shot, "look": {"sky": ["#000000", "#000000"], "bloom": 0}})
        on = draw({**shot, "look": {"sky": ["#000000", "#000000"], "bloom": 1.0}})
        m = moved(off, on, 3)
        self.assertGreater(m.sum(), 400)
        ring = (slice(max(0, sy0 - 12), sy1 + 12), slice(max(0, sx0 - 12), min(320, sx1 + 12)))   # what glows reaches a little way out
        self.assertGreater(rgb(on)[ring].sum(), rgb(off)[ring].sum() + 2000)
        self.assertTrue(inside(m, (sx0 - 60, sy0 - 60, sx1 + 60, sy1 + 60)))   # and not across the picture
        self.assertFalse(m[:, :20].any())

    def test_bloom_is_graded_and_needs_something_bright(self):
        sign = block(3, "Sign", "box", [2.6, 2.6, -2.0], [1.4, 0.8, 0.1], "#ffffff", emissive=1.0)
        shot = stage(objects=[sign], look={"sky": ["#000000", "#000000"]})
        ring = [rgb(draw({**shot, "look": {**shot["look"], "bloom": k}}))[40:90, 220:320].sum() for k in (0, 0.5, 1.0)]
        self.assertTrue(ring[0] < ring[1] < ring[2])
        dim = block(3, "Sign", "box", [2.6, 2.6, -2.0], [1.4, 0.8, 0.1], "#303030")
        dull = dict(lights=[dict(SHADOW)], cast=[], objects=[dim])
        a = draw(stage(look={"sky": ["#000000", "#000000"], "bloom": 0}, **dull))
        b = draw(stage(look={"sky": ["#000000", "#000000"], "bloom": 1.0}, **dull))
        self.assertEqual(moved(a, b, 1).sum(), 0)                         # nothing bright: nothing to glow

    def test_a_very_bright_surface_glows_too(self):
        hot = block(3, "Hot", "box", [2.6, 2.6, -2.0], [1.4, 0.8, 0.1], "#ffffff")
        lights_ = [dict(KEY, color="#ffffff", intensity=1.0, dir=[0, 0.1, 1]), dict(SHADOW, color="#ffffff", intensity=1.0)]
        a = draw(stage(objects=[hot], lights=lights_, look={"sky": ["#000000", "#000000"], "bloom": 0}))
        b = draw(stage(objects=[hot], lights=lights_, look={"sky": ["#000000", "#000000"], "bloom": 1.0}))
        self.assertGreater(moved(a, b, 3).sum(), 100)

    def test_fog_pulls_the_far_toward_its_color_and_leaves_the_near(self):
        shot = stage(look={"sky": ["#103060", "#4068a8"]})
        fogged = stage(look={"sky": ["#103060", "#4068a8"], "fog": {"color": "#ff00ff", "near": 3, "far": 20}})
        a, b = draw(shot), draw(fogged)
        far = shot["objects"][2]                                          # 37 m away: all fog
        fx0, fy0, fx1, fy1 = box_of(shot, far)
        px = (fy0 + (fy1 - fy0) // 2 + 6, fx0 + 4)
        self.assertTrue(all(abs(int(c) - v) <= 3 for c, v in zip(rgb(b)[px], (255, 0, 255))), rgb(b)[px])
        self.assertGreater(abs(rgb(a)[px] - rgb(b)[px]).max(), 100)
        near = shot["objects"][0]                                         # 7.5 m away: part way
        nx0, ny0, nx1, ny1 = box_of(shot, near)
        npx = ((ny0 + ny1) // 2, (nx0 + nx1) // 2)
        d_near = rgb(b)[npx] - rgb(a)[npx]
        self.assertGreater(d_near[2], 5)                                  # toward magenta (more blue) ...
        self.assertLess(rgb(b)[npx][1], rgb(a)[npx][1] + 1)               # (and no more green)
        self.assertGreater(rgb(b)[npx][0], 60)                            # ... but not all of the way: still the red crate
        self.assertLess(rgb(b)[npx][2], 200)
        # nearer than the fog's near distance nothing changes
        close = stage(look={"fog": {"color": "#ff00ff", "near": 12, "far": 30}, "sky": ["#103060", "#4068a8"]})
        self.assertLess(abs(rgb(draw(close))[npx] - rgb(a)[npx]).max(), 2)
        self.assertGreater(abs(rgb(draw(close))[px] - rgb(a)[px]).max(), 100)     # and the far wall is still in it

    def test_the_floor_hazes_into_the_horizon_color_without_fog_and_into_the_fog_with_it(self):
        shot = stage(objects=[], cast=[], look={"sky": ["#000000", "#0000ff"]})
        a = rgb(draw(shot))
        horizon = int(rig.project(rig.camera_at(shot, 0), [0, 1.5, -1000], 320, 180)[1])   # (the row of the horizon)
        near_floor, far_floor = a[175, 160], a[horizon + 2, 160]
        self.assertGreater(far_floor[2], near_floor[2] + 60)              # the far floor is hazed into the horizon's blue
        self.assertGreater(far_floor[2], 220)
        fogged = rgb(draw({**shot, "look": {**shot["look"], "fog": {"color": "#ff0000", "near": 2, "far": 30}}}))
        self.assertGreater(fogged[horizon + 2, 160][0], 220)              # with a fog it is the fog's color
        self.assertLess(fogged[horizon + 2, 160][2], 40)
        self.assertLess(fogged[175, 160][0], 120)                         # and the floor at your feet is not

    def test_the_sky_is_a_gradient_from_the_horizon_to_the_top(self):
        shot = stage(objects=[], cast=[], look={"sky": ["#ff0000", "#00ff00"]})
        col = rgb(draw(shot))[:, 160]
        top, low = col[0], col[62]                                        # (the horizon is at row 72)
        self.assertGreater(top[0], low[0] + 50)                           # redder at the top ...
        self.assertGreater(low[1], top[1] + 30)                           # ... greening toward the horizon
        self.assertTrue(all(col[i][0] >= col[i + 1][0] - 1 for i in range(60)))   # smoothly, never back
        flat = rgb(draw(stage(objects=[], cast=[], look={"sky": ["#ff0000", "#ff0000"]})))[0, 160]
        self.assertTrue(all(abs(int(c) - v) <= 2 for c, v in zip(flat, (255, 0, 0))), flat)    # (the sky is not lit)

    def test_glass_shows_what_is_behind_it(self):
        crate = block(0, "Crate", "box", [0, 0, -2.5], [1.6, 1.6, 1.0], "#ff2020")
        pane = block(1, "Pane", "box", [0, 0, 1.0], [2.2, 2.0, 0.05], "#2020ff", opacity=0.4)
        shot = stage(cast=[], objects=[crate, pane])
        x0, y0, x1, y1 = box_of(shot, crate)
        mid = ((y0 + y1) // 2, (x0 + x1) // 2)
        behind = rgb(draw({**shot, "objects": [crate]}))[mid]
        through = rgb(draw(shot))[mid]
        solid = rgb(draw({**shot, "objects": [crate, {**pane, "opacity": 1.0}]}))[mid]
        self.assertGreater(through[0], 60)                                # the red crate is still seen through it
        self.assertGreater(through[2], behind[2] + 20)                    # tinted blue by the pane
        self.assertLess(through[0], behind[0])
        self.assertGreater(solid[2], through[2])                          # a solid pane hides it
        self.assertLess(solid[0], 40)

    def test_a_block_in_front_hides_a_character_and_the_stand_in_keeps_that(self):
        shot = stage()
        wall = block(7, "Wall", "box", [0, 0, 3.0], [2.0, 1.2, 0.3], "#606060")   # in front of her, to the height of her hips
        both = draw({**shot, "objects": shot["objects"] + [wall]})
        alone = np.asarray(draw({**shot, "objects": shot["objects"] + [wall]}, scene=False))[..., 3].astype(int)
        none = np.asarray(draw(shot, scene=False))[..., 3].astype(int)
        fb = figure_box(shot, 0)
        self.assertLess(alone.sum(), 0.75 * none.sum())                   # the wall hides the lower part of her ...
        self.assertGreater(alone.sum(), 0.3 * none.sum())                 # ... and not the rest
        self.assertGreater(alone[fb[1]:fb[1] + 20].sum(), 0.8 * none[fb[1]:fb[1] + 20].sum())
        self.assertEqual(alone[fb[3] - 8:fb[3]].sum(), 0)                  # her feet are behind it (and it is not itself drawn: it is a stand-in)
        self.assertEqual(np.asarray(both)[..., 3].min(), 255)

    def test_what_a_character_holds_is_drawn_with_the_stand_in(self):
        cup = block(9, "Cup", "cylinder", [0.4, 0.9, 0.2], [0.3, 0.4, 0.3], "#ffd040", holds=[{"cast_id": "c0", "joint": "r_wrist", "from": 0, "to": None, "offset": [0, -0.1, 0.1]}])
        crate = block(8, "Crate", "box", [1.0, 0, -1.0], [0.5, 0.5, 0.5], "#ff0000")
        shot = stage(objects=[cup, crate])
        held = np.asarray(draw(shot, scene=False))[..., 3].astype(int)
        free = np.asarray(draw(stage(objects=[crate]), scene=False))[..., 3].astype(int)
        self.assertGreater(held.sum(), free.sum() + 100)                  # the cup in her hand is drawn with her; the crate she does not hold is not
        self.assertEqual(draw(shot, scene=False, cast_ids=[]).getbbox(), None)   # (without her, nothing of hers is drawn)

    def test_a_mouth_and_a_blink_are_drawn(self):
        shot = stage(480, 270, cast=[person(0, "Mara", 0, 3.5, 0, RED)])
        a, b = draw(shot, mouths={"c0": "wide"}), draw(shot, mouths={})
        c = draw(shot, eyes={"c0": "blink"})
        self.assertTrue(moved(a, b, 3).any())
        self.assertTrue(moved(b, c, 3).any())
        head = figure_box(shot, 0)
        self.assertTrue(inside(moved(a, b, 3), (head[0], head[1], head[2], head[1] + (head[3] - head[1]) // 4)))   # in the head
        self.assertTrue(inside(moved(b, c, 3), (head[0], head[1], head[2], head[1] + (head[3] - head[1]) // 4)))

    def test_the_picture_is_the_same_on_one_thread_and_on_several(self):
        shot = night(160, 90)                                              # (every ingredient: figures, glass, glow, fog, a held block)
        for scene in (True, False):
            several = np.asarray(draw(shot, scene=scene))
            with unittest.mock.patch.object(lit_render, "THREADS", False):
                one = np.asarray(draw(shot, scene=scene))
            self.assertTrue((several == one).all(), scene)
        # and renders on several threads at once do not trouble one another
        want = np.asarray(draw(shot))
        with concurrent.futures.ThreadPoolExecutor(4) as ex:
            got = list(ex.map(lambda _: np.asarray(draw(shot)), range(6)))
        self.assertTrue(all((g == want).all() for g in got))

    def test_a_character_is_outlined_on_the_inside_of_its_silhouette(self):
        shot = stage(cast=[person(0, "Mara", 0, 2.5, 0, {**RED, "body": "#e8e8e8"})])
        with_line = rgb(draw(shot))
        with unittest.mock.patch.object(lit_render, "OUTLINE", 0.0):
            without = rgb(draw(shot))
        m = np.abs(with_line - without).max(axis=2) > 2
        self.assertGreater(m.sum(), 80)
        self.assertTrue(inside(m, figure_box(shot, 0, 2)))
        self.assertLess(with_line[m].sum(), without[m].sum())             # a darker line just inside the silhouette, and nowhere else
        x0, y0, x1, y1 = figure_box(shot, 0)
        self.assertFalse(m[y0 + (y1 - y0) // 3:y0 + (y1 - y0) // 2, x0 + (x1 - x0) // 2].any())   # (not across the middle of the torso)

    def test_a_camera_looking_up_sees_the_sky_not_the_floor(self):
        shot = stage(objects=[], cast=[], camera3d={"keys": [{"f": 0, "pos": [0, 1.5, 7], "target": [0, 6.0, 0], "fov": 40, "ease": "linear"}]},
                     look={"sky": ["#ff0000", "#00ff00"]})
        a = rgb(draw(shot))
        self.assertGreater(a[0, 160, 0], 240)                            # the top of the sky, at the top of the picture
        self.assertGreater(a[-1, 160, 1], a[0, 160, 1] + 50)             # sky all the way down (no floor in the picture), greening to the horizon
        self.assertLess(a[-1, 160, 0], a[0, 160, 0] - 60)
        under = stage(objects=[], cast=[], camera3d={"keys": [{"f": 0, "pos": [0, -1.0, 7], "target": [0, -2, 0], "fov": 40, "ease": "linear"}]})
        self.assertEqual(draw(under).size, (320, 180))                   # (below the floor: no floor is drawn, and nothing breaks)

    def test_the_default_rig_lights_a_shot_with_a_look_and_no_lights(self):
        shot = stage(lights=[])
        img = rgb(draw(shot))
        self.assertGreater(img.mean(), 25)
        warm = rgb(draw({**shot, "lights": [dict(KEY, intensity=0.0), dict(SHADOW, intensity=0.0)]}))
        self.assertNotEqual(img.tolist(), warm.tolist())


class DefaultsTest(unittest.TestCase):
    """A shot with no look and no lights is drawn as it always was; lit is the default only for a shot that has them."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = server.build(Path(self.tmp.name) / "data", start_engine=False)
        self.store = self.s.store

    def tearDown(self):
        self.s.engine.stop()
        self.tmp.cleanup()

    def shot(self, **over):
        bg = model.new_layer("background", "Background", step=0)
        cels = [model.new_layer("cel", f"M{i}", cast_id=f"c{i}", fit="cover") for i in range(2)]
        shot = stage(layers=[bg, *cels], cast=[person(0, "A", -1, 0, 0, RED), person(1, "B", 1, 0, 0)], objects=[stage()["objects"][0]])
        shot.pop("look"), shot.pop("lights")
        shot.update(over)
        return shot

    def frame(self, shot, **kw):
        return np.asarray(compose.render_frame(self.store, shot, 0, "animatic", **kw))

    def test_no_look_and_no_lights_is_the_grey_guide(self):
        shot = self.shot()
        self.assertIsNone(compose.lit_plan(self.store, shot, 0))
        plain = self.frame(shot, look="plain")
        self.assertTrue((self.frame(shot) == plain).all())
        self.assertTrue((self.frame(shot, look="auto") == plain).all())
        self.assertFalse((self.frame(shot, look="lit") == plain).all())
        # block colors alone do not make a shot lit
        self.assertIsNone(compose.lit_plan(self.store, self.shot(objects=[block(0, "x", "box", [0, 0, 0], [1, 1, 1], "#ff0000", emissive=1.0)]), 0))
        # and the grey guide is what guide.py draws, in the layers the compositor stacks
        want = np.asarray(guide_plain(shot, self.store))
        self.assertLess(np.abs(plain.astype(int) - want.astype(int)).max(), 2)

    def test_a_look_or_lights_make_the_animatic_lit_by_default(self):
        for over in ({"look": {"bloom": 0.3}}, {"lights": [KEY]}):
            shot = self.shot(**over)
            self.assertIsNotNone(compose.lit_plan(self.store, shot, 0))
            lit_ = self.frame(shot)
            self.assertTrue((lit_ == self.frame(shot, look="lit")).all())
            self.assertFalse((lit_ == self.frame(shot, look="plain")).all())
        # the final picture never holds stand-ins: lit or not, it is black here
        shot = self.shot(look={"bloom": 0.3})
        self.assertEqual(np.asarray(compose.render_frame(self.store, shot, 0, "final")).max(), 0)

    def test_the_studio_setting_chooses_and_the_call_overrides(self):
        lit_shot, plain_shot = self.shot(look={"sky": ["#ff0000", "#ff0000"]}), self.shot()
        base_lit, base_plain = self.frame(lit_shot), self.frame(plain_shot)
        self.s.update_settings({"animatic_look": "plain"}, "user")
        self.assertTrue((self.frame(lit_shot) == self.frame(lit_shot, look="plain")).all())
        self.assertTrue((self.frame(lit_shot, look="lit") == base_lit).all())
        self.s.update_settings({"animatic_look": "lit"}, "user")
        self.assertTrue((self.frame(plain_shot) == self.frame(plain_shot, look="lit")).all())
        self.assertFalse((self.frame(plain_shot) == base_plain).all())
        self.assertTrue((self.frame(plain_shot, look="plain") == base_plain).all())
        self.s.update_settings({"animatic_look": "auto"}, "user")
        self.assertTrue((self.frame(plain_shot) == base_plain).all())

    def test_the_lit_picture_has_the_characters_in_it_when_it_can_and_as_layers_when_it_must(self):
        shot = self.shot(look={"sky": ["#103060", "#4068a8"]})
        plan = compose.lit_plan(self.store, shot, 0)
        self.assertEqual((plan["standing"], plan["unified"]), ({"c0", "c1"}, True))
        # unified: the layout picture is the whole scene, the characters' layers stand in for nothing
        layers = {l["cast_id"]: l for l in shot["layers"] if l["kind"] == "cel"}
        self.assertIsNone(compose._source(self.store, shot, layers["c0"], 0, "animatic", 1.0, {}, lit=plan))
        self.assertIsNotNone(compose._source(self.store, shot, next(l for l in shot["layers"] if l["kind"] == "background"), 0, "animatic", 1.0, {}, lit=plan))
        # a character whose layer is moved is a lit layer of its own, and the layout holds no character
        moved_shot = self.shot(look={"bloom": 0.2})
        next(l for l in moved_shot["layers"] if l.get("cast_id") == "c1")["transform"]["base"]["x"] = 30
        plan = compose.lit_plan(self.store, moved_shot, 0)
        self.assertEqual((plan["standing"], plan["unified"]), ({"c0", "c1"}, False))
        src = compose._source(self.store, moved_shot, next(l for l in moved_shot["layers"] if l.get("cast_id") == "c1"), 0, "animatic", 1.0, {}, lit=plan)
        self.assertIsNotNone(src)
        self.assertGreater(np.asarray(src[0])[..., 3].max(), 0)
        # the same whole picture, whichever way it is put together: the characters are where they are
        a, b = self.frame(self.shot(look={"bloom": 0.2})), self.frame(moved_shot)
        self.assertTrue(moved(Image.fromarray(a), Image.fromarray(b), 6).any())

    def test_the_cases_of_the_plan(self):
        for name, shot, drawn, standing, unified in plan_cases(self.store):
            plan = compose.lit_plan(self.store, shot, plan_frame(name))
            self.assertEqual((sorted(plan["standing"]), plan["unified"]), (standing, unified), name)


def guide_plain(shot, store):
    """What the grey animatic is made of: the layout guide, then the mannequins over it."""
    from animator import guide

    size = (shot["width"], shot["height"])
    base = guide.render_layout(shot, 0, size).convert("RGBA")
    over = guide.render_mannequins(shot, 0, size, None)
    base.alpha_composite(over)
    return base.convert("RGB")


def plan_frame(name):
    return 20 if name in ("stale", "held") else 0


def plan_cases(store):
    """[(name, shot, {layer id: [frames drawn]}, standing cast ids, unified)]: the layers of a shot and what the plan makes of them (compose.lit_plan)."""
    out = []

    def make(name, edit=None, drawn=None, walk=False):
        bg = model.new_layer("background", "Background", step=0)
        cels = [model.new_layer("cel", f"M{i}", cast_id=f"c{i}", fit="cover") for i in range(2)]
        cast = [person(0, "A", -1, 0, 0), person(1, "B", 1, 0, 0)]
        if walk:
            cast[0]["keys"].append({"f": 24, "root": {"pos": [3, 0, 0], "yaw": 0}, "joints": STAND, "ease": "linear"})
        shot = {"id": f"plan_{name}", "width": 320, "height": 180, "duration": 48, "fps": 24, "cast": cast, "objects": [], "layers": [bg, *cels],
                "camera3d": {"keys": [{"f": 0, "pos": [0, 1.5, 7], "target": [0, 1.0, 0], "fov": 40, "ease": "linear"}]}, "look": {"bloom": 0.1}}
        for i, l in enumerate(cels):
            cast[i]["layer_id"] = l["id"]
        if edit:
            edit(shot, bg, cels)
        frames = {}
        for ci, fr in (drawn or {}).items():
            for f in fr:
                blob = store.put_blob_image(Image.new("RGBA", (8, 8), (255, 0, 0, 255)))
                store.put("drawings", {"id": f"d_{name}_{ci}_{f}", "shot_id": shot["id"], "layer_id": cels[ci]["id"], "frame": f, "status": "approved",
                                       "blob": blob, "placement": [0, 0, 320, 180]})
            frames[cels[ci]["id"]] = list(fr)
        out.append((name, shot, frames))

    make("all standing")
    make("moved", lambda s, bg, cels: cels[1]["transform"]["base"].update(x=40))
    make("faded", lambda s, bg, cels: cels[0].update(opacity=0.5))
    make("keyed opacity", lambda s, bg, cels: cels[0]["transform"]["keys"].update(opacity=[{"f": 0, "v": 0.5, "ease": "linear"}]))
    make("effect", lambda s, bg, cels: cels[0].update(effects=[{"type": "shake", "amplitude": 3, "frequency": 2}]))
    make("blurred", lambda s, bg, cels: cels[0].update(blur=4.0))                       # (a character's own blur, glow or smear: not
    make("glowing", lambda s, bg, cels: cels[1].update(glow={"threshold": 0.5, "radius": 12.0, "strength": 1.0, "tint": None}))   # in the
    make("smeared", lambda s, bg, cels: cels[1].update(motion_blur=0.5))               # one picture of the scene)
    make("blended", lambda s, bg, cels: cels[1].update(blend="multiply"))
    make("far parallax", lambda s, bg, cels: cels[1].update(parallax=0.5))
    make("same parallax", lambda s, bg, cels: ([c.update(parallax=0.5) for c in cels], bg.update(parallax=0.5)))
    make("painted background", lambda s, bg, cels: bg.update(blob="a" * 64))
    make("no background", lambda s, bg, cels: s["layers"].remove(bg))
    make("hidden layer", lambda s, bg, cels: cels[0].update(visible=False))
    make("a mouth cel", lambda s, bg, cels: cels[0].update(part="mouth"))
    make("drawn", drawn={0: [0]})
    make("held", drawn={0: [0]})
    make("stale", drawn={0: [0]}, walk=True)
    make("both drawn", drawn={0: [0], 1: [0]})
    make("cycled", lambda s, bg, cels: cels[1].update(cycle={"start": 0, "end": 4}), drawn={1: [0, 3]})
    expect = {"all standing": (["c0", "c1"], True), "moved": (["c0", "c1"], False), "faded": (["c0", "c1"], False), "keyed opacity": (["c0", "c1"], False),
              "effect": (["c0", "c1"], False), "blurred": (["c0", "c1"], False), "glowing": (["c0", "c1"], False), "smeared": (["c0", "c1"], False),
              "blended": (["c0", "c1"], False), "far parallax": (["c0", "c1"], False), "same parallax": (["c0", "c1"], True),
              "painted background": (["c0", "c1"], False), "no background": (["c0", "c1"], False), "hidden layer": (["c1"], True), "a mouth cel": (["c1"], True),
              "drawn": (["c1"], False), "held": (["c1"], False), "stale": (["c0", "c1"], True), "both drawn": ([], False), "cycled": (["c0"], False)}
    return [(n, s, d, *expect[n]) for n, s, d in out]


# ---- speed ------------------------------------------------------------------------------------------------------------------------------
class SpeedTest(unittest.TestCase):
    def test_a_lit_1280x720_frame_of_six_mannequins_and_sixty_blocks_takes_under_six_tenths_of_a_second(self):
        cast = [person(i, f"P{i}", -3.0 + i * 1.2, (i % 2) * 0.8 - 0.4, 20 * i - 40, {"skin": "#d9a984", "hair": "#2a1d33", "body": "#%06x" % (0x404080 + i * 0x101020)},
                       preset=["stand", "contrapposto", "stand"][i % 3]) for i in range(6)]
        objs = [block(0, "Back wall", "box", [0, 0, -4.5], [14, 4.2, 0.4], "#3b3f55"), block(1, "Lamp", "sphere", [-3.4, 2.9, -2.2], [0.5, 0.5, 0.5], "#ffcf7a", emissive=1.0),
                block(2, "Window", "box", [-1.6, 0.2, 2.9], [1.0, 1.6, 0.06], "#9fd8ff", opacity=0.35), block(3, "Post", "cylinder", [-3.4, 0, -2.2], [0.18, 3.0, 0.18], "#2b2d38")]
        for i in range(4, 60):
            k = i - 4
            objs.append(block(i, f"Box {i}", "box", [-6.2 + (k % 14) * 0.95, 0, -4.0 + (k // 14) * 1.7], [0.3 + (i % 5) * 0.08, 0.25 + (i % 7) * 0.12, 0.3], "#%02x%02x%02x" % (60 + i * 3 % 120, 70 + i * 5 % 110, 80 + i * 7 % 100), i * 11 % 90))
        shot = stage(1280, 720, cast=cast, objects=objs, look={"sky": ["#0b1233", "#3a4a8c"], "fog": {"color": "#27305a", "near": 6, "far": 40}, "bloom": 0.6},
                     lights=[dict(KEY), dict(FILL), {"name": "Rim", "role": "rim", "color": "#ffb36b", "intensity": 1.0, "dir": [0.4, 0.5, -0.8]}, dict(SHADOW),
                             {"name": "Lantern", "role": "practical", "color": "#ffb45a", "intensity": 1.4, "pos": [-3.4, 2.9, -1.6]}])
        self.assertEqual(len(shot["cast"]), 6)
        self.assertEqual(len(shot["objects"]), 60)
        draw(shot)                                                         # (warm up: the first call builds the caches)
        times = []
        for _ in range(7):
            t = time.perf_counter()
            img = draw(shot)
            times.append(time.perf_counter() - t)
        busy = os.getloadavg()[0] / (os.cpu_count() or 1)
        print(f"\n  lit 1280x720, 6 mannequins, 60 blocks: best {min(times):.3f} s, median {sorted(times)[3]:.3f} s (machine load {busy:.2f} per core)")
        self.assertEqual(img.size, (1280, 720))
        # The best of several runs on a quiet machine. A machine busy with other work is slower (a third, under a load of a third of
        # its cores), so there only a gross regression is caught.
        self.assertLess(min(times), 0.6 if busy < 0.15 else 1.0)


# ---- the browser's twins ------------------------------------------------------------------------------------------------------------------
def run_node(script, spec, timeout=300):
    run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", script], input=json.dumps(spec), capture_output=True, text=True,
                         env=dict(os.environ, JS=str(JS)), timeout=timeout)
    if run.returncode:
        raise AssertionError(f"node failed:\n{run.stderr[-3000:]}")
    return json.loads(run.stdout)


def close(tc, a, b, tol=1e-9, path="value"):
    """Two JSON-like values equal, numbers within tol."""
    if isinstance(a, dict) or isinstance(b, dict):
        tc.assertEqual(set(a), set(b), path)
        for k in a:
            close(tc, a[k], b[k], tol, f"{path}.{k}")
    elif isinstance(a, (list, tuple)) or isinstance(b, (list, tuple)):
        tc.assertEqual(len(a), len(b), path)
        for i, (x, y) in enumerate(zip(a, b)):
            close(tc, x, y, tol, f"{path}[{i}]")
    elif isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        tc.assertAlmostEqual(a, b, delta=tol, msg=path)
    else:
        tc.assertEqual(a, b, path)


DATA_SCRIPT = r"""
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const dir = process.env.JS + '/';
const load = (n) => import(pathToFileURL(dir + n).href);
const R = await load('rig3d.js'), D = await load('lit-data.js'), G = await load('lit-geom.js'), C = await load('lit-cpu.js');
const P = await load('compositor-plate.js'), CL = await load('compositor-lit.js'), SC = await load('scene-cams.js'), V = await load('lit-view.js');
const spec = JSON.parse(readFileSync(0, 'utf8'));
await R.loadRig({ get: async () => spec.rig });
const rig = R.rigDef();
const out = {};
out.looks = spec.shots.map((s) => D.effectiveLook(s));
out.palettes = spec.members.map(([m, i]) => D.paletteOf(m, i));
out.blocks = spec.blocks.map((o) => D.blockLook(o));
out.lights = spec.lightCases.map(([s, f, cam]) => D.lightsAt(s, f, cam));
out.isLit = spec.litCases.map(([s, flag, setting]) => D.isLit(s, flag, setting));
out.figures = spec.figures.map((c) => {
  const fg = G.buildFigure(rig, c.member, c.f, c.index, { mouth: c.mouth, blink: c.blink });
  return { tri: Array.from(fg.tri), nrm: Array.from(fg.nrm), sph: Array.from(fg.sph), mat: Array.from(fg.mat), table: Array.from(fg.table), pos: fg.pos, height: fg.height };
});
out.boxes = spec.boxCases.map((c) => {
  const fg = G.buildFigure(rig, c.member, 0, 0, {});
  return C.figureBoxes(C.viewOf(c.cam, c.w, c.h, {}), [fg], [c.member])[0].box;
});
out.plans = spec.plans.map((c) => {
  const plan = CL.litPlan(c.shot, c.f, {
    frames: (l) => c.frames[l.id] || [],
    stale: (l, shown) => { const m = c.shot.cast.find((x) => x.id === l.cast_id); return P.isStale(rig, c.shot, m, l, shown, c.f, c.shot.width, c.shot.height); },
  });
  return { standing: [...plan.standing].sort(), unified: plan.unified };
});
// the choice of Lit or Plain, with the storage of a browser
const mem = new Map();
globalThis.localStorage = { getItem: (k) => (mem.has(k) ? mem.get(k) : null), setItem: (k, v) => mem.set(k, String(v)) };
const lit = { id: 's', look: { bloom: 0.2 } }, unlit = { id: 'u' };
const seen = [];
V.lookChoice.on((v) => seen.push(v));
const log = [];
const probe = (label) => log.push([label, V.lookChoice.get(), V.litNow(lit), V.litNow(unlit), V.litNow(lit, 'plain'), V.litNow(unlit, 'lit')]);
probe('start');
V.chooseLook(lit, null, false); probe('plain on a lit shot');
V.chooseLook(lit, null, true); probe('lit on a lit shot: back to auto');
V.chooseLook(unlit, null, true); probe('lit on an unlit shot');
V.chooseLook(unlit, null, false); probe('plain on an unlit shot: back to auto');
V.chooseLook(unlit, 'lit', false); probe('plain over the setting lit');
out.choice = { log, seen, stored: mem.get('animator.look') ?? null };
// the cut edits keep a cut's own look and lights
const cuts = [{ camera_id: 'a', start: 0, end: 24, shot_id: 'x', look: { bloom: 1 } }, { camera_id: 'b', start: 24, end: 48, lights: [{ name: 'Flash' }] }];
out.cuts = {
  body: SC.cutsBody(cuts), split: SC.splitCut(cuts, 12, 'b').cuts, moved: SC.moveCutPoint(cuts, 0, 30).cuts, camera: SC.setCutCamera(cuts, 1, 'a').cuts,
  removed: SC.removeCutPoint(cuts, 1).cuts, plain: SC.cutsBody([{ camera_id: 'a', start: 0, end: 4, shot_id: 'q' }]),
};
process.stdout.write(JSON.stringify(out));
"""


def spec_members():
    import random

    rnd = random.Random(3)
    cases = []
    for i in range(8):
        body = rnd.choice([{"height_m": 1.7}, {"height_m": 1.2, "preset": "chibi"}, {"height_m": 0.9, "preset": "penguin"},
                           {"height_m": 1.9, "build": 1.2, "head_scale": 1.1}, {"height_m": 0.7, "preset": "duck"}])
        keys = []
        for f in (0, 20):
            joints = {j: [rnd.uniform(-40, 60), rnd.uniform(-30, 30), rnd.uniform(-20, 40)] for j in ("r_shoulder", "l_elbow", "spine", "head", "r_knee", "l_hip")}
            k = {"f": f, "root": {"pos": [rnd.uniform(-2, 2), 0, rnd.uniform(-2, 2)], "yaw": rnd.uniform(-180, 180)}, "joints": joints, "ease": "linear"}
            if rnd.random() < 0.6:
                k["hands"] = {"l": rig.hand_shape(rnd.choice(["fist", "open", "point"])), "r": rig.hand_shape("grip")}
            keys.append(k)
        m = {"id": f"c{i}", "name": f"M{i}", "body": body, "keys": keys}
        if rnd.random() < 0.7:
            m["palette"] = {k: "#%06x" % rnd.randrange(0x1000000) for k in rnd.sample(["skin", "hair", "body", "accent"], rnd.randint(1, 4))}
        if rnd.random() < 0.5:
            m["markers"] = [{"name": "prosthetic", "joint": rnd.choice(["r_wrist", "chest", "head"]), "at": [0.01, 0.02, 0.03], "size": 0.03, "color": "#00ff88"}]
        cases.append({"member": m, "f": rnd.choice([0, 7.5, 20, 33]), "index": i, "mouth": rnd.choice([None, "wide", "teeth", "round"]), "blink": bool(i % 3 == 0)})
    return cases


@unittest.skipUnless(NODE, "node is not installed")
class DataTwinTest(unittest.TestCase):
    """web/js/lit-data.js, lit-geom.js, compositor-lit.js, lit-view.js and scene-cams.js under node: what Python decides, the browser decides."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.s = server.build(Path(cls.tmp.name) / "data", start_engine=False)
        cases = spec_members()
        cam = {"pos": [0.5, 1.4, 6.0], "target": [0, 1.0, 0], "fov": 38}
        shots = [{}, {"look": {"sky": ["#0b1233", "#3a4a8c"], "fog": {"color": "#27305a", "near": 6, "far": 40}, "bloom": 0.6}},
                 {"look": {"fog": {"near": 3, "far": 3}, "bloom": 7}}, {"look": {"sky": ["#fff", None], "fog": {"near": "x"}}}, {"look": {"sky": ["#ff0000", "#00ff00"]}}]
        flicker = {"role": "practical", "color": "#101010", "intensity": 1.0, "pos": [0, 2, 0],
                   "keys": [{"f": 0, "color": "#101010", "intensity": 0.0, "pos": [0, 2, 0]}, {"f": 10, "color": "#111311", "intensity": 2.0, "pos": [4, 2, 0]}]}
        light_shots = [({}, 0), ({"lights": [flicker]}, 5), ({"lights": [flicker]}, 99), ({"lights": [dict(KEY), dict(FILL), dict(SHADOW), {"role": "rim", "color": "#ffd080", "intensity": 9, "dir": [0, 0, -1]},
                                                                {"role": "practical", "color": "#ffa030", "intensity": 1.5, "pos": [1, 1, 1], "radius": 2}]}, 3),
                       ({"lights": [{"role": "key", "color": "#ffffff"}, {"role": "nonsense", "dir": [1, 0, 0], "color": "#808080"}]}, 0), ({"lights": [dict(KEY, name=str(i)) for i in range(11)]}, 0),
                       ({"lights": [dict(KEY, name=str(i), intensity=0.0) for i in range(9)] + [dict(SHADOW, intensity=0.0), dict(SHADOW), dict(FILL)]}, 0),
                       ({"lights": [dict(SHADOW, intensity=0.0), dict(SHADOW, intensity=0.0), dict(KEY)]}, 0)]
        cls.spec = {"rig": json.loads(json.dumps(server._rig(None, {}, {}, {}, "user"))), "shots": shots, "members": [[c["member"], c["index"]] for c in cases] + [[{}, 2], [{"palette": {"body": "#fff"}}, 5]],
                    "blocks": [{}, block(0, "a", "box", [0, 0, 0], [1, 1, 1], "#12ab9f", emissive=0.3, opacity=0.5), {"color": "nope", "emissive": 9, "opacity": "x"}],
                    "lightCases": [[{**s}, f, cam] for s, f in light_shots], "litCases": [[s, fl, st] for s in ({}, {"look": {"bloom": 1}}, {"lights": [KEY]}) for fl in (None, "lit", "plain", "auto", "x") for st in (None, "lit", "plain", "auto")],
                    "figures": cases, "boxCases": [{"member": c["member"], "cam": cam, "w": 320, "h": 180} for c in cases[:3]]}
        cls.plans = plan_cases(cls.s.store)
        cls.spec["plans"] = [{"shot": s, "f": plan_frame(n), "frames": d} for n, s, d, *_ in cls.plans]
        cls.got = run_node(DATA_SCRIPT, cls.spec)

    @classmethod
    def tearDownClass(cls):
        cls.s.engine.stop()
        cls.tmp.cleanup()

    def test_the_look_the_palettes_and_the_blocks_are_read_the_same(self):
        for shot, js in zip(self.spec["shots"], self.got["looks"]):
            py = lit.effective_look(shot)
            close(self, json.loads(json.dumps(py)), js, path=f"look {shot}")
        for (m, i), js in zip(self.spec["members"], self.got["palettes"]):
            close(self, json.loads(json.dumps(lit.palette_of(m, i))), js, path=f"palette {i}")
        for o, js in zip(self.spec["blocks"], self.got["blocks"]):
            close(self, json.loads(json.dumps(lit.block_look(o))), js, path=f"block {o}")

    def test_the_lights_are_read_the_same(self):
        for (shot, f, cam), js in zip(self.spec["lightCases"], self.got["lights"]):
            close(self, json.loads(json.dumps(lit.lights_at(shot, f, cam))), js, path=f"lights {shot} {f}")

    def test_lit_or_plain_is_decided_the_same(self):
        want = [lit.is_lit(s, fl, st) for s, fl, st in self.spec["litCases"]]
        self.assertEqual(want, self.got["isLit"])

    def test_the_characters_are_built_the_same_triangle_for_triangle(self):
        worst = 0.0
        for c, g in zip(self.spec["figures"], self.got["figures"]):
            fg = lit_geom.Figure(c["member"], c["f"], c["index"], c["mouth"], c["blink"])
            self.assertEqual(len(fg.tri) * 9, len(g["tri"]), c["member"]["body"])
            for name in ("tri", "nrm", "sph"):
                worst = max(worst, float(np.abs(np.array(g[name]) - getattr(fg, name).reshape(-1)).max()))
            self.assertTrue((np.array(g["mat"]) == fg.mat).all())
            self.assertTrue(np.allclose(np.array(g["table"]), fg.table.reshape(-1), atol=1e-6))
            close(self, [float(v) for v in fg.pos], g["pos"], 1e-9, "pos")
            self.assertAlmostEqual(float(fg.height), g["height"], places=9)
        self.assertLess(worst, 1e-9)

    def test_the_boxes_around_the_characters_are_where_python_puts_them(self):
        for c, got in zip(self.spec["boxCases"], self.got["boxes"]):
            shot = {"width": c["w"], "height": c["h"], "camera3d": {"keys": [{"f": 0, **c["cam"], "ease": "linear"}]}}
            fg = lit_geom.Figure(c["member"], 0, 0, None, False)
            pts = [rig.project(rig.camera_at(shot, 0), v, c["w"], c["h"]) for tri in fg.tri for v in tri]
            pts = [p for p in pts if p[0] is not None]
            close(self, [min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)], got, 1e-6, "box")

    def test_the_lit_plan_of_a_frame_is_the_same(self):
        for (name, shot, drawn, standing, unified), js in zip(self.plans, self.got["plans"]):
            plan = compose.lit_plan(self.s.store, shot, plan_frame(name))
            self.assertEqual((sorted(plan["standing"]), plan["unified"]), (standing, unified), name)   # (what the plan is meant to say)
            self.assertEqual({"standing": sorted(plan["standing"]), "unified": plan["unified"]}, js, name)

    def test_lit_or_plain_is_the_persons_choice_over_the_setting_over_the_shot(self):
        log = {k: (v, a, b, c, d) for k, v, a, b, c, d in self.got["choice"]["log"]}
        self.assertEqual(log["start"], ("auto", True, False, False, True))                       # auto: the shot decides; a flag decides over it
        self.assertEqual(log["plain on a lit shot"][0], "plain")
        self.assertEqual(log["plain on a lit shot"][1:3], (False, False))
        self.assertEqual(log["lit on a lit shot: back to auto"][0], "auto")                      # what the studio would do anyway is auto again
        self.assertEqual(log["lit on an unlit shot"][0], "lit")
        self.assertEqual(log["lit on an unlit shot"][1:3], (True, True))
        self.assertEqual(log["plain on an unlit shot: back to auto"][0], "auto")
        self.assertEqual(log["plain over the setting lit"][0], "plain")
        self.assertEqual(self.got["choice"]["seen"], ["plain", "auto", "lit", "auto", "plain"])
        self.assertEqual(self.got["choice"]["stored"], "plain")

    def test_a_cuts_own_look_and_lights_ride_along_when_the_edit_changes(self):
        c = self.got["cuts"]
        a = {"camera_id": "a", "start": 0, "end": 24, "look": {"bloom": 1}}
        b = {"camera_id": "b", "start": 24, "end": 48, "lights": [{"name": "Flash"}]}
        self.assertEqual(c["body"], [a, b])                                                      # (shot_id is dropped, the overrides are not)
        self.assertEqual(c["plain"], [{"camera_id": "a", "start": 0, "end": 4}])                 # a cut without them is as it was
        self.assertEqual(c["moved"], [{**a, "end": 30}, {**b, "start": 30}])
        self.assertEqual(c["split"], [{**a, "end": 12}, {"camera_id": "b", "start": 12, "end": 24, "look": {"bloom": 1}}, b])
        self.assertEqual(c["camera"], [{"camera_id": "a", "start": 0, "end": 48, "look": {"bloom": 1}}])   # joined into the first cut
        self.assertEqual(c["removed"], [{**a, "end": 48}])


FRAME_SCRIPT = r"""
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const dir = process.env.JS + '/';
const R = await import(pathToFileURL(dir + 'rig3d.js').href);
const L = await import(pathToFileURL(dir + 'lit-cpu.js').href);
const spec = JSON.parse(readFileSync(0, 'utf8'));
await R.loadRig({ get: async () => spec.rig });
const out = spec.cases.map((c) => {
  const t0 = Date.now();
  const img = L.renderLitCPU(R.rigDef(), c.shot, c.f, c.w, c.h, { mouths: c.mouths, eyes: c.eyes, scene: c.scene, castIds: c.castIds });
  return { ms: Date.now() - t0, data: Buffer.from(img.data.buffer).toString('base64') };
});
process.stdout.write(JSON.stringify(out));
"""


def night(w, h):
    """The scene the browser's picture is compared on: every ingredient of the lit look in one frame."""
    cast = [person(0, "Mara", -0.7, 0.4, 25, {"skin": "#e0a583", "hair": "#2a1d33", "body": "#c8423b", "accent": "#f2c14e"}),
            person(1, "Tovin", 0.9, -0.3, -35, {"skin": "#a8714f", "hair": "#16161c", "body": "#2f7f9e", "accent": "#e8e3d0"}, "contrapposto", 1.8),
            person(2, "Kit", 2.4, 1.2, -90, None, "stand", 1.2)]
    objs = [block(0, "Back wall", "box", [0, 0, -4.5], [14, 4.2, 0.4], "#3b3f55"), block(1, "Left wall", "box", [-6.8, 0, -1.5], [0.4, 4.2, 6], "#454a63"),
            block(2, "Crate", "box", [2.6, 0, -1.4], [0.9, 0.9, 0.9], "#8a6a45", 20), block(3, "Lamp post", "cylinder", [-3.4, 0, -2.2], [0.18, 3.0, 0.18], "#2b2d38"),
            block(4, "Lantern", "sphere", [-3.4, 2.9, -2.2], [0.5, 0.5, 0.5], "#ffcf7a", emissive=1.0),
            block(5, "Sign", "box", [0.2, 2.2, -4.2], [3.0, 0.8, 0.12], "#ff4fa3", emissive=1.0), block(6, "Sign 2", "box", [3.8, 1.6, -4.2], [1.4, 0.6, 0.12], "#58e6ff", emissive=0.9),
            block(7, "Window", "box", [-1.6, 0.2, 0.9], [1.0, 1.6, 0.06], "#9fd8ff", opacity=0.35), block(8, "Barrel", "cylinder", [4.5, 0, 0.2], [0.7, 1.0, 0.7], "#5e7a52"),
            block(9, "Cup", "cylinder", [-0.45, 1.0, 0.5], [0.12, 0.16, 0.12], "#ffd040", holds=[{"cast_id": "c0", "joint": "r_wrist", "from": 0, "to": None, "offset": [0, -0.05, 0.05]}])]
    for i in range(10, 40):
        k = i - 10
        x, z = -5.4 + (k % 10) * 1.15, -3.6 + (k // 10) * 0.75
        if abs(x + 3.4) < 0.5 and abs(z + 2.2) < 0.5 or (abs(x - 2.9) < 1.1 and -2.0 < z < -0.9) or abs(x - 4.5) < 0.9 and -0.3 < z < 0.7 or (-2.2 < x < -1.0 and 0.4 < z < 1.4):
            continue
        objs.append(block(i, f"Box {i}", "box", [x, 0, z], [0.3 + (i % 5) * 0.08, 0.25 + (i % 7) * 0.12, 0.3], "#%02x%02x%02x" % (60 + i * 3 % 120, 70 + i * 5 % 110, 80 + i * 7 % 100), i * 11 % 90))
    return {"id": "s", "width": w, "height": h, "duration": 120, "fps": 24, "cast": cast, "objects": objs, "layers": [],
            "camera3d": {"keys": [{"f": 0, "pos": [1.2, 1.5, 6.5], "target": [0.2, 1.1, 0], "fov": 42, "ease": "linear"}]},
            "look": {"sky": ["#0b1233", "#3a4a8c"], "fog": {"color": "#27305a", "near": 6, "far": 40}, "bloom": 0.6},
            "lights": [{"name": "Moon", "role": "key", "color": "#8fb0ff", "intensity": 0.85, "dir": [-0.5, 0.7, 0.5]}, {"name": "Sky fill", "role": "fill", "color": "#4a5ea8", "intensity": 0.4, "dir": [0.6, 0.3, 0.6]},
                       {"name": "Rim", "role": "rim", "color": "#ffb36b", "intensity": 1.0, "dir": [0.4, 0.5, -0.8]}, {"name": "Shadow", "role": "ambient", "color": "#222a52", "intensity": 0.7},
                       {"name": "Lantern", "role": "practical", "color": "#ffb45a", "intensity": 1.4, "pos": [-3.4, 2.9, -1.6]}, {"name": "Neon", "role": "practical", "color": "#ff4fa3", "intensity": 0.9, "pos": [0.2, 2.2, -3.6]},
                       {"name": "Cyan", "role": "practical", "color": "#58e6ff", "intensity": 0.7, "pos": [3.8, 1.6, -3.6]}]}


@unittest.skipUnless(NODE, "node is not installed")
class FrameTwinTest(unittest.TestCase):
    """web/js/lit-cpu.js (the picture without WebGL, and what lit-gl.js is checked against by hand) draws what lit_render.py draws, within a tolerance:
    the two rasterize with different sample patterns, so edges of one pixel differ; colors, light, fog, glow and glass agree."""

    SIZE = (320, 180)

    @classmethod
    def setUpClass(cls):
        w, h = cls.SIZE
        shot = night(w, h)
        mouths, eyes = {"c0": "wide"}, {"c1": "blink"}
        cls.cases = [("scene", shot, True, None), ("characters alone", shot, False, None), ("two characters", shot, True, ["c1", "c2"]), ("none", shot, True, [])]
        spec = {"rig": json.loads(json.dumps(server._rig(None, {}, {}, {}, "user"))),
                "cases": [{"shot": s, "f": 0, "w": w, "h": h, "scene": sc, "castIds": ids, "mouths": mouths, "eyes": eyes} for _, s, sc, ids in cls.cases]}
        got = run_node(FRAME_SCRIPT, spec, timeout=600)
        cls.js = [np.frombuffer(base64.b64decode(g["data"]), np.uint8).reshape(h, w, 4) for g in got]
        cls.ms = [g["ms"] for g in got]
        cls.py = [np.asarray(lit_render.render(s, 0, (w, h), cast_ids=ids, scene=sc, mouths=mouths, eyes=eyes)) for _, s, sc, ids in cls.cases]

    def stats(self, i):
        d = np.abs(self.js[i][..., :3].astype(int) - self.py[i][..., :3].astype(int)).max(axis=2)
        return d.mean(), (d > 24).mean(), (d > 60).mean()

    def test_the_whole_scene(self):
        mean, over24, over60 = self.stats(0)
        print(f"\n  lit frame, JS vs Python at {self.SIZE}: mean {mean:.2f}, >24 {100 * over24:.2f}%, >60 {100 * over60:.2f}%")
        self.assertLess(mean, 2.5)
        self.assertLess(over24, 0.05)
        self.assertLess(over60, 0.02)
        self.assertEqual(self.js[0][..., 3].min(), 255)
        # the means of the three channels agree too: the same color temperature
        for c in range(3):
            self.assertAlmostEqual(self.js[0][..., c].mean(), self.py[0][..., c].mean(), delta=1.5)

    def test_the_characters_alone_and_their_transparency(self):
        mean, over24, over60 = self.stats(1)
        a = np.abs(self.js[1][..., 3].astype(int) - self.py[1][..., 3].astype(int))
        print(f"\n  stand-in, JS vs Python: alpha mean {a.mean():.3f}, color mean {mean:.2f}")
        self.assertLess(a.mean(), 0.8)
        self.assertLess((a > 128).mean(), 0.004)
        covered = self.py[1][..., 3] > 200
        self.assertAlmostEqual(float((self.js[1][..., 3] > 200).sum()), float(covered.sum()), delta=0.04 * covered.sum())
        d = np.abs(self.js[1][..., :3].astype(int) - self.py[1][..., :3].astype(int)).max(axis=2)[covered & (self.js[1][..., 3] > 200)]
        self.assertLess(d.mean(), 8)

    def test_a_choice_of_characters(self):
        for i in (2, 3):
            mean, over24, over60 = self.stats(i)
            self.assertLess(mean, 2.5, self.cases[i][0])
            self.assertLess(over24, 0.05, self.cases[i][0])
        # with none of them the picture is the set alone: the characters of the first are not in it
        self.assertGreater(np.abs(self.js[3][..., :3].astype(int) - self.js[0][..., :3].astype(int)).max(), 30)


if __name__ == "__main__":
    unittest.main()
