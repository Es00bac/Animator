"""Rain and glow vector shapes: animator/vector.py draws the export, web/js/stage-vector.js the preview (no model quota)."""

import json
import math
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from animator import compose, server, timing, vector

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")


def make(*shapes, step=1):
    return {"id": "lyr", "kind": "vector", "step": step, "shapes": list(shapes)}


def alpha(img):
    return np.asarray(img.convert("RGBA"), dtype=np.int32)[..., 3]


def rgba(img):
    return np.asarray(img.convert("RGBA"), dtype=np.int32)


def key(f, v, ease="linear"):
    return {"f": f, "v": v, "ease": ease}


class RainTest(unittest.TestCase):
    W, H = 480, 270
    RAIN = {"type": "rain", "count": 150, "length": 40, "speed": 30, "seed": 5}

    def render(self, shape, f=0, step=1, **kw):
        return vector.render_shapes(make(shape, step=step), f, self.W, self.H, **kw)

    def test_deterministic_and_seeded(self):
        a = alpha(self.render(self.RAIN, 3))
        self.assertGreater((a > 0).mean(), 0.01)
        self.assertTrue((a == alpha(self.render(dict(self.RAIN), 3))).all())
        self.assertGreater((a != alpha(self.render(dict(self.RAIN, seed=6), 3))).sum(), 500)
        seven = alpha(self.render(dict(self.RAIN, seed=7), 3))
        for same in (7.0, "7"):  # the browser spells 7.0 as "7", so a whole-number seed hashes the same on both sides
            self.assertTrue((seven == alpha(self.render(dict(self.RAIN, seed=same), 3))).all())
        self.assertTrue((alpha(self.render(dict(self.RAIN, seed=None))) == alpha(self.render(dict(self.RAIN, seed=0)))).all())

    def test_defaults(self):
        streaks = vector.rain_streaks({"type": "rain"}, 0, 1920, 1080)
        self.assertGreater(len(streaks), 260)  # extra streaks in the corners of the rotated strip keep the area's density
        inside = sum(1 for hx, hy, *_ in streaks if 0 <= hx < 1920 and 0 <= hy < 1080)
        self.assertLess(abs(inside - 260), 45)
        a = math.radians(12)
        for hx, hy, tx, ty, hw in streaks:
            length = math.hypot(hx - tx, hy - ty)
            self.assertTrue(35 - 1e-9 <= length <= 105 + 1e-9)                          # 70 +/- 50 %
            self.assertAlmostEqual((hx - tx) / length, math.sin(a), places=9)           # falling toward screen right
            self.assertAlmostEqual((hy - ty) / length, math.cos(a), places=9)
            self.assertTrue(1.6 * 0.35 - 1e-9 <= hw <= 1.6 * 0.65 + 1e-9)               # width 1.6 +/- 30 %
        img = vector.render_shapes(make({"type": "rain"}), 0, 1920, 1080)
        self.assertEqual(tuple(rgba(img)[alpha(img) == 255][0][:3]), (0xCF, 0xE3, 0xFF))  # #cfe3ff

    def test_streaks_fall_along_the_angle_and_wrap(self):
        shape = {"type": "rain", "angle": 25, "speed": 40, "speed_jitter": 0, "length_jitter": 0, "length": 50, "count": 200,
                 "x": 30, "y": 20, "w": 400, "h": 220, "seed": 9}
        a = math.radians(25)
        d, p = (math.sin(a), math.cos(a)), (math.cos(a), -math.sin(a))
        period = 2 * (400 * math.sin(a) + 220 * math.cos(a)) / 2 + 50 + 2
        before = vector.rain_streaks(shape, vector.rain_travel(shape, 0), self.W, self.H)
        after = vector.rain_streaks(shape, vector.rain_travel(shape, 3), self.W, self.H)
        self.assertEqual(len(before), len(after))
        unwrapped = 0
        for (x0, y0, *_), (x1, y1, *_) in zip(before, after):
            dx, dy = x1 - x0, y1 - y0
            self.assertAlmostEqual(dx * p[0] + dy * p[1], 0, places=6)       # a streak never leaves its lane
            along = dx * d[0] + dy * d[1]
            wraps = round((120 - along) / period)                            # three frames at 40 px
            self.assertAlmostEqual(along, 120 - wraps * period, places=6)    # it fell 120 px, less whole wraps
            unwrapped += wraps == 0
        self.assertTrue(0.6 < unwrapped / len(before) < 0.8)                 # 120 of the 420 px period wrapped
        for sx, sy, tx, ty, _ in before:
            self.assertAlmostEqual(math.hypot(sx - tx, sy - ty), 50, places=9)

    def test_the_wrap_is_seamless(self):
        """Falling with wrap-around is the same as an endless periodic fall, so only one copy of a streak may show at a
        time: the copies one period (along the fall direction) before and after it lie wholly outside the area."""
        w, h = 300, 190
        for angle in (25, -40, 5, 80, 180):
            shape = {"type": "rain", "angle": angle, "speed": 33, "count": 150, "length": 60, "length_jitter": 0.4,
                     "x": 40, "y": 30, "w": w, "h": h, "seed": 2}
            a = math.radians(angle)
            d = (math.sin(a), math.cos(a))
            half_v = (w * abs(math.sin(a)) + h * abs(math.cos(a))) / 2          # extent of the area along the fall direction
            period = 2 * half_v + 60 * 1.4 + 2
            cx, cy = 40 + w / 2, 30 + h / 2
            checked = 0
            for f in range(0, 90, 7):
                for hx, hy, tx, ty, _ in vector.rain_streaks(shape, vector.rain_travel(shape, f), self.W, self.H):
                    head = (hx - cx) * d[0] + (hy - cy) * d[1]                    # head and tail positions along the fall
                    tail = (tx - cx) * d[0] + (ty - cy) * d[1]
                    for copy in (-period, period):
                        self.assertTrue(tail + copy >= half_v - 1e-9 or head + copy <= -half_v + 1e-9, (angle, f, copy))
                        checked += 1
                    self.assertGreaterEqual(head, -half_v - 1 - 1e-9)             # the streak itself sits in one period ...
                    self.assertLess(head, -half_v - 1 + period + 1e-9)           # ... that starts just above the area
            self.assertGreater(checked, 1000)

    def test_pixels_lie_along_the_streaks_that_lean_with_the_angle(self):
        for angle in (25, -25, 60, -80):
            shape = dict(self.RAIN, angle=angle, count=40, length=60)
            a = alpha(self.render(shape))
            hit, mirror = [], []
            for hx, hy, tx, ty, _ in vector.rain_streaks(shape, 0, self.W, self.H):
                for t in np.linspace(0.2, 0.9, 8):
                    x, y = tx + (hx - tx) * t, ty + (hy - ty) * t
                    mx = (hx + tx) - x                                           # the same streak leaning the other way
                    if 0 <= x < self.W and 0 <= mx < self.W and 0 <= y < self.H:
                        hit.append(a[int(y), int(x)])
                        mirror.append(a[int(y), int(mx)])
            self.assertGreater(len(hit), 100)
            self.assertGreater(np.mean(hit), 100, angle)                         # drawn where the geometry says ...
            self.assertLess(np.mean(mirror), 0.25 * np.mean(hit), angle)         # ... and not along the mirror image
        lean = vector.rain_streaks({"angle": 25, "count": 5}, 0, self.W, self.H)[0]
        self.assertTrue(lean[0] > lean[2] and lean[1] > lean[3])                 # the head is below and right of the tail

    def test_density_stays_constant_while_falling(self):
        shape = {"type": "rain", "count": 260, "speed": 37, "seed": 4}
        inside, top, bottom = [], 0, 0
        for f in range(0, 400, 3):
            heads = [(hx, hy) for hx, hy, *_ in vector.rain_streaks(shape, vector.rain_travel(shape, f), self.W, self.H)
                     if 0 <= hx < self.W and 0 <= hy < self.H]
            inside.append(len(heads))
            top += sum(hy < self.H / 2 for _, hy in heads)
            bottom += sum(hy >= self.H / 2 for _, hy in heads)
        self.assertLess(abs(np.mean(inside) / 260 - 1), 0.08)                 # about `count` streaks in the area ...
        self.assertTrue(0.7 * 260 < min(inside) and max(inside) < 1.3 * 260)  # ... at every frame
        self.assertTrue(0.85 < top / bottom < 1.18)                           # nothing piles up or thins out toward an edge
        early, late = alpha(self.render(shape, 0)), alpha(self.render(shape, 5000))
        self.assertAlmostEqual(late.sum() / early.sum(), 1, delta=0.15)       # the picture weighs the same at frame 5000

    def test_cadence_holds_the_picture(self):
        twos = [alpha(self.render(self.RAIN, f, step=2)) for f in range(5)]
        self.assertTrue((twos[0] == twos[1]).all() and (twos[2] == twos[3]).all())
        self.assertGreater((twos[0] != twos[2]).sum(), 300)
        self.assertGreater((twos[2] != twos[4]).sum(), 300)
        ones = [alpha(self.render(self.RAIN, f, step=1)) for f in range(2)]
        self.assertGreater((ones[0] != ones[1]).sum(), 300)
        threes = [alpha(self.render(self.RAIN, f, step=3)) for f in (3, 4, 5, 6)]
        self.assertTrue((threes[0] == threes[1]).all() and (threes[1] == threes[2]).all())
        self.assertGreater((threes[2] != threes[3]).sum(), 300)
        # and on twos it moves twice as far at once: the travel a drawing shows is speed x the held frame
        self.assertEqual(vector.rain_travel(self.RAIN, 4), 120)

    def test_area_clips_and_opacity_scales(self):
        shape = dict(self.RAIN, x=100, y=60, w=200, h=120, count=120)
        a = alpha(self.render(shape))
        self.assertEqual(a[:60].sum() + a[180:].sum() + a[:, :100].sum() + a[:, 300:].sum(), 0)
        self.assertGreater((a[60:180, 100:300] > 0).mean(), 0.01)
        small = alpha(self.render(shape, scale=0.5))                          # rendered at half size: same area, half the pixels
        self.assertEqual(small.shape, (135, 240))
        self.assertEqual(small[:30].sum() + small[90:].sum() + small[:, :50].sum() + small[:, 150:].sum(), 0)
        self.assertGreater((small[30:90, 50:150] > 0).mean(), 0.01)
        full = alpha(self.render(self.RAIN)).astype(float)
        half = alpha(self.render(dict(self.RAIN, opacity=0.5))).astype(float)
        self.assertAlmostEqual(half.sum() / full.sum(), 0.5, delta=0.02)
        self.assertIsNone(self.render(dict(self.RAIN, opacity=0)).getbbox())
        fade = dict(self.RAIN, speed=0, keys={"opacity": [key(0, 1), key(10, 0)]})
        self.assertAlmostEqual(alpha(self.render(fade, 5)).sum() / alpha(self.render(fade, 0)).sum(), 0.5, delta=0.05)
        windowed = dict(self.RAIN, **{"from": 4, "to": 8})
        self.assertEqual([self.render(windowed, f).getbbox() is not None for f in (3, 4, 7, 8)], [False, True, True, False])
        self.assertIsNone(self.render(dict(self.RAIN, count=0)).getbbox())
        self.assertIsNone(self.render(dict(self.RAIN, w=0)).getbbox())
        self.assertTrue(0 < alpha(self.render(dict(self.RAIN, x=-100, y=-100, w=300, h=200))).sum())  # an area may hang off the frame

    def test_a_streak_is_a_tapered_fading_quad(self):
        one = [(100.0, 150.0, 100.0, 50.0, 2.0)]                             # head, tail, half width at the head
        with mock.patch.object(vector, "rain_streaks", return_value=one):
            img = self.render({"type": "rain", "color": "#ffffff", "angle": 0})
        a = alpha(img)
        head_row, tail_row = a[145], a[55]                                    # t = 0.95 and t = 0.05 along the streak
        self.assertTrue(930 < head_row.sum() < 1045, head_row.sum())          # 2 x 1.935 px wide, alpha 1
        self.assertTrue(95 < tail_row.sum() < 140, tail_row.sum())            # 2 x 0.765 px wide, alpha 0.3
        self.assertEqual(a[101, 99], round(255 * vector.RAIN_FADE[6]))        # inside segment 6 of 12 (t = 0.51), fully covered
        self.assertEqual(a[101, 99], a[101, 100])
        self.assertEqual(a[:50].sum() + a[150:].sum(), 0)                     # it ends where its tail and head are
        self.assertEqual(a[:, :97].sum() + a[:, 103:].sum(), 0)               # no wider than the head
        for y in (55, 101, 145):
            self.assertTrue((a[y, 96:100] == a[y, 100:104][::-1]).all(), y)  # symmetric about its axis
        centre = [a[y, 99] + a[y, 100] for y in range(51, 149, 6)]
        self.assertEqual(centre, sorted(centre))                              # brighter toward the head, never dimmer
        self.assertGreater(centre[-1], 3 * centre[0])
        self.assertEqual(set(map(tuple, rgba(img)[a > 0][:, :3])), {(255, 255, 255)})

    def test_travel_sums_an_animated_speed(self):
        self.assertEqual(vector.rain_travel({"type": "rain"}, 10), 600)       # default speed 60
        self.assertEqual(vector.rain_travel({"type": "rain", "speed": 30}, 7), 210)
        self.assertEqual(vector.rain_travel({"type": "rain", "speed": 30}, -2), -60)
        ramp = {"type": "rain", "keys": {"speed": [key(0, 20), key(10, 60)]}}
        self.assertEqual(vector.rain_travel(ramp, 0), 0)
        self.assertAlmostEqual(vector.rain_travel(ramp, 5), sum(20 + 4 * t for t in range(5)))        # 140
        self.assertAlmostEqual(vector.rain_travel(ramp, 30), sum(20 + 4 * t for t in range(10)) + 20 * 60)
        # against a plain sum of the keyed values, for key lists with holds, fractions, a single key and the wrong order
        for keys in ([key(10, 20, "ease_in"), key(30, 90), key(50, 0, "hold"), key(60, 70)], [key(12.5, 30), key(20.5, 80)],
                     [key(5, 33)], [key(60, 70), key(10, 20)], [key(-10, 30), key(10, 90, "smooth")]):
            shape = {"type": "rain", "speed": 11, "keys": {"speed": keys}}
            ordered = sorted(keys, key=lambda k: k["f"])
            for frame in (-25, -3, 0, 1, 9, 10, 11, 30, 49, 61, 150):
                want = (sum(timing.track(ordered, t, 11) for t in range(frame)) if frame >= 0
                        else -sum(timing.track(ordered, t, 11) for t in range(frame, 0)))
                self.assertAlmostEqual(vector.rain_travel(shape, frame), want, places=7, msg=(keys, frame))
        # an animated speed moves a streak smoothly: no frame sees more than the top speed (the product speed(f) x f would jump)
        shape = {"type": "rain", "speed": 20, "speed_jitter": 0, "keys": {"speed": [key(0, 20), key(60, 100)]}}
        travel = [vector.rain_travel(shape, f) for f in range(0, 200)]
        steps = np.diff(travel)
        self.assertTrue((steps >= 20 - 1e-9).all() and (steps <= 100 + 1e-9).all())

    def test_keys_animate_any_field(self):
        turn = dict(self.RAIN, keys={"angle": [key(0, 0), key(10, 30)]})
        angle0, angle10 = (np.mean([(hx - tx) / math.hypot(hx - tx, hy - ty) for hx, hy, tx, ty, _ in
                                    vector.rain_streaks(vector._animate(turn, f), 0, self.W, self.H)]) for f in (0, 10))
        self.assertAlmostEqual(angle0, 0, places=9)
        self.assertAlmostEqual(angle10, 0.5, places=9)                        # sin 30 degrees
        heavier = dict(self.RAIN, keys={"count": [key(0, 20), key(10, 300)]})
        sparse, dense = (len(vector.rain_streaks(vector._animate(heavier, f), 0, self.W, self.H)) for f in (0, 10))
        self.assertGreater(dense, 8 * sparse)
        first = vector.rain_streaks(vector._animate(heavier, 0), 0, self.W, self.H)
        again = vector.rain_streaks(vector._animate(heavier, 10), 0, self.W, self.H)
        self.assertEqual(first[:5], again[:5])                                # streak i does not depend on the count
        self.assertGreater(alpha(self.render(heavier, 10)).sum(), 4 * alpha(self.render(heavier, 0)).sum())

    def test_caps_and_degenerate_areas(self):
        self.assertEqual(len(vector.rain_streaks({"count": 0}, 0, 1920, 1080)), 0)
        self.assertEqual(len(vector.rain_streaks({"w": 0}, 0, 1920, 1080)), 0)
        self.assertEqual(len(vector.rain_streaks({"count": -5}, 0, 1920, 1080)), 0)
        huge = vector.rain_streaks({"count": 10 ** 9}, 0, 1920, 1080)
        self.assertEqual(len(huge), len(vector.rain_streaks({"count": 2000}, 0, 1920, 1080)))
        self.assertLessEqual(len(vector.rain_streaks({"count": 2000, "angle": 45, "w": 100, "h": 1000}, 0, 1920, 1080)), 8000)

    def test_time_for_a_hd_frame(self):
        layer = make({"type": "rain", "count": 300, "seed": 3})
        vector.render_shapes(layer, 0, 1920, 1080)
        best = 1e9
        for f in (1, 2, 3):
            t = time.perf_counter()
            img = vector.render_shapes(layer, f, 1920, 1080)
            best = min(best, time.perf_counter() - t)
        print(f"\n  300 rain streaks at 1920x1080: {best * 1000:.0f} ms")
        self.assertEqual(img.size, (1920, 1080))
        self.assertLess(best, 1.0)


