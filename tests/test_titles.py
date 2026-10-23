"""Titles and credits: installed fonts, text shapes, the templates and their animation, the studio's title tools and the
credits, the HTTP routes, and the browser twin (web/js/stage-vector.js and titles.js, run under node with a recording canvas).
No model turn: nothing here draws a picture with Codex."""

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import numpy as np

from animator import compose, fonts, model, server, studio, timing, titles, vector

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")
SHOT = {"width": 1920, "height": 1080, "fps": 24, "duration": 240}
SAFE = titles.TITLE_SAFE


def alpha(img):
    return np.asarray(img.convert("RGBA"), dtype=np.int32)[..., 3]


def anim(shape, f):
    """The shape as the renderers see it at frame f: its keys applied, and whether it is shown."""
    s = vector._animate(shape, f)
    return s, vector._visible(s, f) and float(s.get("opacity", 1)) > 0


def line_y(shape, f):
    """The middle of a title line at frame f (its shape's y is the baseline, titles.BASELINE ems lower)."""
    return float(vector._animate(shape, f)["y"]) - titles.BASELINE * shape["font_size"]


# Fonts ------------------------------------------------------------------------------------------------------------------
def fc(family, style, weight, slant=0, width=100, variable=False, index=0, path="/f/x.ttf", lang="en", kind="TrueType"):
    return "\t".join([family, style, str(weight), str(slant), str(width), str(variable), str(index), path, lang, kind])


class FontsTest(unittest.TestCase):
    def setUp(self):
        fonts.clear_cache()
        self.addCleanup(fonts.clear_cache)

    def scan(self, *lines):
        out = mock.Mock(stdout="\n".join(lines) + "\n")
        with mock.patch.object(fonts.shutil, "which", return_value="/usr/bin/fc-list"), \
                mock.patch.object(fonts.subprocess, "run", return_value=out):
            fonts.clear_cache()
            return fonts._scan()

    def test_css_weights_follow_fontconfigs_table(self):
        self.assertEqual([fonts.css_weight(w) for w in (0, 40, 50, 80, 100, 180, 200, 205, 210)],
                         [100, 200, 300, 400, 500, 600, 700, 800, 900])
        self.assertEqual(fonts.css_weight(90), 450)   # linear between the table's points

    def test_only_upright_normal_width_openable_faces_count(self):
        found = self.scan(
            fc("Alpha", "Regular", 80, path="/f/AlphaR.ttf"), fc("Alpha", "Bold", 200, path="/f/AlphaB.ttf"),
            fc("Alpha", "Italic", 80, slant=100), fc("Alpha", "Condensed", 80, width=75),   # slanted, narrow: not these
            fc("Beta", "Regular", 80, path="/f/Beta.t1", kind="Type 1"),                      # the browser cannot open it
            fc("Gamma", "", "[40 200]", variable=True, path="/f/G.ttf"),                      # a variable font's whole range
            fc("Gamma", "Light", 50, index=131072, path="/f/G.ttf"), fc("Gamma", "Regular", 80, index=262144, path="/f/G.ttf"),
            fc("Gamma", "Bold", 200, index=458752, path="/f/G.ttf"),
            fc("Delta", "Regular", 80, lang="km"))
        self.assertEqual(list(found), ["Alpha", "Delta", "Gamma"])
        self.assertEqual(fonts.weights("alpha"), [400, 700])           # capitals do not matter
        self.assertEqual(fonts.weights("Gamma"), [300, 400, 700])
        self.assertEqual(fonts.face("Gamma", 700), ("/f/G.ttf", 458752, 700))   # a variable font's named instance
        self.assertEqual(fonts.face("Alpha", 600)[2], 700)             # the nearest weight it has
        self.assertIsNone(fonts.face("Beta", 400))
        self.assertEqual(fonts.english_families(), ["Alpha", "Gamma"])
        self.assertEqual(fonts.snap_weight("Alpha", 550), 700)          # a tie goes to the heavier one
        self.assertEqual(fonts.snap_weight("Nowhere", 650), 650)        # not installed: nothing to snap to

    def test_a_look_is_the_first_installed_family_of_its_list(self):
        self.scan(fc("Liberation Sans", "Regular", 80), fc("Liberation Sans", "Bold", 200), fc("Montserrat", "Regular", 80))
        self.assertEqual(fonts.look_family("sans"), "Montserrat")       # first of its list that is installed
        self.assertEqual(fonts.resolve("sans", 700), ("Montserrat", 400))   # its only weight
        self.assertEqual(fonts.resolve("liberation sans", 700), ("Liberation Sans", 700))
        self.assertEqual(fonts.resolve("No Such Font", 400)[0], "Montserrat")  # unknown: the default look
        self.assertEqual(fonts.catalog()["default"], "Montserrat")

    def test_there_is_always_an_answer(self):
        self.scan()   # fontconfig knows nothing
        self.assertEqual(fonts.resolve("serif", 700), ("DejaVu Sans", 700))
        with mock.patch.object(fonts.shutil, "which", return_value=None):
            fonts.clear_cache()
            self.assertEqual(fonts.catalog()["families"], [])
            self.assertFalse(fonts.catalog()["fontconfig"])

    def test_this_machines_looks_open_in_pillow(self):
        fonts.clear_cache()
        for look in fonts.LOOKS:
            family, weight = fonts.resolve(look, 700)
            face = vector._font(40, family, weight)
            self.assertGreater(face.getlength("Hamburgefonstiv"), 100, (look, family))


# Text shapes ------------------------------------------------------------------------------------------------------------
class TextShapeTest(unittest.TestCase):
    W, H = 400, 120

    def render(self, f=0, **shape):
        base = {"type": "text", "x": 200, "y": 60, "text": "Hello World", "font_size": 40, "align": "center"}
        return vector.render_shapes({"shapes": [{**base, **shape}], "step": 1}, f, self.W, self.H)

    def test_the_family_and_weight_change_the_letters(self):
        two = next((f for f in fonts.english_families() if {400, 700} <= set(fonts.weights(f))), None)
        if not two:
            self.skipTest("no installed family with a regular and a bold face")
        regular, bold = (alpha(self.render(font=two, weight=w)).sum() for w in (400, 700))
        self.assertGreater(bold, regular * 1.05)                          # heavier letters cover more of the picture
        self.assertEqual(alpha(self.render(font="No Such Font 123")).tolist(), alpha(self.render()).tolist())   # falls back

    def test_text_is_set_plain_and_variable_fonts_open_as_their_named_instance(self):
        """No kerning and no ligatures: a line is as wide as its letters side by side, which is how the browser twin draws it
        (stage-vector.js plainText). A font with an optical-size axis keeps the size of the instance too: a browser does not move that
        axis for an installed font, and a 6 % wider Inter in the preview than in the export came of setting it."""
        families = {fonts.look_family(look) for look in fonts.LOOKS}
        for family in sorted(f for f in families if f):
            for weight in sorted({fonts.resolve(family, w)[1] for w in (400, 700)}):
                face = vector._font(200, family, weight)
                whole = face.getlength("AVAVAV To Wa Yo", features=vector.PLAIN)
                parts = sum(face.getlength(c) for c in "AVAVAV To Wa Yo")
                self.assertLess(abs(whole - parts) / whole, 0.02, (family, weight))
                again = vector._font(200, family, weight)
                self.assertIs(again, face)                                    # one face per family, weight and size
        self.assertFalse(hasattr(vector, "_vary"))                            # nothing moves a named instance's other axes
        self.assertIn(vector.PLAIN, (None, ["-kern", "-liga", "-clig"]))

    def test_a_baseline_line_stands_on_its_baseline_in_any_font(self):
        """`baseline` makes y the line the letters stand on, so it does not matter what a font says about its own ascent and descent
        (renderers disagree about that: it once put a title 13 px lower in the browser than in the export)."""
        families = {fonts.look_family(look) for look in fonts.LOOKS} | {None, "No Such Font 123"}
        bottoms = {}
        for family in families:
            shape = {"text": "HHHH", "y": 80, "align": "left", "x": 20, "baseline": True, "font_size": 50, **({"font": family} if family else {})}
            bottoms[family] = self.render(**shape).getchannel("A").getbbox()[3]
        self.assertTrue(all(abs(b - 80) <= 1 for b in bottoms.values()), bottoms)      # every family: the baseline is at y
        centered = [self.render(text="HHHH", y=80, align="left", x=20, font_size=50, **({"font": f} if f else {})).getchannel("A").getbbox() for f in families]
        self.assertTrue(all(40 < (b[1] + b[3]) / 2 < 120 for b in centered))            # the old way still centers the line on y

    def test_a_typewriter_shows_a_prefix_where_the_whole_line_would_stand(self):
        for align in ("left", "center", "right"):
            full = self.render(align=align).getchannel("A").getbbox()
            part = self.render(align=align, reveal=5).getchannel("A").getbbox()
            self.assertLessEqual(abs(part[0] - full[0]), 1, align)        # it starts where the whole line starts ...
            self.assertLess(part[2], full[2] - 40, align)                 # ... and has not reached the end
        self.assertIsNone(self.render(reveal=0).getbbox())
        self.assertIsNone(self.render(reveal=0.9).getbbox())              # whole characters only
        self.assertEqual(self.render(reveal=2).getchannel("A").getbbox(), self.render(reveal=2.99).getchannel("A").getbbox())
        every = self.render(reveal=999).getchannel("A").getbbox()
        self.assertLessEqual(abs(every[0] - self.render().getchannel("A").getbbox()[0]), 1)   # all of it: the line itself
        keyed = {"reveal": 0, "keys": {"reveal": [{"f": 0, "v": 0, "ease": "linear"}, {"f": 10, "v": 11}]}}
        widths = [self.render(f, **keyed).getchannel("A").getbbox() for f in (0, 5, 10)]
        self.assertIsNone(widths[0])
        self.assertLess(widths[1][2], widths[2][2])                       # a keyed reveal types the line out

    def test_a_shadow_is_offset_blurred_and_follows_the_opacity(self):
        plain = alpha(self.render()).astype(int)
        hard = alpha(self.render(shadow={"dx": 12, "dy": 9, "blur": 0, "color": "#000000", "opacity": 1})).astype(int)
        soft = alpha(self.render(shadow={"dx": 12, "dy": 9, "blur": 5, "color": "#000000", "opacity": 1})).astype(int)
        ys, xs = np.nonzero(plain)
        sy, sx = np.nonzero(hard)
        self.assertEqual((sx.max() - xs.max(), sy.max() - ys.max()), (12, 9))   # the shadow sits (dx, dy) away
        self.assertGreater((soft > 0).sum(), (hard > 0).sum())                  # a blur spreads it ...
        self.assertGreater(((soft > 0) & (soft < 255) & (plain == 0)).sum(), 200)  # ... into partial alpha
        faint = alpha(self.render(shadow={"dx": 12, "dy": 9, "blur": 0, "color": "#000000", "opacity": 0.4})).astype(int)
        under = (faint > 0) & (plain == 0)
        self.assertTrue(100 <= faint[under].max() <= 104, faint[under].max())  # 0.4 x 255 where the shadow is solid
        halved = alpha(self.render(opacity=0.5, shadow={"dx": 12, "dy": 9, "blur": 0, "color": "#000000", "opacity": 1})).astype(int)
        self.assertTrue(126 <= halved[(hard > 0) & (plain == 0)].max() <= 130)   # the shape fades as one piece
        self.assertEqual(vector.render_shapes({"shapes": [{"type": "text", "x": -300, "y": 60, "text": "off", "font_size": 40,
                                                           "shadow": {"dx": 5, "dy": 5, "blur": 3}}]}, 0, 200, 100).getbbox(), None)


