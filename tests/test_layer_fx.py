"""Layer blur and glow (animator/fx.py, web/js/compositor-fx.js; docs/design.md "Effects"): what they do to a picture, how a layer asks for
them, and the browser's twin run under node against Python, function by function and as a whole frame through compositor.js (no model quota)."""

import base64
import json
import math
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_render import Scene, StudioCase, px, solid  # noqa: E402

from animator import compose, fx, mcp, server  # noqa: E402
from animator.errors import StudioError  # noqa: E402

NODE = shutil.which("node")


def rgba(img):
    return np.asarray(img.convert("RGBA"), dtype=np.int32)


def disc(size, box, color=(255, 250, 230)):
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse(box, fill=color + (255,))
    return img


def stripes(size, period=40, a=(40, 60, 90), b=(200, 180, 120)):
    img = Image.new("RGB", size, a)
    d = ImageDraw.Draw(img)
    for x in range(0, size[0], period):
        d.rectangle([x, 0, x + period // 2 - 1, size[1] - 1], fill=b)
    return img


def premul(img):
    return np.ascontiguousarray(np.asarray(img.convert("RGBA").convert("RGBa")))


# ---- Asking for them -----------------------------------------------------------------------------------------------------------------
class AskingTest(unittest.TestCase):
    def test_blur_is_a_number_or_keys_and_says_what_it_is_when_wrong(self):
        self.assertIsNone(fx.clean_blur(None))
        self.assertIsNone(fx.clean_blur(0))
        self.assertEqual(fx.clean_blur(6), 6.0)
        keys = fx.clean_blur([{"f": 12, "v": 8, "ease": "ease_in"}, {"f": 0, "v": 0}, {"f": 12, "v": 4}])
        self.assertEqual(keys, [{"f": 0, "v": 0.0, "ease": "linear"}, {"f": 12, "v": 4.0, "ease": "linear"}])   # frame order, the last of a frame wins
        for bad in (-1, 201, "soft", True, [{"f": 0}], [{"f": -2, "v": 1}], [{"f": 1.5, "v": 1}], [{"f": 0, "v": 1, "ease": "bouncy"}], {"v": 2}):
            with self.assertRaises(ValueError, msg=bad) as e:
                fx.clean_blur(bad)
            self.assertRegex(str(e.exception), "blur is how soft|ease|whole frame", bad)

    def test_glow_merges_by_field_with_defaults_and_refuses_in_words(self):
        g = fx.clean_glow({"strength": 2})
        self.assertEqual(g, {"threshold": 0.6, "radius": 24.0, "strength": 2.0, "tint": None})
        g = fx.clean_glow({"tint": "#FFD28A", "radius": [{"f": 0, "v": 10}, {"f": 24, "v": 40}]}, g)
        self.assertEqual((g["strength"], g["tint"], g["radius"][1]["v"]), (2.0, "#ffd28a", 40.0))   # merged into the one it had
        self.assertEqual(fx.clean_glow(True)["threshold"], 0.6)
        self.assertIsNone(fx.clean_glow(None, g))
        for bad, words in (({"threshold": 1.0}, "threshold"), ({"radius": 0}, "radius"), ({"strength": 11}, "strength"), ({"size": 3}, "has no size"),
                           ({"tint": "red"}, "#rrggbb"), ({"tint": "#12345g"}, "#rrggbb"), ("bright", "glow is")):
            with self.assertRaises(ValueError, msg=bad) as e:
                fx.clean_glow(bad)
            self.assertIn(words, str(e.exception), bad)

    def test_values_at_a_frame(self):
        layer = {"blur": [{"f": 0, "v": 0, "ease": "linear"}, {"f": 10, "v": 8, "ease": "linear"}],
                 "glow": {"threshold": 0.5, "radius": 20, "strength": [{"f": 0, "v": 0, "ease": "linear"}, {"f": 4, "v": 2, "ease": "linear"}], "tint": "#ff0000"}}
        self.assertEqual([fx.blur_at(layer, f) for f in (-3, 0, 5, 10, 30)], [0, 0, 4, 8, 8])
        self.assertIsNone(fx.glow_at(layer, 0))                                          # no strength yet: no glow
        self.assertEqual(fx.glow_at(layer, 2), {"threshold": 0.5, "radius": 20.0, "strength": 1.0, "tint": (1.0, 0.0, 0.0)})
        self.assertIsNone(fx.glow_at({"glow": None}, 0))


class StudioRouteTest(StudioCase):
    def test_the_layer_route_and_the_mcp_tool_take_them(self):
        sc = self.scene(cast=False)
        s = self.studio
        lid = sc.add_image(disc((60, 60), [10, 10, 50, 50]))
        layer = s.update_layer(sc.shot_id, lid, {"blur": 3, "glow": {"strength": 1.5}})
        self.assertEqual((layer["blur"], layer["glow"]["strength"], layer["glow"]["radius"]), (3.0, 1.5, 24.0))
        layer = s.update_layer(sc.shot_id, lid, {"glow": {"tint": "#80c0ff"}})
        self.assertEqual((layer["glow"]["strength"], layer["glow"]["tint"]), (1.5, "#80c0ff"))   # the rest is kept
        for bad in ({"blur": "very"}, {"glow": {"radius": -4}}, {"glow": 3}, {"motion_blur": "fast"}, {"motion_blur": 3}):
            with self.assertRaises(StudioError, msg=bad):
                s.update_layer(sc.shot_id, lid, bad)
        layer = s.update_layer(sc.shot_id, lid, {"blur": 0, "glow": None})
        self.assertEqual((layer["blur"], layer["glow"]), (None, None))
        made = s.add_layer(sc.shot_id, "vector", "Light", blur=2, glow={"radius": 30})
        self.assertEqual((made["blur"], made["glow"]["radius"]), (2.0, 30.0))
        props = mcp.TOOLS["layer_update"]["def"]["inputSchema"]["properties"]
        self.assertEqual((props["blur"]["type"], props["glow"]["type"]), ("number", "object"))
        self.assertIn("threshold", mcp.TOOLS["layer_add"]["def"]["inputSchema"]["properties"]["glow"]["description"])
        self.assertIn("blur", mcp.TOOLS["layer_key"]["def"]["inputSchema"]["properties"]["prop"]["enum"])

    def test_layer_key_keys_a_blur_and_keeps_a_constant_one_before_it(self):
        sc = self.scene(cast=False)
        s = self.studio
        s.update_layer(sc.shot_id, sc.bg_id, {"blur": 5})
        layer = s.set_layer_key(sc.shot_id, sc.bg_id, "blur", 12, 0, ease="ease_out")
        self.assertEqual(layer["blur"], [{"f": 0, "v": 5.0, "ease": "ease_out"}, {"f": 12, "v": 0.0, "ease": "ease_out"}])
        self.assertEqual(s.set_layer_key(sc.shot_id, sc.bg_id, "blur", 12, 2)["blur"][1]["v"], 2.0)
        with self.assertRaises(StudioError):
            s.set_layer_key(sc.shot_id, sc.bg_id, "blur", 3, 900)
        self.assertEqual(len(s.delete_layer_key(sc.shot_id, sc.bg_id, "blur", 0)["blur"]), 1)
        self.assertIsNone(s.delete_layer_key(sc.shot_id, sc.bg_id, "blur", 12)["blur"])
        self.assertEqual(s.set_layer_key(sc.shot_id, sc.bg_id, "blur", 4, 3)["blur"], [{"f": 4, "v": 3.0, "ease": "ease_in_out"}])
        with self.assertRaises(StudioError):
            s.set_layer_key(sc.shot_id, sc.bg_id, "glow", 4, 3)


# ---- The pixels -----------------------------------------------------------------------------------------------------------------------
class PixelsTest(unittest.TestCase):
    def test_a_point_spreads_as_a_gaussian_of_sigma(self):
        for s in (1.5, 3.0, 6.0, 12.0, 24.0):
            n = 6 * 40
            a = np.zeros((n, n, 4), np.uint8)
            k = max(4, int(2 * s))                                              # a square big enough that its light is not lost to bytes
            a[n // 2 - k:n // 2 + k, n // 2 - k:n // 2 + k] = 255
            b = fx.soft(a, s)[..., 3].astype(np.float64)
            ys, xs = np.mgrid[0:n, 0:n]
            m = b.sum()
            var = ((xs + 0.5 - n / 2) ** 2 * b).sum() / m - ((2 * k) ** 2 - 1) / 12   # less the square's own spread
            self.assertAlmostEqual(math.sqrt(max(0.0, var)), s, delta=0.1 * s + 0.4, msg=s)
            self.assertAlmostEqual(m, (2 * k) ** 2 * 255, delta=0.02 * (2 * k) ** 2 * 255, msg=s)     # nothing is lost or made

    def test_cells_track_the_full_resolution_blur(self):
        a = premul(stripes((360, 240), 30)) * 0
        img = Image.new("RGBA", (360, 240), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rectangle([60, 60, 160, 150], fill=(255, 255, 255, 255))
        d.line([(180, 20), (340, 220)], fill=(255, 200, 40, 255), width=2)
        a = premul(img)
        from PIL import ImageFilter
        for s in (4.0, 6.0, 9.0, 12.0, 20.0):
            ref = np.asarray(Image.fromarray(a, "RGBa").filter(ImageFilter.GaussianBlur(s))).astype(int)
            got = fx.soft(a, s).astype(int)
            self.assertGreater(fx.cell(s), 1)
            self.assertLessEqual(np.abs(ref - got).max(), 8, s)               # (a thin line is the hardest case)
            self.assertLess(np.abs(ref - got).mean(), 0.6, s)

    def test_regions_are_whole_cells_and_reach_past_the_picture(self):
        for s in (0.5, 3.0, 7.0, 13.0, 40.0):
            d, r = fx.cell(s), fx.reach(s)
            x0, y0, x1, y1 = fx.region((500, 300, 600, 420), s, 1917, 1079)
            self.assertEqual([v % d for v in (x0, y0, x1, y1)], [0, 0, 0, 0])
            self.assertTrue(x0 <= 500 - r or x0 == 0)
            self.assertTrue(x1 >= 600 + r or x1 >= 1917)
            self.assertLessEqual(x1, -(-1917 // d) * d)
        self.assertEqual(fx.region((0, 0, 1917, 1079), 13.0, 1917, 1079), (0, 0, 1920, 1080))   # whole cells past the edge

    def test_the_frame_edge_is_repeated_not_darkened(self):
        a = np.zeros((180, 320, 4), np.uint8)
        a[...] = (200, 100, 50, 255)
        (x, y, b), _ = fx.apply(0, 0, a, 320, 180, blur=10.0)
        self.assertEqual((x, y, b.shape[:2]), (0, 0, (180, 320)))
        self.assertTrue((np.abs(b.astype(int) - (200, 100, 50, 255)).max(axis=2) <= 1).all())   # an opaque plate stays opaque at its edges

    def test_an_object_inside_the_frame_softens_into_transparency(self):
        a = np.zeros((40, 40, 4), np.uint8)
        a[...] = 255
        (x, y, b), _ = fx.apply(140, 70, a, 320, 180, blur=4.0)
        self.assertLess(x, 140 - 10)
        self.assertGreater(b.shape[1], 40 + 20)
        al = b[..., 3].astype(int)
        self.assertEqual(al[0].max(), 0)                                        # the region is wider than the blur reaches
        self.assertGreater(al[90 - y, 160 - x], 250)                            # the middle stays solid
        self.assertTrue(30 < al[90 - y, 140 - x] < 225)                         # its edge is soft

    def test_only_what_is_bright_glows(self):
        a = np.zeros((60, 120, 4), np.uint8)
        a[20:40, 10:30] = (255, 255, 255, 255)        # white: glows
        a[20:40, 50:70] = (60, 60, 60, 255)           # grey: under the threshold
        a[20:40, 90:110] = (100, 100, 100, 100)       # white at 40 % alpha: straight luminance is 1, so it glows, as faintly as it covers
        b = fx.bright(a, 0.6)
        self.assertEqual(tuple(b[30, 20]), (255, 255, 255, 255))
        self.assertEqual(b[30, 60].max(), 0)
        self.assertEqual(tuple(b[30, 100]), (100, 100, 100, 100))
        t = fx.bright(a, 0.6, (1.0, 0.5, 0.0))
        self.assertEqual(tuple(t[30, 20, :3]), (255, 128, 0))                 # tinted, as bright as it is
        half = np.zeros((4, 4, 4), np.uint8)
        half[...] = (204, 204, 204, 255)                                        # luminance 0.8: half way from 0.6 to white
        self.assertEqual(int(fx.bright(half, 0.6)[0, 0, 0]), 102)
        (_, _, _), light = fx.apply(30, 30, a, 200, 120, glow={"threshold": 0.6, "radius": 6.0, "strength": 1.0, "tint": None})
        lx, ly, rgb = light
        self.assertGreater(int(rgb[30 + 30 - ly, 30 + 5 - lx].max()), 20)       # light beyond the white square's edge...
        self.assertEqual(int(rgb[30 + 30 - ly, 30 + 60 - lx].max()), int(rgb[30 + 30 - ly, 30 + 60 - lx].max()))
        out = np.zeros((120, 200, 3), np.float32)
        fx.add_light(out, light, 2.0, 0.5)
        self.assertAlmostEqual(float(out[60, 40, 0]), min(255, 2 * float(rgb[60 - ly, 40 - lx, 0])) * 0.5, delta=0.01)
        self.assertLessEqual(out.max(), 255)


# ---- In a frame -----------------------------------------------------------------------------------------------------------------------
class ComposeTest(StudioCase):
    def setUp(self):
        self.sc = self.scene(w=320, h=180, cast=False)
        self.sc.set_bg(stripes((320, 180)))
        self.moon = self.sc.add_image(disc((60, 60), [10, 10, 50, 50]), fit="none")

    def test_a_blurred_background_and_a_glowing_moon(self):
        sc, s = self.sc, self.studio
        plain = rgba(sc.render(0))
        s.update_layer(sc.shot_id, sc.bg_id, {"blur": 6})
        soft_ = rgba(sc.render(0))
        s.update_layer(sc.shot_id, self.moon, {"glow": {"threshold": 0.5, "radius": 10, "strength": 1.5}})
        got = rgba(sc.render(0))
        self.assertTrue((got[90, 160, :3] >= plain[90, 160, :3]).all())          # the moon itself glows too (whiter)
        self.assertGreater(got[90, 160 - 26, :3].sum(), soft_[90, 160 - 26, :3].sum() + 60)   # light around it
        self.assertLess(np.abs(np.diff(got[10, :, 0])).max(), np.abs(np.diff(plain[10, :, 0])).max() / 3)   # soft stripes
        self.assertTrue((np.abs(got[:, 0, :3] - plain[:, 0, :3]).max(axis=1) < 20).all())    # (the frame's edge is not darkened)
        s.update_layer(sc.shot_id, self.moon, {"opacity": 0.5})
        dim = rgba(sc.render(0))
        lit = got[90, 160 - 30, 0] - soft_[90, 160 - 30, 0]
        self.assertGreater(lit, 30)
        self.assertAlmostEqual(dim[90, 160 - 30, 0] - soft_[90, 160 - 30, 0], lit / 2, delta=2)  # the light fades with the layer

    def test_keyed_blur_and_scaled_output(self):
        sc, s = self.sc, self.studio
        s.update_layer(sc.shot_id, sc.bg_id, {"blur": [{"f": 0, "v": 0}, {"f": 12, "v": 8}]})
        sharp, soft_ = rgba(sc.render(0)), rgba(sc.render(12))
        self.assertEqual(sharp.tolist(), rgba(compose.render_frame(s.store, {**sc.shot, "layers": [{**l, "blur": None} for l in sc.shot["layers"]]}, 0, "final")).tolist())
        self.assertLess(np.abs(np.diff(soft_[10, :, 0])).max(), 40)
        half = rgba(sc.render(12, size=(160, 90)))                              # blur is in frame pixels: half the output, half the pixels
        self.assertAlmostEqual(float(np.abs(np.diff(half[5, :, 0])).max()), float(np.abs(np.diff(soft_[10, :, 0])).max()) * 2, delta=12)

    def test_a_face_part_is_as_soft_as_its_head(self):
        sc = self.scene(w=320, h=180)
        s = self.studio
        member = sc.cast
        head = s.add_part_layer(sc.shot_id, member["id"], "head")
        mouth = s.add_part_layer(sc.shot_id, member["id"], "mouth")
        shot = s.shot(sc.shot_id)
        s.update_layer(sc.shot_id, head["id"], {"blur": 5})
        m = next(l for l in s.shot(sc.shot_id)["layers"] if l["id"] == mouth["id"])
        self.assertEqual(compose.effect_layer(s.shot(sc.shot_id), m)["id"], head["id"])
        self.assertEqual(compose.effect_layer(shot, next(l for l in shot["layers"] if l["kind"] == "background"))["kind"], "background")

    def test_a_still_layer_is_worked_out_once(self):
        sc, s = self.sc, self.studio
        s.update_layer(sc.shot_id, sc.bg_id, {"blur": 6})
        fx._FX.clear()
        a = sc.render(0)
        self.assertEqual(len(fx._FX), 1)
        b = sc.render(5)                                                         # the same picture through the same matrix: kept
        self.assertEqual((len(fx._FX), rgba(a).tolist() == rgba(b).tolist()), (1, True))
        s.set_layer_key(sc.shot_id, sc.bg_id, "x", 0, 0, ease="linear")
        s.set_layer_key(sc.shot_id, sc.bg_id, "x", 10, 20, ease="linear")
        sc.render(5)
        self.assertEqual(len(fx._FX), 2)                                         # it moved: worked out again

    def test_speed(self):
        sc = Scene(self.studio, w=1920, h=1080, cast=False)
        sc.set_bg(stripes((1920, 1080), 64))
        moon = sc.add_image(disc((300, 300), [40, 40, 260, 260]), fit="none")
        self.studio.update_layer(sc.shot_id, sc.bg_id, {"blur": [{"f": 0, "v": 2}, {"f": 10, "v": 12}]})
        self.studio.update_layer(sc.shot_id, moon, {"glow": {"radius": 40, "strength": 1.2}})
        sc.render(0)
        t = time.perf_counter()
        for f in (1, 4, 8):   # (every frame another blur: nothing kept)
            sc.render(f)
        self.assertLess((time.perf_counter() - t) / 3, 1.2)


# ---- The browser's twin -------------------------------------------------------------------------------------------------------------
# A canvas for node that keeps premultiplied float pixels and does what compositor.js asks of one: drawImage through an affine transform
# (bilinear, pixel centres), fillRect, clearRect, getImageData / putImageData (straight alpha) and the composite operations it uses.
CANVAS = r"""
const mulM = (p, q) => [p[0] * q[0] + p[2] * q[1], p[1] * q[0] + p[3] * q[1], p[0] * q[2] + p[2] * q[3], p[1] * q[2] + p[3] * q[3], p[0] * q[4] + p[2] * q[5] + p[4], p[1] * q[4] + p[3] * q[5] + p[5]];
const invM = (m) => { const det = m[0] * m[3] - m[1] * m[2]; return [m[3] / det, -m[1] / det, -m[2] / det, m[0] / det, (m[2] * m[5] - m[3] * m[4]) / det, (m[1] * m[4] - m[0] * m[5]) / det]; };
const rgbOf = (s) => { s = String(s); if (/^#[0-9a-f]{3}$/i.test(s)) s = '#' + [...s.slice(1)].map((c) => c + c).join(''); const n = parseInt(s.slice(1, 7), 16); return [(n >> 16) & 255, (n >> 8) & 255, n & 255]; };
globalThis.drawn = [];
function put(op, d, i, r, g, b, a) {
  const as = a / 255, ad = d[i + 3] / 255;
  if (op === 'source-over') { d[i] = r + d[i] * (1 - as); d[i + 1] = g + d[i + 1] * (1 - as); d[i + 2] = b + d[i + 2] * (1 - as); d[i + 3] = a + d[i + 3] * (1 - as); }
  else if (op === 'lighter') { d[i] = Math.min(255, d[i] + r); d[i + 1] = Math.min(255, d[i + 1] + g); d[i + 2] = Math.min(255, d[i + 2] + b); d[i + 3] = Math.min(255, d[i + 3] + a); }
  else if (op === 'copy') { d[i] = r; d[i + 1] = g; d[i + 2] = b; d[i + 3] = a; }
  else if (op === 'destination-in') { d[i] *= as; d[i + 1] *= as; d[i + 2] *= as; d[i + 3] *= as; }
  else if (op === 'source-atop') { d[i] = r * ad + d[i] * (1 - as); d[i + 1] = g * ad + d[i + 1] * (1 - as); d[i + 2] = b * ad + d[i + 2] * (1 - as); }
  else throw new Error('composite ' + op);
}
class Ctx {
  constructor(c) { Object.assign(this, { c, m: [1, 0, 0, 1, 0, 0], stack: [], globalAlpha: 1, globalCompositeOperation: 'source-over', fillStyle: '#000', imageSmoothingEnabled: true, imageSmoothingQuality: 'high' }); }
  save() { this.stack.push([this.m, this.globalAlpha, this.globalCompositeOperation, this.fillStyle]); }
  restore() { const s = this.stack.pop(); if (s) [this.m, this.globalAlpha, this.globalCompositeOperation, this.fillStyle] = s; }
  setTransform(a, b, c, d, e, f) { this.m = typeof a === 'object' ? [a.a, a.b, a.c, a.d, a.e, a.f] : [a, b, c, d, e, f]; }
  transform(a, b, c, d, e, f) { this.m = mulM(this.m, [a, b, c, d, e, f]); }
  getTransform() { const m = this.m; return { a: m[0], b: m[1], c: m[2], d: m[3], e: m[4], f: m[5] }; }
  beginPath() {} rect() {} clip() {} moveTo() {} lineTo() {} closePath() {} stroke() {} fill() {} setLineDash() {} arc() {}
  box(x, y, w, h) {
    const m = this.m, xs = [x, x + w].map((u) => m[0] * u + m[4]), ys = [y, y + h].map((v) => m[3] * v + m[5]);
    return [Math.max(0, Math.round(Math.min(...xs))), Math.max(0, Math.round(Math.min(...ys))), Math.min(this.c.width, Math.round(Math.max(...xs))), Math.min(this.c.height, Math.round(Math.max(...ys)))];
  }
  fillRect(x, y, w, h) {
    const [r, g, b] = rgbOf(this.fillStyle), a = this.globalAlpha, [x0, y0, x1, y1] = this.box(x, y, w, h), D = this.c.px;
    for (let Y = y0; Y < y1; Y++) for (let X = x0; X < x1; X++) put(this.globalCompositeOperation, D, (Y * this.c.width + X) * 4, r * a, g * a, b * a, 255 * a);
  }
  clearRect(x, y, w, h) { const [x0, y0, x1, y1] = this.box(x, y, w, h); for (let Y = y0; Y < y1; Y++) this.c.px.fill(0, (Y * this.c.width + x0) * 4, (Y * this.c.width + x1) * 4); }
  drawImage(src, ...a) {
    const S = src.px ? src : src._canvas, sw0 = S.width, sh0 = S.height;
    let [sx, sy, sw, sh] = [0, 0, sw0, sh0], dx, dy, dw, dh;
    if (a.length === 2) [dx, dy, dw, dh] = [a[0], a[1], sw0, sh0];
    else if (a.length === 4) [dx, dy, dw, dh] = a;
    else [sx, sy, sw, sh, dx, dy, dw, dh] = a;
    globalThis.drawn.push({ from: src.tag, to: this.c.tag, m: [...this.m], rect: [dx, dy, dw, dh], op: this.globalCompositeOperation, alpha: this.globalAlpha });
    const m = this.m, im = invM(m), op = this.globalCompositeOperation, al = this.globalAlpha, D = this.c.px, W = this.c.width, H = this.c.height, P = S.px;
    const cs = [[dx, dy], [dx + dw, dy], [dx + dw, dy + dh], [dx, dy + dh]].map(([x, y]) => [m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]]);
    const all = op === 'copy' || op === 'destination-in';
    const X0 = all ? 0 : Math.max(0, Math.floor(Math.min(...cs.map((p) => p[0])))), X1 = all ? W : Math.min(W, Math.ceil(Math.max(...cs.map((p) => p[0]))));
    const Y0 = all ? 0 : Math.max(0, Math.floor(Math.min(...cs.map((p) => p[1])))), Y1 = all ? H : Math.min(H, Math.ceil(Math.max(...cs.map((p) => p[1]))));
    for (let Y = Y0; Y < Y1; Y++) {
      for (let X = X0; X < X1; X++) {
        const cx = X + 0.5, cy = Y + 0.5, u = im[0] * cx + im[2] * cy + im[4], v = im[1] * cx + im[3] * cy + im[5];
        const i = (Y * W + X) * 4;
        if (!(u >= dx && u < dx + dw && v >= dy && v < dy + dh)) { if (all) put(op, D, i, 0, 0, 0, 0); continue; }
        let fx = sx + ((u - dx) * sw) / dw - 0.5, fy = sy + ((v - dy) * sh) / dh - 0.5;
        fx = Math.min(Math.max(fx, sx), sx + sw - 1); fy = Math.min(Math.max(fy, sy), sy + sh - 1);
        const x0 = Math.floor(fx), y0 = Math.floor(fy), x1 = Math.min(x0 + 1, sx + sw - 1), y1 = Math.min(y0 + 1, sy + sh - 1), tx = fx - x0, ty = fy - y0;
        const s = [0, 0, 0, 0];
        for (const [xx, yy, w] of [[x0, y0, (1 - tx) * (1 - ty)], [x1, y0, tx * (1 - ty)], [x0, y1, (1 - tx) * ty], [x1, y1, tx * ty]]) {
          if (!w) continue;
          const j = (yy * sw0 + xx) * 4;
          for (let c = 0; c < 4; c++) s[c] += P[j + c] * w;
        }
        put(op, D, i, s[0] * al, s[1] * al, s[2] * al, s[3] * al);
      }
    }
  }
  getImageData(x, y, w, h) {
    const out = new ImageData(w, h), d = out.data, P = this.c.px, W = this.c.width;
    for (let yy = 0; yy < h; yy++) for (let xx = 0; xx < w; xx++) {
      const i = ((y + yy) * W + x + xx) * 4, o = (yy * w + xx) * 4, a = P[i + 3];
      if (a > 0.5) { d[o] = (P[i] * 255) / a; d[o + 1] = (P[i + 1] * 255) / a; d[o + 2] = (P[i + 2] * 255) / a; d[o + 3] = a; }
    }
    return out;
  }
  putImageData(id, x, y) {
    const d = id.data, P = this.c.px, W = this.c.width;
    for (let yy = 0; yy < id.height; yy++) for (let xx = 0; xx < id.width; xx++) {
      const X = x + xx, Y = y + yy;
      if (X < 0 || Y < 0 || X >= W || Y >= this.c.height) continue;
      const i = (Y * W + X) * 4, o = (yy * id.width + xx) * 4, a = d[o + 3];
      P[i] = (d[o] * a) / 255; P[i + 1] = (d[o + 1] * a) / 255; P[i + 2] = (d[o + 2] * a) / 255; P[i + 3] = a;
    }
  }
}
globalThis.ImageData = class { constructor(a, b, c) { if (typeof a === 'number') { this.width = a; this.height = b; this.data = new Uint8ClampedArray(a * b * 4); } else { this.data = a; this.width = b; this.height = c ?? a.length / 4 / b; } } };
let made = 0;
class Canvas {
  constructor() { this.tag = 'canvas#' + ++made; this._w = 0; this._h = 0; this.px = new Float64Array(0); }
  get width() { return this._w; } set width(v) { this._w = v; this.px = new Float64Array(this._w * this._h * 4); }
  get height() { return this._h; } set height(v) { this._h = v; this.px = new Float64Array(this._w * this._h * 4); }
  getContext() { return (this._ctx ||= new Ctx(this)); }
}
globalThis.document = { createElement: () => new Canvas() };
const pictures = spec.pictures || {};
globalThis.Image = class {
  set src(v) {
    this._src = v; this.tag = 'img:' + v;
    const p = pictures[v.split('/').pop().replace('.png', '')];
    const c = this._canvas = new Canvas();
    c.width = p ? p.w : 1; c.height = p ? p.h : 1;
    if (p) { const b = Buffer.from(p.rgba, 'base64'); for (let i = 0; i < b.length; i += 4) { const a = b[i + 3]; c.px[i] = (b[i] * a) / 255; c.px[i + 1] = (b[i + 1] * a) / 255; c.px[i + 2] = (b[i + 2] * a) / 255; c.px[i + 3] = a; } }
    this.naturalWidth = this.width = c.width; this.naturalHeight = this.height = c.height;
    setTimeout(() => this.onload && this.onload(), 0);
  }
  get src() { return this._src; }
};
"""

FRAME_SCRIPT = r"""
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const spec = JSON.parse(readFileSync(0, 'utf8'));
""" + CANVAS + r"""
const C = await import(pathToFileURL(process.env.JS + '/compositor.js').href);
const comp = C.createCompositor({ webgl: false });
comp.preload(spec.shot, spec.drawings);
await new Promise((done) => setTimeout(done, 30));
const out = [];
for (const f of spec.frames) {
  const c = new Canvas(); c.width = spec.shot.width; c.height = spec.shot.height;
  globalThis.drawn = [];
  comp.render(c.getContext('2d'), spec.shot, f, { W: spec.shot.width, H: spec.shot.height, mode: 'final', drawings: spec.drawings, pixelScale: 1, playing: !!spec.playing });
  const rgb = Buffer.alloc(c.width * c.height * 3);
  for (let i = 0, o = 0; i < c.px.length; i += 4, o += 3) { rgb[o] = Math.round(c.px[i]); rgb[o + 1] = Math.round(c.px[i + 1]); rgb[o + 2] = Math.round(c.px[i + 2]); }
  out.push({ rgb: rgb.toString('base64'), drawn: globalThis.drawn.filter((d) => d.to === c.tag || String(d.from).startsWith('img:')) });
}
process.stdout.write(JSON.stringify(out));
"""

FUNC_SCRIPT = r"""
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const FX = await import(pathToFileURL(process.env.JS + '/compositor-fx.js').href);
const spec = JSON.parse(readFileSync(0, 'utf8'));
const out = [];
for (const c of spec.cases) {
  const px = Uint8Array.from(Buffer.from(c.px, 'base64'));
  const r = FX.applyFx(c.x, c.y, px, c.w, c.h, c.ow, c.oh, c.blur, c.glow ? { ...c.glow, tint: c.glow.tint } : null);
  out.push({ x: r.x, y: r.y, w: r.w, h: r.h, px: Buffer.from(r.px).toString('base64'),
             light: r.light ? { x: r.light.x, y: r.light.y, w: r.light.w, h: r.light.h, rgb: Buffer.from(r.light.rgb).toString('base64') } : null,
             blur: FX.blurAt({ blur: c.keys }, 5), glowAt: FX.glowAt({ glow: c.glowLayer }, 3) });
}
process.stdout.write(JSON.stringify(out));
"""


def node(script, spec):
    env = dict(os.environ, JS=str(ROOT / "web" / "js"))
    run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", script], input=json.dumps(spec), env=env,
                         capture_output=True, text=True, timeout=300)
    if run.returncode:
        raise AssertionError((run.stderr or run.stdout)[-3000:])
    return json.loads(run.stdout)


def pictures(store, shot, drawings=()):
    """{blob: {w, h, rgba (straight, base64)}} of every picture a shot's layers and drawings show, for the node canvas."""
    out = {}
    for b in [l.get("blob") for l in shot.get("layers") or []] + [d.get("blob") for d in drawings]:
        if b and b not in out:
            with Image.open(store.blob_path(b)) as im:
                im = im.convert("RGBA")
                out[b] = {"w": im.width, "h": im.height, "rgba": base64.b64encode(im.tobytes()).decode()}
    return out


@unittest.skipUnless(NODE, "node is not installed")
class BrowserTwinTest(StudioCase):
    """compositor-fx.js against fx.py on the same pixels (every step is Pillow's arithmetic, so they agree to the byte), and a whole frame
    of compositor.js on a canvas that keeps its pixels against compose.render_frame."""

    def test_the_functions_agree_to_the_byte(self):
        rng = np.random.default_rng(5)
        cases, inputs = [], []
        for i, (blur, glow) in enumerate([(0.6, None), (2.5, None), (5.0, None), (9.0, {"threshold": 0.5, "radius": 7.0, "strength": 1.3, "tint": None}),
                                          (0.0, {"threshold": 0.3, "radius": 30.0, "strength": 2.0, "tint": [0.25, 0.5, 1.0]}), (14.0, None)]):
            w, h = int(rng.integers(30, 90)), int(rng.integers(20, 70))
            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            for _ in range(12):
                x, y = int(rng.integers(0, w)), int(rng.integers(0, h))
                d.ellipse([x - 6, y - 4, x + 6, y + 4], fill=tuple(int(v) for v in rng.integers(0, 256, 3)) + (int(rng.integers(60, 256)),))
            a = premul(img)
            x, y = int(rng.integers(-20, 200)), int(rng.integers(-20, 120))
            ow, oh = 243 + i, 137 + 2 * i                                     # (frames that are not whole cells: the edge is repeated)
            g = dict(glow, tint=tuple(glow["tint"]) if glow and glow["tint"] else None) if glow else None
            inputs.append((x, y, a, ow, oh, blur, g))
            cases.append({"x": x, "y": y, "w": w, "h": h, "ow": ow, "oh": oh, "blur": blur, "glow": glow, "px": base64.b64encode(a.tobytes()).decode(),
                          "keys": [{"f": 0, "v": 2, "ease": "linear"}, {"f": 10, "v": 12, "ease": "ease_in"}],
                          "glowLayer": {"threshold": 0.4, "radius": [{"f": 0, "v": 10, "ease": "linear"}, {"f": 6, "v": 40, "ease": "linear"}], "strength": 1.5, "tint": "#ff8000"}})
        got = node(FUNC_SCRIPT, {"cases": cases})
        for (x, y, a, ow, oh, blur, g), js in zip(inputs, got):
            (px_, py_, b), light = fx.apply(x, y, a, ow, oh, blur, g)
            self.assertEqual((js["x"], js["y"], js["w"], js["h"]), (px_, py_, b.shape[1], b.shape[0]))
            jb = np.frombuffer(base64.b64decode(js["px"]), np.uint8).reshape(b.shape)
            self.assertEqual(int(np.abs(jb.astype(int) - b.astype(int)).max()), 0, (blur, g))
            if light is None:
                self.assertIsNone(js["light"])
            else:
                lx, ly, rgb = light
                self.assertEqual((js["light"]["x"], js["light"]["y"], js["light"]["w"], js["light"]["h"]), (lx, ly, rgb.shape[1], rgb.shape[0]))
                jl = np.frombuffer(base64.b64decode(js["light"]["rgb"]), np.uint8).reshape(rgb.shape)
                self.assertEqual(int(np.abs(jl.astype(int) - rgb.astype(int)).max()), 0, (blur, g))
            self.assertAlmostEqual(js["blur"], fx.blur_at({"blur": cases[0]["keys"]}, 5))
            want = fx.glow_at({"glow": cases[0]["glowLayer"]}, 3)
            self.assertEqual((js["glowAt"]["radius"], js["glowAt"]["strength"], js["glowAt"]["threshold"]), (want["radius"], want["strength"], want["threshold"]))
            self.assertEqual([round(v, 6) for v in js["glowAt"]["tint"]], [round(v, 6) for v in want["tint"]])

    def frame(self, sc, frames=(0,), playing=False):
        shot = json.loads(json.dumps(sc.shot))
        got = node(FRAME_SCRIPT, {"shot": shot, "drawings": [], "frames": list(frames), "pictures": pictures(self.studio.store, shot), "playing": playing})
        return [np.frombuffer(base64.b64decode(g["rgb"]), np.uint8).reshape(shot["height"], shot["width"], 3).astype(int) for g in got], got

    def test_a_whole_frame_through_compositor_js_matches_compose(self):
        sc = self.scene(w=320, h=180, cast=False)
        s = self.studio
        sc.set_bg(stripes((320, 180), 36))
        moon = sc.add_image(disc((80, 80), [10, 10, 70, 70]), fit="none")
        lamp = sc.add_image(disc((40, 40), [8, 8, 32, 32], (255, 200, 120)), fit="none")
        s.update_layer(sc.shot_id, lamp, {"transform": {"base": {"x": -100, "y": 40}}})
        cases = [({"blur": 3}, {"glow": {"threshold": 0.5, "radius": 9, "strength": 1.5}}, {}),                  # a blur on the cells of one pixel
                 ({"blur": 9}, {"glow": None, "blur": 2}, {"glow": {"radius": 16, "tint": "#80c0ff", "strength": 2}}),   # cells of 4; tinted
                 ({"blur": None}, {"glow": {"radius": 30, "threshold": 0.2, "strength": 0.7}, "blur": None}, {"glow": None})]
        for bg, m, l in cases:
            s.update_layer(sc.shot_id, sc.bg_id, bg)
            s.update_layer(sc.shot_id, moon, m)
            s.update_layer(sc.shot_id, lamp, l)
            (js,), _ = self.frame(sc)
            py = np.asarray(sc.render(0), dtype=int)
            diff = np.abs(js - py)
            self.assertLessEqual(int(diff.max()), 2, (bg, m, l))
            self.assertLess(float(diff.mean()), 0.2, (bg, m, l))
            plain = np.asarray(compose.render_frame(s.store, {**sc.shot, "layers": [{**x, "blur": None, "glow": None} for x in sc.shot["layers"]]}, 0, "final"), dtype=int)
            self.assertGreater(int(np.abs(py - plain).max()), 30, (bg, m, l))      # (and the effects do show)

    def test_while_playing_the_browser_works_on_a_smaller_copy(self):
        sc = self.scene(w=960, h=540, cast=False)
        s = self.studio
        sc.set_bg(stripes((960, 540), 48))
        s.update_layer(sc.shot_id, sc.bg_id, {"blur": 8})
        (js,), _ = self.frame(sc, playing=True)
        py = np.asarray(sc.render(0), dtype=int)
        self.assertLess(float(np.abs(js - py).mean()), 3.0)                     # stretched back: the same picture, less exactly
        self.assertLessEqual(int(np.abs(js - py).max()), 40)


# ---- Motion blur on any layer -------------------------------------------------------------------------------------------------------
def square(size=(20, 40), color=(255, 255, 255)):
    return Image.new("RGBA", size, color + (255,))


class SmearTest(StudioCase):
    def test_a_layer_keyed_across_the_frame_is_smeared_along_its_move(self):
        sc = self.scene(w=320, h=180, cast=False)
        s = self.studio
        lid = sc.add_image(square(), fit="none")
        s.set_layer_key(sc.shot_id, lid, "x", 0, -100, ease="linear")
        s.set_layer_key(sc.shot_id, lid, "x", 10, 100, ease="linear")      # 20 px a frame
        sharp = rgba(sc.render(5))[..., 0]
        s.update_layer(sc.shot_id, lid, {"motion_blur": 0.5})
        trace = []
        soft_ = np.asarray(compose.render_frame(s.store, sc.shot, 5, "final", trace=trace), dtype=int)[..., 0]
        plan = next(t for t in trace if t["layer"]["id"] == lid)["smear"]
        self.assertEqual([round(t, 4) for t in plan["times"]], [4.75, 5.0, 5.25])   # 10 px of travel: three samples
        self.assertEqual([round(D[0][2], 3) for D in plan["deltas"]], [-5.0, 0.0, 5.0])
        row, col = soft_[90], soft_[:, 160]
        self.assertEqual((sharp[90, 147], sharp[90, 160]), (0, 255))
        self.assertTrue(60 < row[147] < 200 and row[160] == 255 and row[176] < 5, row[140:180])   # its sides ramp over the 10 px it moved
        self.assertEqual(col.tolist(), sharp[:, 160].tolist())                 # across the move it stays sharp
        self.assertAlmostEqual(float(soft_.sum()), float(sharp.sum()), delta=0.01 * sharp.sum())   # the light is spread, not lost
        s.update_layer(sc.shot_id, lid, {"motion_blur": 0})
        self.assertEqual(rgba(sc.render(5))[..., 0].tolist(), sharp.tolist())

    def test_a_camera_pan_smears_what_it_moves_and_not_what_is_pinned(self):
        sc = self.scene(w=320, h=180, cast=False)
        s = self.studio
        near, pinned = sc.add_image(square(), fit="none"), sc.add_image(square((10, 10), (0, 255, 0)), fit="none", parallax=0.0)
        s.update_layer(sc.shot_id, pinned, {"transform": {"base": {"y": 60}}})
        s.set_camera_key(sc.shot_id, 0, {"pan_x": 0}, ease="linear")
        s.set_camera_key(sc.shot_id, 10, {"pan_x": 300}, ease="linear")      # a whip: 30 px a frame
        for lid in (near, pinned):
            s.update_layer(sc.shot_id, lid, {"motion_blur": 0.5})
        trace = []
        compose.render_frame(s.store, sc.shot, 5, "final", trace=trace)
        got = {t["layer"]["id"]: t["smear"] for t in trace}
        self.assertIsNone(got[pinned])                                          # fixed to the screen: nothing moves
        self.assertEqual(len(got[near]["times"]), 4)                           # 15 px of travel: four samples
        self.assertAlmostEqual(got[near]["deltas"][-1][0][2], -7.5, places=6)  # (content slides left as the view pans right)

    def test_a_character_is_smeared_along_its_screen_motion(self):
        sc = self.scene(w=320, h=180)
        s = self.studio
        cid, lid = sc.cast["id"], sc.cast["layer_id"]
        s.set_pose_key(sc.shot_id, cid, 0, root={"pos": [-2.0, 0, 0], "yaw": 90}, ease="linear")
        s.set_pose_key(sc.shot_id, cid, 12, root={"pos": [2.0, 0, 0], "yaw": 90}, ease="linear")
        shot = s.shot(sc.shot_id)
        d = s._new_drawing(shot, s._layer(shot, lid), 6, "key")
        d.update({"blob": s.store.put_blob_image(square((40, 80), (200, 60, 60))), "status": "approved", "placement": [140, 50, 40, 80]})
        s.store.put("drawings", d)
        s.update_layer(sc.shot_id, lid, {"motion_blur": 0.5})
        trace = []
        compose.render_frame(s.store, sc.shot, 6, "final", trace=trace)
        plan = next(t for t in trace if t["layer"]["id"] == lid)["smear"]
        member = s.shot(sc.shot_id)["cast"][0]
        want = compose.carry_matrix(sc.shot, member, 6, plan["times"][-1])
        self.assertTrue(np.allclose(plan["deltas"][-1], want, atol=1e-9))      # where the rig's torso goes over the shutter
        self.assertGreater(plan["deltas"][-1][0][2], 2)                         # (to screen right)
        later = []
        compose.render_frame(s.store, sc.shot, 9, "final", trace=later)        # held from 6, not carried: smeared all the same
        self.assertIsNotNone(next(t for t in later if t["layer"]["id"] == lid)["smear"])

    def test_the_tools_and_the_guide_know_it(self):
        props = mcp.TOOLS["layer_add"]["def"]["inputSchema"]["properties"]
        self.assertNotIn("Mapped plates", props["motion_blur"]["description"])
        self.assertIn("motion_blur", (ROOT / "animator" / "director_prompt.md").read_text())


SMEAR_SCRIPT = r"""
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const spec = JSON.parse(readFileSync(0, 'utf8'));
""" + CANVAS + r"""
const R = await import(pathToFileURL(process.env.JS + '/rig3d.js').href);
await R.loadRig({ get: async () => spec.rig });
const C = await import(pathToFileURL(process.env.JS + '/compositor.js').href);
const comp = C.createCompositor({ webgl: false });
comp.preload(spec.shot, spec.drawings);
await new Promise((done) => setTimeout(done, 30));
const out = [];
for (const f of spec.frames) {
  const c = new Canvas(); c.width = spec.shot.width; c.height = spec.shot.height;
  const rep = comp.render(c.getContext('2d'), spec.shot, f, { W: spec.shot.width, H: spec.shot.height, mode: 'final', drawings: spec.drawings, rig: R.rigDef(), pixelScale: 1 });
  const rgb = Buffer.alloc(c.width * c.height * 3);
  for (let i = 0, o = 0; i < c.px.length; i += 4, o += 3) { rgb[o] = Math.round(c.px[i]); rgb[o + 1] = Math.round(c.px[i + 1]); rgb[o + 2] = Math.round(c.px[i + 2]); }
  out.push({ rgb: rgb.toString('base64'), smear: Object.fromEntries(rep.layers.map((l) => [l.id, l.smear || null])) });
}
process.stdout.write(JSON.stringify(out));
"""


@unittest.skipUnless(NODE, "node is not installed")
class SmearTwinTest(StudioCase):
    """compositor.js smears as compose does: the same sample times and the same moves (matrices) for every kind of motion, and the same
    pixels on a canvas that keeps them (moves of whole pixels, so that the two ways of sampling cannot differ)."""

    def run_js(self, sc, frames):
        shot = json.loads(json.dumps(sc.shot))
        drawings = json.loads(json.dumps(self.studio.store.list("drawings", shot_id=shot["id"])))
        spec = {"shot": shot, "drawings": drawings, "frames": list(frames), "pictures": pictures(self.studio.store, shot, drawings),
                "rig": json.loads(json.dumps(server._rig(None, {}, {}, {}, "user")))}
        return node(SMEAR_SCRIPT, spec)

    def test_the_same_times_and_moves_for_every_kind_of_motion(self):
        sc = self.scene(w=320, h=180)
        s = self.studio
        cid, cel = sc.cast["id"], sc.cast["layer_id"]
        spin = sc.add_image(square(), fit="none")
        for prop, vals in (("x", (-80, 60)), ("rotation", (0, 90)), ("scale_x", (1, 1.6))):
            s.set_layer_key(sc.shot_id, spin, prop, 0, vals[0], ease="linear")
            s.set_layer_key(sc.shot_id, spin, prop, 12, vals[1], ease="ease_in")
        s.update_layer(sc.shot_id, spin, {"effects": [{"type": "shake", "amplitude": 6, "frequency": 5}]})
        flying = s.add_layer(sc.shot_id, "vector", "Streak", shapes=[{"type": "rect", "x": 100, "y": 70, "w": 60, "h": 6, "fill": "#ffffff"}])["id"]
        s.set_layer_key(sc.shot_id, flying, "y", 0, -50, ease="linear")
        s.set_layer_key(sc.shot_id, flying, "y", 12, 50, ease="linear")
        s.update_layer(sc.shot_id, sc.bg_id, {"blob": sc.blob(stripes((320, 180))), "parallax": 0.5})
        s.set_camera_key(sc.shot_id, 0, {"pan_x": 0, "zoom": 1}, ease="linear")
        s.set_camera_key(sc.shot_id, 12, {"pan_x": 120, "zoom": 1.5}, ease="linear")
        s.set_pose_key(sc.shot_id, cid, 0, root={"pos": [-1.5, 0, 0], "yaw": 90}, ease="linear")
        s.set_pose_key(sc.shot_id, cid, 12, root={"pos": [1.5, 0, 1.0], "yaw": 90}, ease="linear")
        shot = s.shot(sc.shot_id)
        d = s._new_drawing(shot, s._layer(shot, cel), 4, "key")
        d.update({"blob": s.store.put_blob_image(square((40, 80), (200, 60, 60))), "status": "approved", "placement": [130, 40, 50, 100]})
        s.store.put("drawings", d)
        s.update_layer(sc.shot_id, cel, {"carry": True})
        for lid, shutter in ((spin, 0.5), (flying, 1.0), (sc.bg_id, 0.75), (cel, 0.5)):
            s.update_layer(sc.shot_id, lid, {"motion_blur": shutter})
        frames = (4, 7)
        got = self.run_js(sc, frames)
        checked = 0
        for f, js in zip(frames, got):
            trace = []
            compose.render_frame(s.store, sc.shot, f, "final", trace=trace)
            for t in trace:
                py, jp = t["smear"], js["smear"].get(t["layer"]["id"])
                if py is None:
                    self.assertIsNone(jp, (f, t["layer"]["name"]))
                    continue
                self.assertEqual(len(jp["times"]), len(py["times"]), (f, t["layer"]["name"]))
                self.assertTrue(np.allclose(jp["times"], py["times"], atol=1e-9))
                for D, J in zip(py["deltas"], jp["deltas"]):      # (canvas order [a, b, c, d, e, f])
                    self.assertTrue(np.allclose([D[0][0], D[1][0], D[0][1], D[1][1], D[0][2], D[1][2]], J, atol=1e-6), (f, t["layer"]["name"], D, J))
                checked += 1
        self.assertEqual(checked, 8)                                            # four layers, two frames, every one moving

    def test_the_same_pixels(self):
        sc = self.scene(w=320, h=180, cast=False)
        s = self.studio
        sc.set_bg(stripes((320, 180), 40))
        lid = sc.add_image(square((30, 60), (250, 240, 200)), fit="none")
        s.set_layer_key(sc.shot_id, lid, "x", 0, -64, ease="linear")
        s.set_layer_key(sc.shot_id, lid, "x", 16, 64, ease="linear")       # 8 px a frame: half a frame's shutter moves it 2 px either way
        s.update_layer(sc.shot_id, lid, {"motion_blur": 0.5, "glow": {"radius": 8, "threshold": 0.5}})
        s.set_camera_key(sc.shot_id, 0, {"pan_y": 0}, ease="linear")
        s.set_camera_key(sc.shot_id, 16, {"pan_y": -64}, ease="linear")     # the view pans 4 px a frame: the plate slides 1 px either way
        s.update_layer(sc.shot_id, sc.bg_id, {"motion_blur": 0.5, "blur": 2})
        got = self.run_js(sc, (8,))
        js = np.frombuffer(base64.b64decode(got[0]["rgb"]), np.uint8).reshape(180, 320, 3).astype(int)
        py = np.asarray(sc.render(8), dtype=int)
        diff = np.abs(js - py)
        self.assertLessEqual(int(diff.max()), 2)
        self.assertLess(float(diff.mean()), 0.2)


if __name__ == "__main__":
    unittest.main()