class GlowTest(unittest.TestCase):
    W, H = 200, 120

    def render(self, *shapes, f=0, **kw):
        return vector.render_shapes(make(*shapes), f, self.W, self.H, **kw)

    def glow(self, **kw):
        return dict({"type": "glow", "cx": 100.5, "cy": 60.5, "r": 50, "color": "#ff0080"}, **kw)

    def test_alpha_follows_the_formula(self):
        for falloff in (None, 0.5, 1, 2, 3, 6):
            img = self.render(self.glow(**({} if falloff is None else {"falloff": falloff})))
            a = alpha(img)
            p = 2 if falloff is None else falloff
            self.assertEqual(a[60, 100], 255)                                  # the center
            for off in (1, 5, 12, 25, 40, 49):                                 # pixel centers sit exactly off/50 radii away
                want = 255 * (1 - off / 50) ** p
                self.assertAlmostEqual(a[60, 100 + off], want, delta=0.6, msg=(falloff, off))
                self.assertAlmostEqual(a[60, 100 - off], want, delta=0.6)
                self.assertAlmostEqual(a[60 + off, 100], want, delta=0.6)
                self.assertAlmostEqual(a[60 - off, 100], want, delta=0.6)
            self.assertEqual(a[60, 150:].sum() + a[60, :50].sum(), 0)           # d >= 1 is clear
            self.assertTrue((rgba(img)[a > 0][:, :3] == (255, 0, 128)).all())   # one straight color
        scaled = alpha(self.render(self.glow(opacity=0.4)))
        self.assertEqual(scaled[60, 100], 102)                                 # opacity x alpha: 0.4 x 255
        self.assertAlmostEqual(scaled[60, 125], 0.4 * 255 * 0.25, delta=0.6)

    def test_it_is_a_circle_unless_given_ry(self):
        circle = alpha(self.render(self.glow()))
        disc = circle[60 - 49:60 + 50, 100 - 49:100 + 50]                      # 99 x 99 around the center pixel
        self.assertTrue((disc == disc[::-1]).all() and (disc == disc[:, ::-1]).all() and (disc == disc.T).all())
        ys, xs = np.nonzero(circle)
        self.assertEqual((xs.min(), xs.max(), ys.min(), ys.max()), (53, 147, 13, 107))   # beyond 47 px alpha rounds to 0
        oval = alpha(self.render(self.glow(ry=20)))
        ys, xs = np.nonzero(oval)
        self.assertEqual((xs.min(), xs.max(), ys.min(), ys.max()), (53, 147, 41, 79))
        self.assertAlmostEqual(oval[60 + 10, 100], 255 * 0.25, delta=0.6)      # 10 px of a 20 px radius: d = 0.5
        self.assertAlmostEqual(oval[60, 100 + 25], 255 * 0.25, delta=0.6)      # 25 px of a 50 px radius: d = 0.5
        self.assertAlmostEqual(oval[60 + 10, 100 + 25], 255 * (1 - math.sqrt(0.5)) ** 2, delta=0.6)

    def test_hard_disc_and_clipping(self):
        for falloff in (0, -3):
            a = alpha(self.render(self.glow(falloff=falloff, opacity=0.5)))
            self.assertEqual(set(np.unique(a)), {0, 128})
            self.assertAlmostEqual((a > 0).sum(), math.pi * 50 ** 2, delta=0.03 * math.pi * 50 ** 2)
        corner = alpha(self.render(self.glow(cx=0, cy=0)))
        self.assertGreater(corner[0, 0], 240)                                   # d = 0.7 px / 50 px: 248
        self.assertEqual(corner[:, 50:].sum() + corner[60:].sum(), 0)
        self.assertIsNone(self.render(self.glow(cx=-200)).getbbox())          # fully off the frame
        self.assertIsNone(self.render(self.glow(r=0)).getbbox())
        self.assertIsNone(self.render(self.glow(opacity=0)).getbbox())
        default = self.render({"type": "glow"})                                # the center of the frame, a quarter of its height
        self.assertEqual(default.getbbox(), (71, 31, 129, 89))                 # r = 30; alpha rounds to 0 beyond d = 0.956

    def test_scale_samples_pixel_centers(self):
        half = alpha(self.render(self.glow(), scale=0.5))
        self.assertEqual(half.shape, (60, 100))
        for x, y in ((50, 30), (60, 30), (50, 12), (70, 40), (25, 15)):
            dx, dy = ((x + 0.5) / 0.5 - 100.5) / 50, ((y + 0.5) / 0.5 - 60.5) / 50
            d = math.hypot(dx, dy)
            self.assertAlmostEqual(half[y, x], 255 * max(0.0, 1 - d) ** 2, delta=0.6)

    def test_keys_and_visibility(self):
        grow = self.glow(r=10, keys={"r": [key(0, 10), key(10, 40)], "opacity": [key(0, 1), key(10, 0.5)]})
        a5 = alpha(self.render(grow, f=5))                                     # r = 25, opacity = 0.75
        self.assertEqual(a5[60, 100], round(255 * 0.75))
        self.assertAlmostEqual(a5[60, 112], 255 * 0.75 * (1 - 12 / 25) ** 2, delta=0.6)
        self.assertEqual(a5[60, 126:].sum(), 0)
        windowed = self.glow(**{"from": 4, "to": 8})
        self.assertEqual([self.render(windowed, f=f).getbbox() is not None for f in (3, 4, 7, 8)], [False, True, True, False])

    def test_alpha_function_matches_the_formula(self):
        d = np.linspace(0, 1.4, 281)
        for p in (0, 0.5, 1, 2, 3.5):
            want = np.where(d < 1, np.clip(1 - d, 0, 1) ** p, 0.0)
            self.assertTrue(np.allclose(vector.glow_alpha(d, p), want))
        self.assertEqual(float(vector.glow_alpha(0.0)), 1.0)
        self.assertEqual(float(vector.glow_alpha(1.0)), 0.0)