# Building titles -------------------------------------------------------------------------------------------------------
class TitleBuildTest(unittest.TestCase):
    def make(self, template, text, **opts):
        return titles.make(template, text, SHOT, opts)

    def blocks(self, shapes):
        return [s for s in shapes if s["type"] == "text"]

    def test_every_template_builds_inside_the_title_safe_area(self):
        samples = {"opening_title": "Blue Hour\nA film by you", "title_card": "Three weeks later", "lower_third": "Ada Lovelace\nMathematician",
                   "caption": "I did not expect you here, of all the places on this earth.", "chapter_card": "Chapter 2\nThe Long Way Home"}
        W, H = SHOT["width"], SHOT["height"]
        for template, text in samples.items():
            t, shapes = self.make(template, text)
            x, y, w, h = t["info"]["block"]
            self.assertGreaterEqual(x, W * SAFE - 1, template)
            self.assertLessEqual(x + w, W * (1 - SAFE) + 1, template)
            self.assertGreaterEqual(y, H * SAFE - 1, template)
            self.assertLessEqual(y + h, H * (1 - SAFE) + 1, template)
            self.assertEqual({s["type"] for s in shapes} - {"text", "rect"}, set())
        t, shapes = self.make("opening_title", "Blue Hour\nA film by you")
        x, y, w, h = t["info"]["block"]
        self.assertAlmostEqual(x + w / 2, W / 2, delta=1)                  # centered ...
        self.assertAlmostEqual(y + h / 2, H / 2, delta=1)                  # ... on the picture

    def test_the_nine_anchors_touch_their_edge_of_the_safe_area(self):
        W, H = SHOT["width"], SHOT["height"]
        for anchor in titles.ANCHORS:
            t, _ = self.make("title_card", "Words", style={"anchor": anchor})
            x, y, w, h = t["info"]["block"]
            want_x = {"l": W * SAFE, "c": W / 2 - w / 2, "r": W * (1 - SAFE) - w}[anchor[1]]
            want_y = {"t": H * SAFE, "m": H / 2 - h / 2, "b": H * (1 - SAFE) - h}[anchor[0]]
            self.assertAlmostEqual(x, want_x, delta=0.5, msg=anchor)
            self.assertAlmostEqual(y, want_y, delta=0.5, msg=anchor)
        t, _ = self.make("title_card", "Words", style={"anchor": "tl", "dx": 10, "dy": -5})
        self.assertAlmostEqual(t["info"]["block"][0], SHOT["width"] * (SAFE + 0.10), delta=0.5)   # a nudge is a percent of the frame

    def test_the_lower_third_is_a_plate_with_a_bar_in_the_corner(self):
        t, shapes = self.make("lower_third", "Ada Lovelace\nMathematician")
        plate, bar, name, role = shapes
        W, H = SHOT["width"], SHOT["height"]
        self.assertEqual((plate["x"], round(plate["y"] + plate["h"])), (W * SAFE, round(H * (1 - SAFE))))   # the plate fills the corner
        self.assertEqual((bar["x"], bar["fill"], bar["opacity"]), (plate["x"], t["style"]["accent"], 1.0))
        self.assertTrue(plate["x"] < name["x"] and name["font_size"] > role["font_size"])
        self.assertEqual((name["weight"] >= 600, role["weight"] < 600), (True, True))   # a bold name over a light role
        self.assertEqual(name["align"], "left")

    def test_text_wraps_to_the_width_and_cuts_a_word_that_does_not_fit(self):
        measure = titles._measure_fn(*fonts.resolve("sans", 700), 40)
        lines = titles.wrap("one two three four five six seven eight nine ten", 300, measure)
        self.assertGreater(len(lines), 2)
        self.assertTrue(all(measure(ln) <= 300 for ln in lines))
        self.assertEqual(" ".join(lines), "one two three four five six seven eight nine ten")   # nothing lost, no word split
        cut = titles.wrap("Supercalifragilisticexpialidocious", 150, measure)
        self.assertGreater(len(cut), 1)
        self.assertEqual("".join(cut), "Supercalifragilisticexpialidocious")
        self.assertTrue(all(measure(c) <= 150 for c in cut))
        self.assertEqual(titles.wrap("", 100, measure), [""])
        t, shapes = self.make("caption", "I did not expect you here, of all the places on this earth, on this night.")
        texts = self.blocks(shapes)
        self.assertGreater(len(texts), 1)
        self.assertEqual(len({s["x"] for s in texts}), 1)                   # centered lines share one x
        self.assertLessEqual(t["info"]["block"][2], SHOT["width"] * 0.72 + 1)   # within the caption's width

    def test_credits_markup_becomes_headings_gaps_and_entries(self):
        parts = titles.parse("end_credits", "# Cast\nBob\nEve\n\nDirected by me\n# Music\n\n\nSong")
        self.assertEqual([p["text"] for p in parts], ["Cast", "Bob", "Eve", "Directed by me", "Music", "Song"])
        gaps = [p["gap"] for p in parts]
        self.assertEqual(gaps[0], 0.0)                                      # nothing above the first line
        self.assertEqual(gaps[1], 0.5)                                      # an entry right under a heading
        self.assertEqual(gaps[2], 0.14)                                     # entries follow closely
        self.assertEqual(gaps[3], 1.1)                                      # a blank line opens a gap
        self.assertEqual(gaps[4], 2.6)                                      # a heading is set well apart
        self.assertEqual(gaps[5], 1.1)                                      # blank lines: still one gap
        self.assertEqual((parts[0]["caps"], parts[0]["color"], parts[1]["caps"], parts[1]["color"]), (True, "accent", None, "main"))
        self.assertRaises(titles.TitleError, titles.parse, "end_credits", "  \n\n #  \n")
        self.assertRaises(titles.TitleError, titles.parse, "caption", "  \n ")

    def test_fade_in_and_out_are_opacity_keys(self):
        t, shapes = self.make("opening_title", "Blue Hour\nA film by you", start=24, seconds=4)
        self.assertEqual((t["start"], t["end"]), (24, 120))
        n_in, n_out = t["in_frames"], t["out_frames"]
        for s in self.blocks(shapes):
            at = lambda f: anim(s, f)   # noqa: E731
            self.assertFalse(at(23)[1])                                      # not yet
            self.assertEqual(float(at(24)[0]["opacity"]), 0.0)               # starts clear ...
            self.assertEqual(float(at(24 + n_in)[0]["opacity"]), 1.0)        # ... full when the fade is done
            self.assertEqual(float(at(60)[0]["opacity"]), 1.0)               # and stays
            self.assertLess(float(at(119)[0]["opacity"]), 0.2)               # leaving
            self.assertFalse(at(120)[1])                                     # gone
            half = float(at(24 + n_in // 2)[0]["opacity"])
            self.assertTrue(0.3 < half < 0.7)                                # a smooth step between

    def test_slide_in_moves_from_the_side_and_fades_with_it(self):
        t, shapes = self.make("lower_third", "Ada Lovelace\nMathematician", start=10, seconds=4)
        n_in = t["in_frames"]
        plate, bar, name, role = shapes
        for s in (plate, bar, name, role):
            rest = vector._animate(s, 10 + n_in)["x"]
            self.assertAlmostEqual(vector._animate(s, 10)["x"], rest - 0.10 * SHOT["width"], delta=0.02)   # starts a tenth of the width left
            self.assertEqual(vector._animate(s, 10 + n_in + 5)["x"], rest)
            self.assertLess(abs(vector._animate(s, 10 + n_in // 2)["x"] - rest), 0.10 * SHOT["width"] * 0.5)   # eases out: more than half way
        t2, shapes2 = self.make("lower_third", "Ada", start=10, seconds=4, side="top", **{"in": "slide", "out": "none"})
        self.assertEqual(vector._animate(shapes2[2], 10)["y"], shapes2[2]["y"] - 0.12 * SHOT["height"])
        self.assertNotIn("x", shapes2[2]["keys"])

    def test_type_on_reveals_a_character_every_so_often_line_after_line(self):
        t, shapes = self.make("caption", "Hello there\nand goodbye", start=0, seconds=4, **{"in": "type"})
        a, b = self.blocks(shapes)
        total, n_in = len(a["text"]) + len(b["text"]), t["in_frames"]
        shown = lambda s, f: int(vector._animate(s, f)["reveal"] + 1e-9)   # noqa: E731
        self.assertEqual((shown(a, 0), shown(b, 0)), (0, 0))
        self.assertEqual((shown(a, n_in), shown(b, n_in)), (len(a["text"]), len(b["text"])))   # all of it, when typing is done
        for f in range(0, n_in + 1):
            want = math.floor(total * f / n_in + 1e-9)
            self.assertEqual(shown(a, f) + shown(b, f), min(total, want), f)   # one steady speed over both lines
            self.assertTrue(shown(b, f) == 0 or shown(a, f) == len(a["text"]), f)   # the second line waits for the first
        self.assertTrue(all("reveal" in s for s in (a, b)))

    def test_a_credits_roll_climbs_at_one_speed_through_the_frame(self):
        text = "# Cast\n" + "\n".join(f"Person number {i}" for i in range(24)) + "\n\n# Made with Animator\nImage generation"
        t, shapes = self.make("end_credits", text)
        H, lines = SHOT["height"], self.blocks(shapes)
        t0, t1, bh = t["start"], t["end"], t["info"]["roll"]["block_height"]
        speed = (H + bh) / (t1 - t0)
        self.assertEqual(len(lines), 27)
        for line in (lines[0], lines[13], lines[-1]):
            ys = [line_y(line, f) for f in range(t0, t0 + 6)]
            self.assertTrue(all(abs((b - a) + speed) < 1e-3 for a, b in zip(ys, ys[1:])), ys)   # the same step every frame, upward
            self.assertAlmostEqual(line_y(line, t0) - line_y(line, t1), H + bh, delta=0.01)    # the whole way through the frame
        first, last = lines[0], lines[-1]
        top = line_y(first, t0) - first["font_size"] * 1.4 / 2                                  # the block's top at t0 ...
        self.assertAlmostEqual(top, H, delta=0.01)                                              # ... sits on the frame's bottom edge
        bottom = line_y(last, t1) + last["font_size"] * 1.4 / 2
        self.assertAlmostEqual(bottom, 0, delta=0.01)                                           # and its bottom on the top edge at t1
        # a line is a shape exactly while it can be on the picture, and fades in the bands at the top and the bottom
        for f in range(t0, t1, 7):
            for line in lines:
                s, shown = anim(line, f)
                y, half = float(s["y"]) - titles.BASELINE * line["font_size"], line["font_size"] * 0.75
                if -half * 0.99 < y < H + half * 0.99:
                    self.assertTrue(vector._visible(s, f), (f, y))
                if shown:
                    self.assertTrue(-line["font_size"] < y < H + line["font_size"])
                if shown and 0.12 * H < y < 0.88 * H:
                    self.assertEqual(float(s["opacity"]), 1.0)
                if y > H + half or y < -half:
                    self.assertTrue(float(s["opacity"]) <= 0.0 + 1e-9 or not vector._visible(s, f))
        for f in (t0 + 5, (t0 + t1) // 2):
            self.assertLess(sum(anim(line, f)[1] for line in lines), 20)                         # only the lines in the picture are drawn

    def test_a_roll_takes_its_length_from_seconds_and_says_when_the_shot_is_too_short(self):
        short = {**SHOT, "duration": 72}
        t, _ = titles.make("end_credits", "# Cast\nBob\nEve", short)
        self.assertGreater(t["end"], short["duration"])                     # a roll is never squeezed into a shot that is too short ...
        self.assertIn("shot", t["info"]["warning"])                         # ... it says so
        t, _ = titles.make("end_credits", "# Cast\nBob\nEve", {**SHOT, "duration": 1000}, {"seconds": 30})
        self.assertEqual((t["start"], t["end"]), (0, 720))
        self.assertNotIn("warning", t["info"])
        t, _ = titles.make("end_credits", "# Cast\nBob\nEve", {**SHOT, "duration": 1000}, {"seconds": 3})
        self.assertIn("fast", t["info"]["warning"])
        comfortable = t["info"]["roll"]["comfortable_frames"]
        t, _ = titles.make("end_credits", "# Cast\nBob\nEve", {**SHOT, "duration": 1000}, {"end": comfortable})
        self.assertNotIn("warning", t["info"])
        self.assertAlmostEqual(t["info"]["roll"]["px_per_second"], titles.ROLL_SPEED * SHOT["height"], delta=1.5)

    def test_a_crawl_crosses_the_frame_on_a_band_at_one_speed(self):
        t, shapes = self.make("caption", "Breaking news\nSomething happened", motion="crawl", start=0, seconds=6)
        band, line = shapes
        W = SHOT["width"]
        self.assertEqual((band["type"], band["x"], band["w"]), ("rect", 0, W))
        self.assertEqual((line["align"], line["text"].count("•")), ("left", 1))
        bw = t["info"]["block"][2]
        self.assertEqual(vector._animate(line, 0)["x"], W)
        self.assertAlmostEqual(vector._animate(line, 144)["x"], -bw, delta=0.01)
        xs = [vector._animate(line, f)["x"] for f in range(10)]
        self.assertTrue(all(abs((a - b) - (W + bw) / 144) < 1e-3 for a, b in zip(xs, xs[1:])))
        self.assertEqual(t["style"]["box"]["kind"], "band")                  # a crawl gets a band to be readable on

    def test_revising_keeps_what_was_not_changed(self):
        t, _ = self.make("lower_third", "Ada\nMathematician", start=24, seconds=3)
        same, _ = titles.revise(t, {"text": "Ada Lovelace\nMathematician"}, SHOT)
        self.assertEqual((same["start"], same["end"], same["style"]), (24, 96, t["style"]))
        moved, _ = titles.revise(t, {"start": 48}, SHOT)
        self.assertEqual((moved["start"], moved["end"]), (48, 120))        # moved, not resized
        longer, _ = titles.revise(t, {"end": 200}, SHOT)
        self.assertEqual((longer["start"], longer["end"]), (24, 200))
        clipped, _ = titles.revise(t, {"end": 5000}, SHOT)
        self.assertEqual(clipped["end"], SHOT["duration"])                 # never past the shot
        card, shapes = titles.revise(t, {"template": "title_card"}, SHOT)
        self.assertEqual((card["text"], card["start"], card["end"], card["style"]["anchor"]), (t["text"], 24, 96, "mc"))
        self.assertFalse(any(s["type"] == "rect" for s in shapes))          # restyled: no plate any more
        big, _ = titles.revise(t, {"style": {"size": 9, "color": "#ff0000"}}, SHOT)
        self.assertEqual((big["style"]["size"], big["style"]["color"], big["style"]["anchor"]), (9, "#ff0000", "bl"))
        tiny, _ = titles.revise(t, {"seconds": 0.25, "in_frames": 99, "out_frames": 99}, SHOT)
        self.assertLessEqual(tiny["in_frames"] + tiny["out_frames"], tiny["end"] - tiny["start"])   # fades fit inside

    def test_switching_kind_keeps_the_time_it_shows_unless_a_roll_is_involved(self):
        t, _ = self.make("lower_third", "Ada", start=24, seconds=5)               # 120 frames: more than a title card's own 3 s
        card, _ = titles.revise(t, {"template": "title_card"}, SHOT)
        self.assertEqual((card["start"], card["end"]), (24, 144))
        roll, _ = titles.revise(t, {"template": "end_credits", "text": "# Cast\nBob"}, SHOT)   # a roll takes the length its words need
        self.assertEqual(roll["motion"], "roll")
        self.assertEqual(roll["end"] - roll["start"], roll["info"]["roll"]["comfortable_frames"])
        back, _ = titles.revise(roll, {"template": "caption"}, SHOT)               # and leaving one gives the new kind its own length
        self.assertEqual((back["motion"], back["end"] - back["start"]), (None, round(titles.reading_seconds(back["text"]) * 24)))

    def test_a_huge_text_is_refused_and_a_huge_word_is_cut_quickly(self):
        measure = titles._measure_fn(*fonts.resolve("sans", 400), 30)
        began = time.perf_counter()
        pieces = titles.wrap("w" * 12000, 400, measure)
        self.assertLess(time.perf_counter() - began, 3)
        self.assertEqual("".join(pieces), "w" * 12000)
        self.assertTrue(all(measure(p) <= 400 or len(p) == 1 for p in pieces))
        with self.assertRaisesRegex(titles.TitleError, "a lot of text"):
            self.make("caption", "word " * 5000)
        with self.assertRaisesRegex(titles.TitleError, "too many lines"):
            self.make("end_credits", "\n".join(f"Person {i}" for i in range(900)))

    def test_bad_requests_are_explained(self):
        t, _ = self.make("caption", "Words")
        for changes, word in (({"style": {"color": "chartreuse-ish"}}, "color"), ({"style": {"anchor": "up"}}, "anchor"),
                              ({"style": {"nonsense": 1}}, "unknown style"), ({"style": {"size": "big"}}, "size"),
                              ({"style": "huge"}, "style"), ({"in": "spin"}, "in is one of"), ({"motion": "orbit"}, "motion"),
                              ({"start": 9999}, "after the end"), ({"colour": 1}, "unknown title setting"), ({"text": "  "}, "no words"),
                              ({"style": {"shadow": "dramatic"}}, "shadow"), ({"style": {"box": 7}}, "box")):
            with self.assertRaisesRegex(titles.TitleError, word):
                titles.revise(t, changes, SHOT)
        self.assertRaisesRegex(titles.TitleError, "unknown template", titles.make, "poster", "x", SHOT)
        self.assertRaisesRegex(titles.TitleError, "credits are empty", titles.make, "end_credits", " ", SHOT)

    def test_fonts_are_resolved_to_installed_families_and_weights(self):
        t, shapes = self.make("title_card", "Words", style={"font": "no such family", "weight": 650})
        family, weight = fonts.resolve(None, 650)
        self.assertEqual((t["style"]["font"], t["style"]["weight"]), (family, weight))
        self.assertEqual((shapes[0]["font"], shapes[0]["weight"]), (family, weight))
        looked, _ = self.make("title_card", "Words", style={"font": "mono"})
        self.assertEqual(looked["style"]["font"], fonts.look_family("mono") or fonts.resolve("mono")[0])

    def test_styles_given_as_words_become_settings(self):
        t, shapes = self.make("title_card", "Words", style={"outline": "thick", "shadow": "hard", "box": "band", "caps": True})
        self.assertEqual(t["style"]["outline"]["width"], 0.09)
        self.assertEqual((t["style"]["shadow"]["blur"], t["style"]["box"]["kind"]), (0.0, "band"))
        band, text = shapes
        self.assertEqual((band["x"], band["w"]), (0, SHOT["width"]))
        self.assertEqual((text["text"], text["stroke_width"] >= 1, text["shadow"]["blur"]), ("WORDS", True, 0))
        none, _ = titles.revise(t, {"style": {"outline": "none", "shadow": None, "box": "none"}}, SHOT)
        self.assertEqual((none["style"]["outline"], none["style"]["shadow"], none["style"]["box"]), (None, None, None))

    def test_pixels_follow_the_timing(self):
        """Rendered with the real renderer: nothing before the title, words while it shows, nothing after."""
        t, shapes = self.make("title_card", "Words in the middle", start=48, seconds=3, style={"shadow": None})
        layer = {"shapes": shapes, "step": 1}
        draw = lambda f: vector.render_shapes(layer, f, 1920, 1080, 24, scale=0.5)   # noqa: E731
        self.assertIsNone(draw(47).getbbox())
        self.assertIsNone(draw(48).getbbox())                                # first frame of a fade: clear
        full = draw(48 + t["in_frames"] + 2).getchannel("A").getbbox()
        self.assertIsNotNone(full)
        self.assertAlmostEqual((full[0] + full[2]) / 2, 480, delta=3)         # centered
        self.assertAlmostEqual((full[1] + full[3]) / 2, 270, delta=8)
        self.assertIsNone(draw(48 + 72).getbbox())                            # the frame it ends before


# The studio ---------------------------------------------------------------------------------------------------------------
class StudioCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.studio = server.build(cls.tmp.name, start_engine=False)

    @classmethod
    def tearDownClass(cls):
        for handle in (getattr(cls.studio.store, "_db", None), getattr(cls.studio.bus, "_log", None)):
            if handle:
                handle.close()
        cls.tmp.cleanup()

    def film(self, name="Film", seconds=4, **kw):
        project = self.studio.create_project(name, width=960, height=540, fps=24, **kw)
        shot = self.studio.create_shot(project["id"], "One", duration=round(seconds * 24))
        return project, shot


class StudioTitlesTest(StudioCase):
    def test_a_title_is_a_vector_layer_with_its_source_and_its_shapes(self):
        _, shot = self.film()
        layer = self.studio.add_title(shot["id"], "lower_third", "Ada Lovelace\nMathematician", start=12, seconds=2)
        self.assertEqual((layer["kind"], layer["parallax"], layer["name"]), ("vector", 0.0, "Lower third: Ada Lovelace"))
        self.assertEqual((layer["title"]["start"], layer["title"]["end"]), (12, 60))
        self.assertEqual(layer["shapes"][-1]["text"], "Mathematician")
        stored = self.studio.shot(shot["id"])
        self.assertEqual(stored["layers"][-1]["id"], layer["id"])           # on top of the stack
        self.assertEqual(self.studio.shot_summary(shot["id"])["layers"][-1]["title"]["text"], "Ada Lovelace\nMathematician")

    def test_updating_rebuilds_the_shapes_and_the_name_follows_unless_it_was_renamed(self):
        _, shot = self.film()
        layer = self.studio.add_title(shot["id"], "title_card", "First words")
        again = self.studio.update_title(shot["id"], layer["id"], {"text": "Second words", "style": {"size": 9}})
        self.assertEqual((again["name"], again["shapes"][0]["text"]), ("Title card: Second words", "Second words"))
        self.assertEqual(again["shapes"][0]["font_size"], round(0.09 * 540))
        self.studio.update_layer(shot["id"], layer["id"], {"name": "My own name"})
        self.studio.update_title(shot["id"], layer["id"], {"text": "Third"})
        self.assertEqual(self.studio.shot(shot["id"])["layers"][-1]["name"], "My own name")
        with self.assertRaisesRegex(studio.StudioError, "start"):
            self.studio.update_title(shot["id"], layer["id"], {"start": 5000})
        with self.assertRaisesRegex(studio.StudioError, "not a title"):
            self.studio.update_title(shot["id"], shot["layers"][0]["id"], {"text": "x"})

    def test_a_titles_shapes_are_not_edited_by_hand(self):
        _, shot = self.film()
        layer = self.studio.add_title(shot["id"], "title_card", "Words")
        with self.assertRaisesRegex(studio.StudioError, "title_update"):
            self.studio.update_layer(shot["id"], layer["id"], {"shapes": []})
        with self.assertRaisesRegex(studio.StudioError, "title_add"):
            self.studio.add_layer(shot["id"], "vector", "x", title={"template": "caption"})
        faded = self.studio.update_layer(shot["id"], layer["id"], {"opacity": 0.5, "blend": "screen"})   # the usual layer settings still work
        self.assertEqual((faded["opacity"], faded["blend"]), (0.5, "screen"))
        self.studio.set_layer_key(shot["id"], layer["id"], "x", 0, 0)
        self.studio.set_layer_key(shot["id"], layer["id"], "x", 10, 100)
        self.studio.delete_layer(shot["id"], layer["id"])
        self.assertEqual([l["kind"] for l in self.studio.shot(shot["id"])["layers"]], ["background"])

    def test_a_person_edit_is_recorded_with_its_reason(self):
        _, shot = self.film()
        self.studio.set_why("the name should read first")
        layer = self.studio.add_title(shot["id"], "lower_third", "Ada", by="user")
        self.studio.update_title(shot["id"], layer["id"], {"text": "Ada Lovelace"}, by="user")
        acts = [a for a in self.studio.recent_actions(0) if a["shot_id"] == shot["id"]]
        self.assertEqual([a["layer_id"] for a in acts[-2:]], [layer["id"]] * 2)
        self.assertEqual(acts[-1]["why"], "the name should read first")
        self.studio.set_why("")

    def test_titles_render_in_the_composite_and_the_export(self):
        _, shot = self.film(seconds=3)
        self.studio.add_title(shot["id"], "title_card", "Rendered", start=0, seconds=3, style={"shadow": None, "size": 12})
        current = self.studio.shot(shot["id"])
        rows = lambda f: np.asarray(compose.render_frame(self.studio.store, current, f, mode="final")).max(axis=(1, 2))   # noqa: E731
        self.assertEqual(int(rows(0).max()), 0)                                   # the first frame of the fade: black
        lit = np.nonzero(rows(30) > 100)[0]
        self.assertTrue(len(lit) and abs((lit.min() + lit.max()) / 2 - 270) < 12, lit)   # words around the middle of 540
        self.studio.update_layer(shot["id"], current["layers"][-1]["id"], {"visible": False})
        self.assertEqual(int(np.asarray(compose.render_frame(self.studio.store, self.studio.shot(shot["id"]), 30, mode="final")).max()), 0)

    def test_a_title_ignores_the_camera_move(self):
        _, shot = self.film(seconds=3)
        self.studio.add_title(shot["id"], "title_card", "Fixed", start=0, seconds=3, style={"shadow": None})
        current = self.studio.shot(shot["id"])
        before = np.asarray(compose.render_frame(self.studio.store, current, 40, mode="final")).copy()
        self.studio.set_camera_key(shot["id"], 0, {"zoom": 1.0, "pan_x": 0})
        self.studio.set_camera_key(shot["id"], 60, {"zoom": 2.0, "pan_x": 300, "rotation": 15})
        after = np.asarray(compose.render_frame(self.studio.store, self.studio.shot(shot["id"]), 40, mode="final"))
        self.assertTrue((before == after).all())                                   # parallax 0: pinned to the screen

    def test_preview_saves_nothing_and_shows_a_new_title_once_it_has_come_in(self):
        _, shot = self.film(seconds=5)
        r = self.studio.preview_title(shot["id"], template="lower_third", text="Ada\nRole", frame=60)
        self.assertEqual(len(self.studio.shot(shot["id"])["layers"]), 1)             # nothing was added
        t = r["title"]
        self.assertTrue(t["start"] < 60 < t["end"])
        s, shown = anim(r["shapes"][-1], 60)
        self.assertTrue(shown and float(s["opacity"]) == 1.0)                        # fully there at the playhead
        layer = self.studio.add_title(shot["id"], "title_card", "Words", start=10, seconds=3)
        before = json.dumps(layer["shapes"])
        r = self.studio.preview_title(shot["id"], layer_id=layer["id"], text="Other words")
        self.assertEqual(r["shapes"][0]["text"], "Other words")
        self.assertEqual(r["title"]["start"], 10)                                     # an existing title keeps its timing
        self.assertEqual(json.dumps(self.studio.shot(shot["id"])["layers"][-1]["shapes"]), before)
        with self.assertRaisesRegex(studio.StudioError, "words"):
            self.studio.preview_title(shot["id"], template="caption", text=" ")


class CreditsTest(StudioCase):
    def cast(self, shot_id, name, voice=None, kind="character", parents=None):
        asset = self.studio.create_asset(kind, name, f"{name} description")
        if voice or parents:
            asset = self.studio.store.get("assets", asset["id"])
            asset.update({k: v for k, v in (("voice", {"name": voice} if voice else None), ("parents", parents)) if v})
            self.studio.store.put("assets", asset)
        self.studio.add_cast(shot_id, asset["id"])
        return asset

    def setUp(self):
        self.studio.update_settings({"credits_name": "Jarrod C", "credits_roles": ["Director", "Animator"]}, "user")

    def test_the_credits_list_the_person_the_cast_their_voices_and_the_tools(self):
        project, shot = self.film("Credited")
        bob = self.cast(shot["id"], "Bob", voice="Rachel")
        eve = self.cast(shot["id"], "Eve")
        suit = self.cast(shot["id"], "Bob in uniform A", kind="composite", parents=[bob["id"]])   # the same person, dressed
        shot2 = self.studio.create_shot(project["id"], "Two", duration=24)
        self.studio.add_cast(shot2["id"], eve["id"])                                             # appearing twice is one credit
        text, notes = self.studio.credits_text(project["id"])
        self.assertEqual(text.split("\n\n")[0], "# Director · Animator\nJarrod C")
        self.assertIn("# Characters\nBob — voiced by Rachel\nEve", text)
        self.assertEqual(text.count("Bob"), 1)                                                    # not "Bob in uniform A" as well
        self.assertTrue(text.endswith("# Made with Animator\nImage generation — Codex\nDirection — Claude\nVoices and sound — ElevenLabs"))
        self.assertEqual(notes, [])
        self.assertEqual(titles.parse("end_credits", text)[0]["text"], "Director · Animator")   # and it parses

    def test_no_voices_no_sound_credit_and_music_comes_from_the_project(self):
        project, shot = self.film("Quiet")
        self.cast(shot["id"], "Mute")
        text, _ = self.studio.credits_text(project["id"])
        self.assertNotIn("ElevenLabs", text)
        self.assertNotIn("# Music", text)
        project["music"] = ['"Dusk" — A. Composer', {"title": "Dawn", "artist": "B. Player"}]
        self.studio.store.put("projects", project)
        text, _ = self.studio.credits_text(project["id"])
        self.assertIn('# Music\n"Dusk" — A. Composer\nDawn — B. Player', text)
        self.assertIn("ElevenLabs", text)

    def test_sound_made_for_the_film_is_credited(self):
        """Cues with an approved take (shot.audio, animator/audio.py) credit the sound: music gets its own line, any sound the tool line."""
        project, shot = self.film("Heard")
        self.cast(shot["id"], "Mute")
        doc = self.studio.store.get("shots", shot["id"])
        doc["audio"] = [{"kind": "dialog", "text": "Hello"},                                                # no take yet: no credit
                        {"kind": "music", "text": "rain on a piano", "take": {"job": "j1"}}]                # a take that is not approved
        self.studio.store.put("shots", doc)
        text, _ = self.studio.credits_text(project["id"])
        self.assertNotIn("ElevenLabs", text)
        doc["audio"][1]["take"] = {"job": "j1", "blob": "abc123"}
        self.studio.store.put("shots", doc)
        text, _ = self.studio.credits_text(project["id"])
        self.assertIn("# Music\nMade with ElevenLabs Music", text)
        self.assertTrue(text.endswith("Voices and sound — ElevenLabs"))
        doc["audio"] = [{"kind": "sfx", "text": "door", "take": {"blob": "abc123"}}]
        self.studio.store.put("shots", doc)
        text, _ = self.studio.credits_text(project["id"])
        self.assertNotIn("# Music", text)                                                                 # an effect is sound, not music
        self.assertTrue(text.endswith("Voices and sound — ElevenLabs"))

    def test_without_a_name_the_credits_say_what_is_missing(self):
        self.studio.update_settings({"credits_name": ""}, "user")
        project, _ = self.film("Nameless")
        text, notes = self.studio.credits_text(project["id"])
        self.assertTrue(text.startswith("# Made with Animator"))
        self.assertTrue(any("name" in n for n in notes))
        self.assertTrue(any("No characters" in n for n in notes))

    def test_the_name_and_roles_belong_to_the_person(self):
        with self.assertRaises(studio.Forbidden):
            self.studio.update_settings({"credits_name": "Someone else"}, "claude")
        with self.assertRaises(studio.Forbidden):
            self.studio.update_settings({"credits_roles": ["Star"]}, "codex")
        s = self.studio.update_settings({"credits_name": "  Jarrod C  ", "credits_roles": "Director, Writer , ,Animator"}, "user")
        self.assertEqual((s["credits_name"], s["credits_roles"]), ("Jarrod C", ["Director", "Writer", "Animator"]))
        self.assertEqual(self.studio.settings()["credits_roles"], ["Director", "Writer", "Animator"])
        with self.assertRaises(studio.StudioError):
            self.studio.update_settings({"credits_roles": 5}, "user")

    def test_generating_credits_makes_a_final_shot_with_a_roll_as_long_as_it_needs(self):
        project, shot = self.film("Rolled")
        self.cast(shot["id"], "Bob", voice="Rachel")
        r = self.studio.generate_credits(project["id"])
        self.assertEqual(self.studio.project(project["id"])["shots"][-1], r["shot_id"])
        end = self.studio.shot(r["shot_id"])
        self.assertEqual(end["name"], "End credits")
        self.assertEqual([l["kind"] for l in end["layers"]], ["vector"])                       # over black: no background layer
        title = end["layers"][0]["title"]
        self.assertEqual((title["template"], title["motion"], title["start"]), ("end_credits", "roll", 0))
        self.assertEqual(end["duration"], title["end"])                                        # the shot is as long as the roll
        self.assertNotIn("warning", title["info"])
        self.assertEqual(r["text"], title["text"])
        self.assertEqual(r["notes"], [])
        with self.assertRaisesRegex(studio.StudioError, "already has end credits"):
            self.studio.generate_credits(project["id"])
        again = self.studio.generate_credits(project["id"], replace=True)
        self.assertEqual(again["shot_id"], r["shot_id"])
        self.assertEqual(len(self.studio.project(project["id"])["shots"]), 2)                  # no second credits shot
        self.assertEqual(len(self.studio.shot(r["shot_id"])["layers"]), 1)

    def test_regenerating_fits_the_roll_to_the_new_list_and_the_shot_to_the_roll(self):
        project, shot = self.film("Regrow")
        r = self.studio.generate_credits(project["id"])
        first = self.studio.shot(r["shot_id"])["duration"]
        for i in range(30):
            self.cast(shot["id"], f"Extra number {i}")
        self.studio.generate_credits(project["id"], replace=True)
        grown = self.studio.shot(r["shot_id"])
        title = grown["layers"][0]["title"]
        self.assertGreater(grown["duration"], first * 1.5)                                    # a longer list takes longer to roll
        self.assertEqual(grown["duration"], title["end"])                                     # and the shot that holds only it grows
        self.assertNotIn("warning", title["info"])
        self.assertAlmostEqual(title["info"]["roll"]["px_per_second"], titles.ROLL_SPEED * 540, delta=2)   # at the comfortable speed again

    def test_credits_can_go_in_a_shot_the_person_picks_with_their_own_words_and_length(self):
        project, shot = self.film("Chosen", seconds=40)
        r = self.studio.generate_credits(project["id"], shot["id"], seconds=30, text="# Thanks\nEveryone")
        self.assertEqual((r["shot_id"], r["text"], r["seconds"]), (shot["id"], "# Thanks\nEveryone", 30))
        other_project, other_shot = self.film("Elsewhere")
        with self.assertRaisesRegex(studio.StudioError, "not in this project"):
            self.studio.generate_credits(project["id"], other_shot["id"])

    def test_title_add_makes_the_list_from_the_project_when_given_no_words(self):
        project, shot = self.film("Empty words", seconds=60)
        self.cast(shot["id"], "Zed")
        layer = self.studio.add_title(shot["id"], "end_credits")
        self.assertIn("# Characters\nZed", layer["title"]["text"])
        self.assertEqual(layer["title"]["motion"], "roll")
        with self.assertRaisesRegex(studio.StudioError, "no words"):
            self.studio.add_title(shot["id"], "caption", "  ")

    def test_the_preview_of_credits_brings_the_generated_list_and_its_notes(self):
        self.studio.update_settings({"credits_name": ""}, "user")
        project, shot = self.film("Preview credits")
        r = self.studio.preview_title(shot["id"], template="end_credits", frame=0)
        self.assertIn("# Made with Animator", r["title"]["text"])
        self.assertTrue(r["notes"])


# HTTP ---------------------------------------------------------------------------------------------------------------------
class HttpTitlesTest(StudioCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        server.Handler.studio = cls.studio
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.httpd.daemon_threads = True
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        super().tearDownClass()

    def call(self, method, path, body=None, why=None, agent="user"):
        req = urllib.request.Request(self.url + path, method=method, data=json.dumps(body or {}).encode(),
                                     headers={"Content-Type": "application/json", "X-Animator-Agent": agent})
        if why:
            req.add_header("X-Animator-Why", urllib.parse.quote(why))
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    def test_the_catalogs(self):
        code, templates = self.call("GET", "/api/title-templates")
        self.assertEqual(code, 200)
        self.assertEqual([t["id"] for t in templates], list(titles.TEMPLATES))
        for t in templates:
            self.assertTrue(t["hint"] and t["fields"] and all(f["label"] and f["hint"] for f in t["fields"]), t["id"])   # every control explains itself
            self.assertEqual(t["style"]["font"], fonts.resolve(titles.TEMPLATES[t["id"]]["style"]["font"])[0])
        code, catalog = self.call("GET", "/api/fonts")
        self.assertEqual(code, 200)
        self.assertEqual([x["id"] for x in catalog["looks"]], list(fonts.LOOKS))
        self.assertTrue(catalog["default"])

    def test_the_person_gives_a_reason_for_a_title_edit_and_an_agent_does_not(self):
        project, shot = self.film("Http")
        path = f"/api/shots/{shot['id']}/titles"
        code, body = self.call("POST", path, {"template": "caption", "text": "Hi"})
        self.assertEqual(code, 428, body)
        code, layer = self.call("POST", path, {"template": "caption", "text": "Hi", "start": 6, "seconds": 2}, why="she greets him")
        self.assertEqual((code, layer["title"]["start"], layer["title"]["end"]), (200, 6, 54))
        self.assertEqual(self.call("PATCH", f"{path}/{layer['id']}", {"text": "Hello"})[0], 428)
        code, layer = self.call("PATCH", f"{path}/{layer['id']}", {"text": "Hello", "in": "type"}, why="typed out is nicer")
        self.assertEqual((code, layer["title"]["in"], layer["shapes"][-1]["text"]), (200, "type", "Hello"))
        self.assertIn("reveal", layer["shapes"][-1])
        code, layer2 = self.call("POST", path, {"template": "title_card", "text": "Agent made"}, agent="claude")
        self.assertEqual(code, 200)
        self.assertEqual(self.call("DELETE", f"/api/shots/{shot['id']}/layers/{layer2['id']}")[0], 428)
        self.assertEqual(self.call("POST", "/api/titles/preview", {"shot_id": shot["id"], "template": "caption", "text": "Just looking"})[0], 200)   # no reason to look
        self.assertEqual(len(self.studio.shot(shot["id"])["layers"]), 3)
        self.assertTrue(server.is_edit("POST", path))
        self.assertTrue(server.is_edit("PATCH", f"{path}/lyr_1"))
        self.assertFalse(server.is_edit("POST", "/api/titles/preview"))

    def test_mistakes_come_back_as_plain_messages(self):
        project, shot = self.film("Mistakes")
        path = f"/api/shots/{shot['id']}/titles"
        for body, word in (({"template": "poster", "text": "x"}, "unknown template"), ({"template": "caption", "text": "x", "style": {"anchor": "up"}}, "anchor"),
                           ({"template": "caption", "text": ""}, "no words"), ({"template": "caption", "text": "x", "colour": 1}, "unknown title setting")):
            code, err = self.call("POST", path, body, agent="claude")
            self.assertEqual(code, 400, body)
            self.assertIn(word, err["error"])
            self.assertNotIn("bad request", err["error"])

    def test_credits_over_http(self):
        project, shot = self.film("Http credits")
        code, r = self.call("POST", f"/api/projects/{project['id']}/credits", {"seconds": 20}, agent="claude")
        self.assertEqual((code, r["seconds"]), (200, 20))
        code, err = self.call("POST", f"/api/projects/{project['id']}/credits", {}, agent="claude")
        self.assertEqual(code, 400)
        self.assertIn("replace", err["error"])
        code, r2 = self.call("POST", f"/api/projects/{project['id']}/credits", {"replace": True, "text": "# Thanks\nAll of you"}, agent="claude")
        self.assertEqual((code, r2["text"]), (200, "# Thanks\nAll of you"))
        self.assertEqual(self.call("PATCH", "/api/settings", {"credits_name": "Hacker"}, agent="claude")[0], 403)
        self.assertEqual(self.call("PATCH", "/api/settings", {"credits_name": "Jarrod C"})[0], 200)


# The browser twin ---------------------------------------------------------------------------------------------------------
BROWSER = r"""
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const dir = process.env.WEB_JS;
const V = await import(pathToFileURL(`${dir}/stage-vector.js`).href);
const T = await import(pathToFileURL(`${dir}/titles.js`).href);
const spec = JSON.parse(readFileSync(0, 'utf8'));
const metrics = spec.metrics || {};

// A canvas that writes down what drawShapes asks of it. Text metrics come from the test (Pillow's), so both sides measure alike.
let calls = [], asked = new Set();
function makeCtx(name) {
  const c = {
    name, font: '10px sans-serif', textAlign: 'start', textBaseline: 'alphabetic', fillStyle: '#000000', strokeStyle: '#000000', lineWidth: 1,
    lineJoin: 'miter', lineCap: 'butt', globalAlpha: 1, globalCompositeOperation: 'source-over', filter: 'none', imageSmoothingEnabled: true,
    _stack: [], _m: [1, 0, 0, 1, 0, 0],
    save() { this._stack.push({ ...Object.fromEntries(['font', 'textAlign', 'fillStyle', 'strokeStyle', 'lineWidth', 'globalAlpha', 'filter', 'lineJoin', 'lineCap', 'fontKerning', 'letterSpacing'].map((k) => [k, this[k]])), m: [...this._m] }); },
    restore() { const s = this._stack.pop(); if (s) { const { m, ...rest } = s; Object.assign(this, rest); this._m = m; } },
    getTransform() { const m = this._m; return { a: m[0], b: m[1], c: m[2], d: m[3], e: m[4], f: m[5] }; },
    setTransform(a, b, cc, d, e, f) { this._m = [a, b, cc, d, e, f]; },
    measureText(text) {
      asked.add(JSON.stringify([this.font, text]));
      const m = metrics[JSON.stringify([this.font, text])] || [0, 0, 0];
      return { width: m[0], fontBoundingBoxAscent: m[1], fontBoundingBoxDescent: m[2] };
    },
    fillText(text, x, y) { calls.push({ op: 'fillText', ctx: this.name, text, x, y, font: this.font, align: this.textAlign, fill: this.fillStyle, alpha: this.globalAlpha, filter: this.filter, kerning: this.fontKerning, spacing: this.letterSpacing }); },
    strokeText(text, x, y) { calls.push({ op: 'strokeText', ctx: this.name, text, x, y, font: this.font, align: this.textAlign, stroke: this.strokeStyle, lineWidth: this.lineWidth, alpha: this.globalAlpha, filter: this.filter, kerning: this.fontKerning, spacing: this.letterSpacing }); },
    drawImage(src) { calls.push({ op: 'drawImage', ctx: this.name, from: src.name, alpha: this.globalAlpha }); },
    createRadialGradient() { return { addColorStop() {} }; },
  };
  for (const n of ['beginPath', 'rect', 'clip', 'fill', 'stroke', 'fillRect', 'moveTo', 'lineTo', 'closePath', 'arcTo', 'ellipse', 'clearRect', 'translate', 'scale', 'quadraticCurveTo', 'bezierCurveTo']) c[n] = () => {};
  return c;
}
globalThis.document = { createElement: () => { const el = { name: 'scratch', width: 0, height: 0, getContext() { return (el._ctx ||= makeCtx('scratch')); } }; return el; } };

const out = { cases: [], numbers: [], helpers: {}, fonts: [] };
for (const c of spec.cases) {
  calls = [];
  const g = makeCtx('main');
  V.drawShapes(g, { shapes: [c.shape], step: 1 }, c.f, c.W, c.H);
  out.cases.push(calls);
  for (const name of spec.fields) {
    let v = null;
    try { v = V.numAt(c.shape, name, -12345, c.f); } catch { v = 'error'; }
    out.numbers.push(v);
  }
}
out.asked = [...asked].map((x) => JSON.parse(x));
out.fonts = spec.cases.length ? [V.fontCss({ font: 'My "Font"', weight: 700 }, 40), V.fontCss({}, 20), V.fontCss({ weight: 'bold' }, 12), V.fontCss({ font: '  ' }, 12)] : [];
out.reveal = [[0, 5], [0.9, 5], [2.5, 5], [5, 5], [99, 5], [-3, 5]].map(([v, n]) => V.revealCount(v, n));

// titles.js helpers
const tpl = { fields: [{}, {}] };
out.helpers = {
  isTitle: [T.isTitle({ title: {} }), T.isTitle({}), T.isTitle(null)],
  seconds: [T.secondsText(36, 24), T.secondsText(10, 24)],
  toFields: [T.textToFields(tpl, 'Ada\nMathematician'), T.textToFields(tpl, 'Ada'), T.textToFields(tpl, 'a\nb\nc'), T.textToFields({ fields: [{}] }, 'one\ntwo'), T.textToFields(tpl, '')],
  toText: [T.fieldsToText(['Ada', 'Mathematician']), T.fieldsToText(['Ada', '']), T.fieldsToText(['', '']), T.fieldsToText(['x ', ' y  ', '\n'])],
  retime: [T.retime({ start: 10, end: 30 }, 'start', -4, 100), T.retime({ start: 10, end: 30 }, 'start', -40, 100), T.retime({ start: 10, end: 30 }, 'start', 99, 100),
    T.retime({ start: 10, end: 30 }, 'end', 15, 100), T.retime({ start: 10, end: 30 }, 'end', 500, 100), T.retime({ start: 10, end: 30 }, 'end', -99, 100),
    T.retime({ start: 10, end: 30 }, 'move', 5.4, 100), T.retime({ start: 10, end: 30 }, 'move', -50, 100), T.retime({ start: 10, end: 30 }, 'move', 95, 100)],
  part: [T.barPart(100, 100, 300), T.barPart(104, 100, 300), T.barPart(200, 100, 300), T.barPart(299, 100, 300), T.barPart(303, 100, 300), T.barPart(90, 100, 300),
    T.barPart(310, 100, 300), T.barPart(103, 100, 106), T.barPart(104, 100, 106)],
  ask: [T.askSentence({ label: 'Lower third', template: 'lower_third', words: 'Ada Lovelace\nMathematician', startText: '1.5 s', lengthText: '4 s' }),
    T.askSentence({ label: 'Opening title', template: 'opening_title', words: '', wish: 'add opening titles: Blue Hour, a film by me' }),
    T.askSentence({ label: 'End credits', template: 'end_credits', words: '', startText: '0 s' }),
    T.askSentence({ title: 'Opening title: Blue Hour', wish: 'make it bigger' }),
    T.askSentence({ label: 'Opening title', template: 'opening_title', words: 'Blue Hour', wish: 'in gold' })],
};
process.stdout.write(JSON.stringify(out));
"""


@unittest.skipUnless(NODE, "node is not installed")
class BrowserTwinTest(unittest.TestCase):
    """web/js/stage-vector.js draws the same text as animator/vector.py: the same strings, places, sizes, fonts, colors, opacity and
    shadow, shape by shape and frame by frame, on a canvas that records what it is asked. Only the pixels of the letters differ."""

    @classmethod
    def setUpClass(cls):
        cls.shot = {"width": 960, "height": 540, "fps": 24, "duration": 600}
        W, H = 960, 540
        made = []
        add = lambda template, text, **o: made.append(titles.make(template, text, cls.shot, o))   # noqa: E731
        add("opening_title", "Blue Hour\nA film by you", start=6, seconds=4)
        add("lower_third", "Ada Lovelace\nMathematician", start=10, seconds=3)
        add("caption", "I did not expect you here, of all the places on this earth.", start=0, seconds=4, **{"in": "type"},
            style={"outline": "thick", "shadow": "soft", "align": "right"})
        add("title_card", "Three weeks later", start=5, seconds=2, style={"font": "serif", "weight": 400, "shadow": "glow", "caps": True})
        add("end_credits", "# Cast\n" + "\n".join(f"Person {i}" for i in range(14)) + "\n\n# Made with Animator\nCodex", start=0, seconds=20)
        add("caption", "Breaking news\nSomething happened", motion="crawl", start=0, seconds=6)
        add("chapter_card", "Chapter 2\nThe Long Way Home", start=0, seconds=3, **{"in": "type", "out": "slide"})
        cls.cases = [{"shape": {"type": "text", "x": 300, "y": 200, "text": "Legacy line", "font_size": 36, "align": "center",
                                "stroke": "#000000", "stroke_width": 2, "keys": {"x": [{"f": 0, "v": 300}, {"f": 10, "v": 340}]}},
                      "f": f, "W": W, "H": H} for f in (0, 4, 10)]
        for t, shapes in made:
            span = t["end"] - t["start"]
            frames = sorted({t["start"] + k for k in (0, 1, 3, span // 6, span // 3, span // 2, 2 * span // 3, span - 4, span - 1, span)} | {t["start"] - 1})
            frames += [t["start"] + 0.5, t["start"] + span / 7 + 0.25]
            for s in shapes:
                for f in frames:
                    cls.cases.append({"shape": s, "f": f, "W": W, "H": H})
        cls.fields = ["x", "y", "opacity", "reveal", "font_size"]
        first = cls.run_node(None)
        cls.table = {}
        for font, text in first["asked"]:
            cls.table[json.dumps([font, text], separators=(",", ":"), ensure_ascii=False)] = cls.measure(font, text)
        cls.js = cls.run_node(cls.table)

    @classmethod
    def run_node(cls, metrics):
        env = dict(os.environ, WEB_JS=str(ROOT / "web" / "js"))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", BROWSER], env=env, capture_output=True, text=True, timeout=180,
                             input=json.dumps({"cases": cls.cases, "fields": cls.fields, "metrics": metrics}))
        if run.returncode:
            raise AssertionError(f"node could not run the browser twin: {run.stderr.strip()[:1500]}")
        return json.loads(run.stdout)

    @staticmethod
    def face(font):
        """The Pillow face behind a CSS font string like '700 40px "Noto Sans", "DejaVu Sans", ...'."""
        m = re.match(r'(\d+) (\d+)px (?:"((?:[^"\\]|\\.)*)", )?', font)
        weight, size, family = int(m.group(1)), int(m.group(2)), m.group(3)
        return vector._font(size, family, weight)

    @classmethod
    def measure(cls, font, text):
        face = cls.face(font)
        asc, desc = face.getmetrics()
        return [face.getlength(text, features=vector.PLAIN), asc, desc]

    def test_every_text_is_drawn_where_vector_py_draws_it(self):
        compared = drawn = 0
        for case, calls in zip(self.cases, self.js["cases"]):
            s, shown = anim(case["shape"], case["f"])
            ops = vector._ops(s, case["f"], 1, case["W"], case["H"], 1.0) if shown and s["type"] == "text" else []
            fills = [c for c in calls if c["op"] == "fillText"]
            if s["type"] != "text":
                self.assertEqual(fills, [])
                continue
            compared += 1
            self.assertEqual(bool(fills), bool(ops), case["f"])
            if not ops:
                continue
            drawn += 1
            _, x, y, text, face, anchor, align, fill, sw, stroke, shadow = ops[0]
            main = fills[-1]
            self.assertEqual(main["text"], text)
            self.assertEqual(main["align"], align)
            self.assertAlmostEqual(main["x"], x, places=6, msg=(case["f"], text))
            self.assertEqual(main["font"].split(" ")[1], f"{face.size}px")
            self.assertEqual(int(main["font"].split(" ")[0]), int(s.get("weight") or 400))
            if s.get("font"):
                self.assertIn(f'"{s["font"]}"', main["font"])
            else:
                self.assertTrue(main["font"].endswith('"DejaVu Sans", "Liberation Sans", Arial, sans-serif'), main["font"])   # the old default
            self.assertEqual(main["fill"], s.get("fill", "#ffffff"))
            for call in calls:   # plain text, as vector.PLAIN has Pillow set it: the browser must not kern or join letters Pillow keeps apart
                if call["op"] in ("fillText", "strokeText"):
                    self.assertEqual((call["kerning"], call["spacing"]), ("none", "0.0001px"))
            asc, desc = face.getmetrics()
            if s.get("baseline"):
                self.assertAlmostEqual(main["y"], y, places=6)                       # y is the baseline in both
            else:
                self.assertAlmostEqual(main["y"] - (asc - desc) / 2, y, places=6)    # the middle anchor, as the baseline the canvas needs
            grouped = [c for c in calls if c["op"] == "drawImage"]
            effective = grouped[0]["alpha"] if grouped else main["alpha"]
            self.assertAlmostEqual(effective, min(1.0, max(0.0, float(s.get("opacity", 1.0)))), places=9, msg=(case["f"], text))
            strokes = [c for c in calls if c["op"] == "strokeText"]
            self.assertEqual(len(strokes), (2 if shadow else 1) if sw else 0)
            if sw:
                self.assertEqual(strokes[-1]["lineWidth"], 2 * sw)
                self.assertEqual(strokes[-1]["stroke"], stroke_hex(stroke))
            self.assertEqual(len(fills), 2 if shadow else 1)
            if shadow:
                dx, dy, blur, color, opacity = shadow
                sh = fills[0]
                self.assertAlmostEqual(sh["x"], main["x"] + dx, places=9)
                self.assertAlmostEqual(sh["y"], main["y"] + dy, places=9)
                self.assertAlmostEqual(sh["alpha"], main["alpha"] * opacity, places=9)
                self.assertEqual(sh["fill"], "#%02x%02x%02x" % color)
                if blur > 0.01:
                    self.assertAlmostEqual(float(re.fullmatch(r"blur\(([\d.]+)px\)", sh["filter"]).group(1)), blur, places=9)
                else:
                    self.assertEqual(sh["filter"], "none")
        self.assertGreater(compared, 200)
        self.assertGreater(drawn, 100)

    def test_keyed_numbers_are_the_same_on_both_sides(self):
        n = len(self.fields)
        for i, case in enumerate(self.cases):
            s = vector._animate(case["shape"], case["f"])
            for j, name in enumerate(self.fields):
                want, got = s.get(name), self.js["numbers"][i * n + j]
                if want is None:
                    self.assertEqual(got, -12345, (name, case["f"]))
                else:
                    self.assertAlmostEqual(float(want), got, places=9, msg=(name, case["f"], case["shape"].get("text")))

    def test_the_font_string_and_the_typewriters_count(self):
        self.assertEqual(self.js["fonts"][0], '700 40px "My Font", "DejaVu Sans", "Liberation Sans", Arial, sans-serif')
        self.assertEqual(self.js["fonts"][1], '400 20px "DejaVu Sans", "Liberation Sans", Arial, sans-serif')
        self.assertEqual(self.js["fonts"][2], '400 12px "DejaVu Sans", "Liberation Sans", Arial, sans-serif')   # a weight that is not a number
        self.assertEqual(self.js["fonts"][3], '400 12px "DejaVu Sans", "Liberation Sans", Arial, sans-serif')
        self.assertEqual(self.js["reveal"], [0, 0, 2, 5, 5, 0])

    def test_the_helpers_of_the_titles_panel_and_the_timeline(self):
        h = self.js["helpers"]
        self.assertEqual(h["isTitle"], [True, False, False])
        self.assertEqual(h["seconds"], ["1.5 s", "0.42 s"])
        self.assertEqual(h["toFields"], [["Ada", "Mathematician"], ["Ada", ""], ["a", "b\nc"], ["one\ntwo"], ["", ""]])
        self.assertEqual(h["toText"], ["Ada\nMathematician", "Ada", "", "x\n y"])
        self.assertEqual(h["retime"], [{"start": 6, "end": 30}, {"start": 0, "end": 30}, {"start": 29, "end": 30},          # the left end
                                       {"start": 10, "end": 45}, {"start": 10, "end": 100}, {"start": 10, "end": 11},      # the right end
                                       {"start": 15, "end": 35}, {"start": 0, "end": 20}, {"start": 99, "end": 100}])      # moved
        self.assertEqual(h["part"], ["start", "start", "move", "end", "end", None, None, "move", "end"])   # a tiny bar has tiny grips
        ask = h["ask"]
        self.assertEqual(ask[0], "Please add a lower third to this shot: “Ada Lovelace”, “Mathematician”, starting at 1.5 s and lasting 4 s.")
        self.assertEqual(ask[1], "Add opening titles: Blue Hour, a film by me.")
        self.assertEqual(ask[2], "Please make the end credits from this project, starting at 0 s.")
        self.assertEqual(ask[3], "Please change the title “Opening title: Blue Hour”: make it bigger.")
        self.assertEqual(ask[4], "Please add an opening title to this shot: \u201cBlue Hour\u201d. In gold.")


def stroke_hex(rgb):
    return "#%02x%02x%02x" % tuple(rgb)


TIMELINE = r"""
import { pathToFileURL } from 'node:url';
const dir = process.env.WEB_JS;
const M = await import(pathToFileURL(`${dir}/timeline-model.js`).href);
const D = await import(pathToFileURL(`${dir}/timeline-title.js`).href);
const title = { template: 'lower_third', text: 'Ada Lovelace\nMathematician', start: 12, end: 60, in: 'fade', in_frames: 6, out: 'none', out_frames: 0 };
const layer = { id: 'l1', kind: 'vector', name: 'Lower third: Ada Lovelace', visible: true, transform: { base: {}, keys: { x: [{ f: 45, v: 5 }] } }, shapes: [], title };
const plain = { id: 'l2', kind: 'vector', name: 'Effects', visible: true, transform: { base: {}, keys: {} }, shapes: [{ type: 'rect' }] };
const shot = { id: 's', fps: 24, duration: 240, layers: [plain, layer], cast: [], camera: { keys: [] }, camera3d: { keys: [] } };
const model = M.buildModel({ shot, jobs: [], drawings: [], frames: {} });
const geo = new M.Geo(); geo.ppf = 10; geo.duration = 240; geo.viewW = 2600; geo.viewH = 300;
const row = model.rows.find((r) => r.id === 'l1'), flat = model.rows.find((r) => r.id === 'l2');
const yMid = M.RULER_H + row.y + row.h / 2, yFlat = M.RULER_H + flat.y + flat.h / 2;
const at = (frameFloat, y = yMid) => M.hitTest(model, geo, geo.x(frameFloat), y);
const out = {
  parts: [at(12).titlePart, at(12.3).titlePart, at(30).titlePart, at(59.8).titlePart, at(60).titlePart, at(61).titlePart, at(5).titlePart, at(70).titlePart],
  notOnPlain: M.hitTest(model, geo, geo.x(30), yFlat).titlePart || null,
  keyBeatsBar: !!M.hitTest(model, geo, geo.x(45) + geo.ppf / 2, yMid).diamond,
  tip: M.describe(at(30), model, { shot, notes: [] }),
  kinds: [M.kindOf(layer), M.kindOf(plain)], label: M.KIND_LABEL[M.kindOf(layer)],
};
// the bar as drawn: where it starts and ends, and that a drag moves it
const rects = [], texts = [];
const g = new Proxy({ globalAlpha: 1, save() {}, restore() {}, beginPath() {}, fill() {}, stroke() {}, clip() {}, fillRect(x, y, w, h) { rects.push(['fillRect', x, w]); },
  roundRect(x, y, w, h) { rects.push(['roundRect', x, w]); }, rect(x, y, w, h) { rects.push(['rect', x, w]); }, moveTo() {}, lineTo() {},
  createLinearGradient() { return { addColorStop() {} }; }, fillText(t, x) { texts.push([t, x]); }, measureText() { return { width: 40 }; } }, { set(o, k, v) { o[k] = v; return true; } });
const S = { geo, isSelected: () => false, titleDrag: null };
const T = { title: '#2f8f83', text: '#000', font: 'sans-serif', xform: '#999', panel: '#fff' };
const draw = () => { rects.length = 0; texts.length = 0; D.drawTitleBar(g, S, T, row, 0); return { bar: rects.find((r) => r[0] === 'roundRect'), texts: texts.slice() }; };
out.still = draw();
S.titleDrag = { id: 'l1', span: { start: 20, end: 100 } };
out.dragged = draw();
out.span = [D.titleSpan({ titleDrag: null }, row), D.titleSpan(S, row), D.titleSpan({ titleDrag: { id: 'other', span: { start: 0, end: 1 } } }, row)];
process.stdout.write(JSON.stringify(out));
"""


@unittest.skipUnless(NODE, "node is not installed")
class TimelineTitleTest(unittest.TestCase):
    """A title's bar on the timeline: where it is, which part of it the pointer is on, and how it draws while dragged."""

    @classmethod
    def setUpClass(cls):
        env = dict(os.environ, WEB_JS=str(ROOT / "web" / "js"))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", TIMELINE], env=env, capture_output=True, text=True, timeout=60)
        if run.returncode:
            raise AssertionError(f"node could not run the timeline checks: {run.stderr.strip()[:1500]}")
        cls.out = json.loads(run.stdout)

    def test_the_ends_retime_and_the_middle_moves(self):
        # frames 12 .. 60 at 10 px a frame: the left end, a few pixels inside it, the middle, the right end (twice), a frame past it, far outside
        self.assertEqual(self.out["parts"], ["start", "start", "move", "end", "end", None, None, None])
        self.assertIsNone(self.out["notOnPlain"])                              # only a title has a bar
        self.assertTrue(self.out["keyBeatsBar"])                               # a layer-move key on the bar is still the key

    def test_a_title_row_says_what_it_is(self):
        self.assertEqual((self.out["kinds"], self.out["label"]), (["title", "vector"], "Title"))
        tip = self.out["tip"]
        self.assertIn("On the picture 0.5 s to 2.5 s (frames 12–60)", tip["lines"][0])
        self.assertIn("Drag its ends", tip["lines"][1])

    def test_the_bar_is_drawn_from_its_first_frame_to_its_last_and_follows_a_drag(self):
        still, dragged = self.out["still"], self.out["dragged"]
        self.assertEqual((still["bar"][1], still["bar"][2]), (14 + 12 * 10, 48 * 10))      # PAD 14 + start x ppf, as long as it lasts
        self.assertEqual((dragged["bar"][1], dragged["bar"][2]), (14 + 20 * 10, 80 * 10))   # the dragged frames, not the saved ones
        self.assertIn("Ada Lovelace", still["texts"][0][0])
        self.assertEqual(self.out["span"], [{"start": 12, "end": 60}, {"start": 20, "end": 100}, {"start": 12, "end": 60}])


if __name__ == "__main__":
    unittest.main()
