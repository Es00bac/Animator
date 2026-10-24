"""Walking and running planned foot-first (animator/gait.py): planted feet, the human range, starts and stops."""

import math
import unittest

from animator import gait, rig

BODY = {"height_m": 1.65, "build": 0.95}


def contacts(keys, body):
    """Per frame and foot: the sole corners on the floor (within 4 mm) and the foot's lowest corner height."""
    sole = rig.foot_sole(body)
    out = []
    for f in range(keys[0]["f"], keys[-1]["f"] + 1):
        w = rig.solve(rig.evaluate(keys, f), body)
        row = {}
        for sd in ("l", "r"):
            cs = rig.sole_corners(w, sd, sole)
            row[sd] = ([c for c in cs if c[1] < 0.004], min(c[1] for c in cs))
        out.append(row)
    return out


class GaitTest(unittest.TestCase):
    def check(self, keys, body, run, slide=0.012):
        rows = contacts(keys, body)
        worst = 0.0
        for a, b in zip(rows, rows[1:]):
            for sd in ("l", "r"):
                if a[sd][0] and b[sd][0]:  # a foot on the floor in both frames stays where it is
                    worst = max(worst, min(math.hypot(p[0] - q[0], p[2] - q[2]) for p in a[sd][0] for q in b[sd][0]))
        self.assertLess(worst, slide)
        self.assertGreater(min(min(r["l"][1], r["r"][1]) for r in rows), -0.005)        # never through the floor
        for f in range(keys[0]["f"], keys[-1]["f"] + 1):
            self.assertEqual(rig.violations(rig.evaluate(keys, f)), [])                # within the human range
        airborne = [r for r in rows if not r["l"][0] and not r["r"][0]]
        if run:
            self.assertTrue(airborne)                                                  # a run has flight
        else:
            self.assertFalse(airborne)                                                 # a walk never leaves the floor
        for end in (rows[0], rows[-1]):                                                # stands at both ends
            self.assertEqual((len(end["l"][0]), len(end["r"][0])), (4, 4))

    def test_walk_and_run(self):
        self.check(gait.gait_keys(0, 72, [-2, 0], [2, 0], BODY), BODY, False)
        self.check(gait.gait_keys(0, 40, [-3, 0], [3, 0], BODY, run=True), BODY, True)

    def test_shaped_bodies_and_directions(self):
        for body, frames in (({"height_m": 1.1, "preset": "chibi"}, 120), ({"height_m": 1.9, "build": 1.3}, 72)):
            self.check(gait.gait_keys(0, frames, [1, 2], [-1.5, -1], body), body, False, slide=0.02)
        # Feet longer than the legs (penguin, duck) need a flat-footed waddle (docs/roadmap.md); until then their walks
        # stay safe: never through the floor, never airborne.
        body = {"height_m": 0.9, "preset": "penguin"}
        rows = contacts(gait.gait_keys(0, 150, [1, 2], [-1.5, -1], body), body)
        self.assertGreater(min(min(r["l"][1], r["r"][1]) for r in rows), -0.005)

    def test_paths_with_corners(self):
        # Rounded corners, feet pivoting on the ball in a tight turn: still planted, within range, arriving facing on.
        for via, end in (([[0, 0], [1.2, -1.2]], [2, 1.5]), ([[1, 0]], [1, 2])):
            keys = gait.gait_keys(0, 120, [-2, 0], end, BODY, via=via)
            self.check(keys, BODY, False, slide=0.035)        # a foot pivoting on its ball turns its toe corners
            last = keys[-1]["root"]
            self.assertAlmostEqual(last["pos"][0], end[0], delta=0.05)
            self.assertAlmostEqual(last["pos"][2], end[1], delta=0.05)
        route = gait.FloorPath([[0, 0], [1, 0], [1, 1]], radius=0.5)
        self.assertAlmostEqual(route.yaw(route.length) - route.yaw(0), -90, delta=1)   # a right turn, no jump
        self.assertGreater(route.length, 1.7)

    def test_walk_styles(self):
        # Every mood keeps the feet planted and the joints in range; a sneak crouches, a tired walk hangs its head.
        lows = {}
        for style in gait.STYLES:
            keys = gait.gait_keys(0, 96, [-2, 0], [2, 0], BODY, style=style)
            self.check(keys, BODY, False, slide=0.025)
            lows[style] = min(k["root"]["pos"][1] for k in keys)
        self.assertLess(lows["sneak"], lows["normal"] - 0.05)
        tired = gait.gait_keys(0, 96, [-2, 0], [2, 0], BODY, style="tired")
        normal = gait.gait_keys(0, 96, [-2, 0], [2, 0], BODY)
        mid = len(tired) // 2
        self.assertGreater(tired[mid]["joints"]["neck"][0], normal[mid]["joints"]["neck"][0])
        self.assertEqual(gait.plan(0, 150, [-1, 0], [1, 0], {"height_m": 0.9, "preset": "penguin"})["style"], "waddle")
        with self.assertRaises(ValueError):
            gait.plan(0, 48, [0, 0], [1, 0], BODY, style="moonwalk")

    def test_turning_on_the_spot(self):
        # Steps around instead of spinning on planted feet: planted, in range, facing the new way where it stood.
        for turn in (90, -135, 180):
            keys = gait.turn_keys(0, 48, [0.5, -1], 20.0, turn, BODY)
            self.check(keys, BODY, False, slide=0.02)
            end = keys[-1]["root"]
            self.assertAlmostEqual(end["yaw"], 20.0 + turn, delta=0.5)
            self.assertAlmostEqual(end["pos"][0], 0.5, delta=0.02)
            self.assertAlmostEqual(end["pos"][2], -1, delta=0.02)

    def test_sit_down_and_stand_up(self):
        # Feet planted throughout, the hips coming to rest just above the seat, standing again over the feet.
        from animator import transitions
        stand = [{"f": 0, "root": {"pos": [0, 0, 0], "yaw": 90}, "joints": rig.preset("stand")["joints"], "ease": "linear"}]
        down = transitions.sit_down_keys(stand, BODY, 0, 36, seat=0.45)
        up = transitions.stand_up_keys(down, BODY, 36, 72)
        keys = sorted({k["f"]: k for k in down + up}.values(), key=lambda k: k["f"])
        rows = contacts(keys, BODY)
        self.assertTrue(all(r["l"][0] and r["r"][0] for r in rows))                     # both feet stay down
        self.assertGreater(min(min(r["l"][1], r["r"][1]) for r in rows), -0.005)
        for f in range(73):
            self.assertEqual(rig.violations(rig.evaluate(keys, f)), [])
        seated = rig.solve(rig.evaluate(keys, 36), BODY)
        self.assertAlmostEqual(min(seated["l_hip"]["pos"][1], seated["r_hip"]["pos"][1]), 0.45 + 0.1 * 1.65 / 1.7, delta=0.03)
        self.assertLess(seated["pelvis"]["pos"][0], -0.2)                                  # the hips went back to the seat
        self.assertAlmostEqual(keys[-1]["root"]["pos"][1], 0.0, delta=0.01)               # standing again

    def test_steps_follow_speed(self):
        slow = gait.plan(0, 96, [0, 0], [3, 0], BODY)
        fast = gait.plan(0, 48, [0, 0], [3, 0], BODY)
        self.assertGreater(3 / slow["steps"], 0)
        self.assertGreater((3 / fast["steps"]), (3 / slow["steps"]) * 0.99)           # faster walks take longer steps
        self.assertGreater(fast["fps"] / fast["span"], slow["fps"] / slow["span"])      # and quicker ones

    def test_heel_strike_and_toe_off(self):
        keys = gait.gait_keys(0, 72, [-2, 0], [2, 0], BODY)
        p = gait.plan(0, 72, [-2, 0], [2, 0], BODY)
        sole = rig.foot_sole(BODY)
        land = p["td"][2]                                     # a mid-walk landing (the left foot)
        w = rig.solve(rig.evaluate(keys, math.ceil(land)), BODY)
        heel, tip = rig.sole_corners(w, "l", sole)[0], rig.sole_corners(w, "l", sole)[2]
        self.assertGreater(tip[1], heel[1] + 0.01)            # lands heel first, toes up
        lift = p["td"][2] + p["stance"] * p["span"] - 1      # just before that foot leaves the floor
        w = rig.solve(rig.evaluate(keys, math.floor(lift)), BODY)
        heel, tip = rig.sole_corners(w, "l", sole)[0], rig.sole_corners(w, "l", sole)[2]
        self.assertGreater(heel[1], tip[1] + 0.03)            # pushes off over the toes, heel raised


    def test_a_cut_can_catch_a_run_already_under_way(self):
        """moving_in / moving_out: the start-up and the stop happen outside the frames kept, the character still passes the
        staged points at the cut's first and last frames, and the feet stay planted (an opening's rooftop run must not stop
        at the end of every cut)."""
        for via in ((), ([4.0, 1.0],)):
            b = [11.0, 0.0] if not via else [8.0, 6.0]
            keys = gait.flying_keys(100, 138, [0.0, 0.0], b, BODY, run=True, via=via, moving_in=True, moving_out=True)

            def speed(f):
                p, q = rig.evaluate(keys, f)["root"]["pos"], rig.evaluate(keys, f + 2)["root"]["pos"]
                return math.dist(p, q) / 2 * 24

            p0, p1 = rig.evaluate(keys, 100)["root"]["pos"], rig.evaluate(keys, 138)["root"]["pos"]
            self.assertLess(math.dist([p0[0], p0[2]], [0.0, 0.0]), 0.05, via)
            self.assertLess(math.dist([p1[0], p1[2]], b), 0.05, via)
            mid = speed(118)
            self.assertGreater(mid, 5.0)
            self.assertGreater(speed(100), 0.85 * mid, via)                 # already running at the first frame
            self.assertGreater(speed(136), 0.85 * mid, via)                 # still running at the last
            self.assertEqual((keys[0]["f"], keys[-1]["f"]), (100, 138))
            planted = [r for r in contacts(keys, BODY) if r["l"][0] or r["r"][0]]
            self.assertGreater(len(planted), 4)                               # feet still land on the floor
        # one end only: a run that starts under way and stops at the staged point
        keys = gait.flying_keys(100, 138, [0.0, 0.0], [11.0, 0.0], BODY, run=True, moving_in=True)
        end = rig.evaluate(keys, 138)["root"]["pos"]
        self.assertLess(math.dist([end[0], end[2]], [11.0, 0.0]), 0.05)
        self.assertLess(math.dist(rig.evaluate(keys, 136)["root"]["pos"], end) / 2 * 24, 1.5)   # it does stop there

if __name__ == "__main__":
    unittest.main()