class OrderAndRobustnessTest(unittest.TestCase):
    W, H = 200, 120

    def render(self, *shapes, f=0):
        return vector.render_shapes(make(*shapes), f, self.W, self.H)

    def test_effects_paint_in_list_order(self):
        red = {"type": "rect", "x": 0, "y": 0, "w": 200, "h": 120, "fill": "#ff0000"}
        blue = {"type": "rect", "x": 90, "y": 50, "w": 30, "h": 20, "fill": "#0000ff"}
        light = {"type": "glow", "cx": 100, "cy": 60, "r": 90, "color": "#ffffff"}
        lone = rgba(self.render(light))
        stack = rgba(self.render(red, light, blue))
        self.assertEqual(tuple(stack[60, 100]), (0, 0, 255, 255))               # the blue rect is on top of the glow
        a = lone[40, 60, 3] / 255                                               # red under a white glow of this alpha
        want = (255, round(255 * a), round(255 * a), 255)
        for got, w in zip(stack[40, 60], want):
            self.assertAlmostEqual(got, w, delta=1)
        under = rgba(self.render(blue, light))                                  # a glow over the rect lightens it
        self.assertTrue(under[60, 100, 0] > 100 and under[60, 100, 2] == 255)
        rain = {"type": "rain", "count": 300, "color": "#ffffff", "seed": 1, "width": 3}
        over = rgba(self.render(red, rain))
        rain_only = rgba(self.render(rain))
        hit = (rain_only[..., 3] > 0) & (rain_only[..., 3] < 255)
        self.assertGreater(hit.sum(), 20)
        for y, x in list(zip(*np.nonzero(hit)))[:40]:                           # partial-alpha rain blends over the red
            a = rain_only[y, x, 3] / 255
            self.assertAlmostEqual(over[y, x, 1], 255 * a, delta=1.5)
            self.assertEqual(over[y, x, 3], 255)
        # pen shapes on both sides of an effect still antialias like a single run
        self.assertEqual(tuple(rgba(self.render(red, light, red))[60, 100]), (255, 0, 0, 255))

    def test_malformed_effects_are_skipped(self):
        ok = {"type": "rect", "x": 0, "y": 0, "w": 10, "h": 10, "fill": "#00ff00"}
        for bad in ({"type": "rain", "count": "lots"}, {"type": "rain", "angle": float("nan")}, {"type": "rain", "speed": float("inf")},
                    {"type": "rain", "w": "wide"}, {"type": "glow", "r": "abc"}, {"type": "glow", "r": float("inf")},
                    {"type": "glow", "cx": [1, 2]}, {"type": "glow", "falloff": "x"}, {"type": "rain", "keys": {"speed": [{"f": 0}]}}):
            img = self.render(bad, ok)
            self.assertEqual(tuple(rgba(img)[5, 5]), (0, 255, 0, 255), bad)
        # null means "use the default"
        self.assertIsNotNone(self.render({"type": "rain", "angle": None, "count": None, "speed": None, "x": None}).getbbox())
        self.assertIsNotNone(self.render({"type": "glow", "r": None, "falloff": None, "opacity": None}).getbbox())


class ComposeFxTest(unittest.TestCase):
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

    def test_vector_layer_with_rain_and_glow(self):
        studio = self.studio
        sid = studio.create_shot(studio.create_project("Night", width=480, height=270, fps=24)["id"], "Shot", duration=24)["id"]
        studio.add_layer(sid, "vector", "Lights and rain", step=2, shapes=[
            {"type": "glow", "cx": 240, "cy": 135, "r": 120, "color": "#ff0080"},
            {"type": "rain", "count": 120, "seed": 2}])
        shot = studio.shot(sid)
        frames = [np.asarray(compose.render_frame(studio.store, shot, f, mode="final")).astype(int) for f in range(4)]
        self.assertEqual(frames[0].shape, (270, 480, 3))
        self.assertGreater(frames[0][135, 240, 0], 200)                          # magenta light on black
        self.assertEqual(frames[0][5, 5].tolist(), [0, 0, 0])                    # outside the pool and no streak: still black
        self.assertTrue((frames[0] == frames[1]).all() and (frames[2] == frames[3]).all())  # held on twos
        self.assertGreater((frames[0] != frames[2]).any(axis=2).sum(), 300)       # the rain moved
        half = np.asarray(compose.render_frame(studio.store, shot, 0, mode="final", size=(240, 135)))
        self.assertEqual(half.shape, (135, 240, 3))
        self.assertGreater(int(half[67, 120, 0]), 200)


@unittest.skipUnless(NODE, "node is not installed")
class BrowserParityTest(unittest.TestCase):
    """web/js/stage-vector.js computes the same streaks and glow curve as animator/vector.py (the browser twin)."""

    SCRIPT = r"""
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const V = await import(pathToFileURL(process.env.STAGE_VECTOR).href);
const spec = JSON.parse(readFileSync(0, 'utf8'));
const out = { rain: [], glow: [], constants: { fade: V.RAIN_FADE, tail: V.RAIN_TAIL, max: V.RAIN_MAX, pool: V.RAIN_POOL }, types: V.SHAPE_TYPES };
for (const c of spec.rain) {
  const frame = Math.floor(Math.trunc(c.f) / c.step) * c.step;
  try {
    const n = (name, d) => V.numAt(c.shape, name, d, c.f);
    const travel = V.rainTravel(c.shape, frame);
    out.rain.push({ travel, streaks: V.rainStreaks(n, c.shape.seed, travel, c.W, c.H) });
  } catch (e) { out.rain.push({ error: String(e.message || e) }); }
}
for (const g of spec.glow) out.glow.push({ alpha: g.d.map((d) => V.glowAlpha(d, g.falloff)), stops: V.glowStops(g.falloff) });
out.valid = V.validateShapes(spec.valid);
process.stdout.write(JSON.stringify(out));
"""

    @classmethod
    def setUpClass(cls):
        W, H = 1920, 1080
        cls.cases = []
        shapes = [
            ({"type": "rain"}, (0, 1, 2, 7, 100, 5000)),
            ({"type": "rain", "seed": 7}, (0, 5)), ({"type": "rain", "seed": 7.0}, (0, 5)), ({"type": "rain", "seed": "storm"}, (0,)),
            ({"type": "rain", "seed": None}, (0,)), ({"type": "rain", "angle": -25}, (0, 9)),
            ({"type": "rain", "angle": 80, "count": 500}, (0, 3)), ({"type": "rain", "angle": 135, "speed": -40}, (0, 11)),
            ({"type": "rain", "x": 300, "y": 200, "w": 640, "h": 480, "count": 120, "seed": 4}, (0, 8, 33)),
            ({"type": "rain", "w": 100, "h": 1000, "angle": 45}, (0, 8)),
            ({"type": "rain", "length_jitter": 1, "speed_jitter": 1, "count": 80}, (0, 40)),
            ({"type": "rain", "length_jitter": 9, "speed_jitter": -3, "count": 5000}, (0, 4)),
            ({"type": "rain", "speed": None, "angle": None, "count": None}, (0, 10)),
            ({"type": "rain", "angle": "steep"}, (0,)), ({"type": "rain", "count": "lots"}, (0,)), ({"type": "rain", "w": 0}, (0,)),
            ({"type": "rain", "keys": {"speed": [key(0, 20), key(24, 100, "ease_in_out")]}}, (0, 10, 24, 200, 5000)),
            ({"type": "rain", "keys": {"speed": [key(10, 20, "ease_in"), key(30, 90), key(50, 0, "hold"), key(60, 70)]}}, (0, 11, 49, 61, 1000)),
            ({"type": "rain", "keys": {"speed": [key(60, 70), key(10, 20)]}}, (0, 35, 80)),
            ({"type": "rain", "keys": {"speed": [key(12.5, 30), key(20.5, 80)]}}, (0, 13, 22, 40)),
            ({"type": "rain", "keys": {"angle": [key(0, 0), key(48, 30)], "count": [key(0, 0), key(48, 400)]}}, (0, 24, 48, 60)),
            ({"type": "rain", "keys": {"x": [key(0, 0), key(24, 800)], "w": [key(0, 400), key(24, 1000)]}}, (0, 12, 24)),
        ]
        for shape, frames in shapes:
            for f in frames:
                for step in (1, 2, 3):
                    cls.cases.append({"shape": shape, "f": f, "step": step, "W": W, "H": H})
        for f in (-5, -1, 0.5, 3.5):
            for step in (1, 2):
                cls.cases.append({"shape": {"type": "rain", "keys": {"speed": [key(-10, 30), key(10, 90)]}}, "f": f, "step": step, "W": W, "H": H})
        d = [i / 997 for i in range(1100)] + [1, 1.5, 3, 0.999999, 1e-9]
        cls.glows = [{"d": d, "falloff": p} for p in (0, 0.1, 0.5, 1, 1.5, 2, 3, 5, 16, -1)]
        cls.valid = [{"type": "rain"}, {"type": "glow", "r": 40, "color": "#ff0080"},
                     {"type": "rain", "count": 10, "angle": -20, "keys": {"speed": [key(0, 10)]}}]
        env = dict(os.environ, STAGE_VECTOR=str(ROOT / "web" / "js" / "stage-vector.js"))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", cls.SCRIPT], input=json.dumps(
            {"rain": cls.cases, "glow": cls.glows, "valid": cls.valid}), env=env, capture_output=True, text=True, timeout=120)
        if run.returncode:
            raise unittest.SkipTest(f"node could not load web/js/stage-vector.js: {run.stderr.strip()[:300]}")
        cls.js = json.loads(run.stdout)

    def test_constants_and_types_match(self):
        c = self.js["constants"]
        self.assertEqual((tuple(c["fade"]), c["tail"], c["max"], c["pool"]),
                         (vector.RAIN_FADE, vector.RAIN_TAIL, vector.RAIN_MAX, vector.RAIN_POOL))
        self.assertIn("rain", self.js["types"])
        self.assertIn("glow", self.js["types"])
        self.assertEqual(self.js["valid"], [])

    def test_rain_streaks_are_the_same_numbers(self):
        compared = 0
        for case, got in zip(self.cases, self.js["rain"]):
            shape, f, step = case["shape"], case["f"], case["step"]
            try:
                travel = vector.rain_travel(shape, int(f) // step * step)
                want = vector.rain_streaks(vector._animate(shape, f), travel, case["W"], case["H"])
            except (ValueError, TypeError):
                self.assertIn("error", got, case)                               # both sides refuse the same shapes
                continue
            self.assertNotIn("error", got, case)
            self.assertEqual(len(want), len(got["streaks"]), case)
            self.assertAlmostEqual(travel, got["travel"], delta=1e-9 * max(1, abs(travel)))
            for a, b in zip(want, got["streaks"]):
                for x, y in zip(a, b):
                    self.assertAlmostEqual(x, y, delta=1e-9, msg=case)
            compared += len(want)
        self.assertGreater(compared, 50000)

    def test_glow_curve_and_gradient_stops(self):
        for g, got in zip(self.glows, self.js["glow"]):
            want = vector.glow_alpha(np.array(g["d"]), g["falloff"])
            self.assertTrue(np.allclose(want, got["alpha"], atol=1e-12, rtol=0), g["falloff"])
            if g["falloff"] < 0:
                continue
            stops = np.array(got["stops"])
            self.assertEqual((stops[0].tolist(), stops[-1].tolist()), ([0.0, 1.0], [1.0, 0.0]))
            self.assertTrue((np.diff(stops[:, 0]) >= 0).all())
            dd = np.linspace(0, 1, 4001)                                        # the browser's gradient between its stops
            worst = np.abs(np.interp(dd, stops[:, 0], stops[:, 1]) - vector.glow_alpha(dd, g["falloff"])).max() * 255
            self.assertLess(worst, 0.5, (g["falloff"], worst))                  # under half an alpha level of 255


if __name__ == "__main__":
    unittest.main()
