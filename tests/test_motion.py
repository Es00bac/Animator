"""The studio side of the Motion tools (docs/design.md "Gait", "Previewing a motion"). The walk, turn, jump, sit and stand routes
answer `"preview": true` with the plan and change nothing; a pace sets the time of a walk from the length of its path; what a person
is told before applying (the footsteps, "too fast to walk, give it N more frames") is true; and a request is never applied by a
flag that was not understood."""

import json
import math
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from animator import gait, rig, server


class MotionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.studio = server.build(Path(self.tmp.name) / "data", start_engine=False)
        server.Handler.studio = self.studio
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        s = self.studio
        self.project = s.create_project("Film")
        self.shot = s.create_shot(self.project["id"], "Yard", duration=240)
        self.sid = self.shot["id"]
        self.cast = s.add_cast(self.sid, s.create_asset("character", "Bob", "a courier")["id"], pos=[0, 0, 0])
        self.cid = self.cast["id"]
        self.stool = s.add_object(self.sid, "Stool", "box", [0.0, 0.0, -0.3], [0.5, 0.45, 0.5])     # right behind Bob
        self.table = s.add_object(self.sid, "Table", "box", [3.0, 0.0, -0.3], [1.2, 0.75, 0.6])     # far away, and too high
        self.base = f"/api/shots/{self.sid}/cast/{self.cid}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.studio.engine.stop()
        self.tmp.cleanup()

    def call(self, method, path, body=None, why=None, agent="user"):
        req = urllib.request.Request(self.url + path, method=method, data=json.dumps(body or {}).encode(),
                                     headers={"Content-Type": "application/json", "X-Animator-Agent": agent})
        if why:
            req.add_header("X-Animator-Why", urllib.parse.quote(why))
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"null")

    def state(self):
        """Everything a motion could change or announce: the shot as stored, the actions the director reads, the event stream."""
        return (json.dumps(self.studio.shot(self.sid), sort_keys=True), len(self.studio.store.list("actions")), self.studio.bus.seq)

    def preview(self, route, body, **kw):
        code, out = self.call("POST", f"{self.base}/{route}", {**body, "preview": True}, **kw)
        self.assertEqual(code, 200, out)
        return out

    def keys(self, cast_id=None):
        return next(c for c in self.studio.shot(self.sid)["cast"] if c["id"] == (cast_id or self.cid))["keys"]

    # -- a preview is free ---------------------------------------------------------------------------------------------
    def test_a_preview_changes_nothing_and_asks_no_reason(self):
        before = self.state()
        walk = {"start": 12, "to": [3, 1], "via": [[1, -1]], "pace": "walk"}
        requests = [
            ("walk", walk),
            ("walk", {"start": 12, "end": 60, "to": [2, 1], "style": "tired"}),
            ("walk", {"start": 12, "end": 20, "to": [6, 1]}),                                   # too fast: a run, with a note
            ("turn", {"start": 0, "end": 24, "toward": [2, 2]}),
            ("turn", {"start": 0, "end": 24, "yaw": -90}),
            ("jump", {"start": 0, "end": 24, "to": [2, 0], "height": 0.8}),
            ("sit", {"start": 0, "f": 30, "object_id": self.stool["id"]}),
            ("sit", {"start": 0, "f": 30, "object_id": self.table["id"]}),
            ("sit", {"f": 30, "seat": 0}),
            ("stand", {"start": 0, "f": 24}),
        ]
        for route, body in requests:
            for agent in ("user", "claude"):                       # the person gives no reason; an agent never needs one
                out = self.preview(route, body, agent=agent)
                self.assertTrue(out["preview"], (route, body))
                self.assertEqual(self.state(), before, (route, body))   # nothing saved, nothing announced, no action recorded
        # The same request for real is an edit: the person is asked why, and nothing happens until they say.
        code, out = self.call("POST", f"{self.base}/walk", walk)
        self.assertEqual(code, 428, out)
        self.assertEqual(self.state(), before)
        code, out = self.call("POST", f"{self.base}/walk", walk, why="Bob crosses to the stool")
        self.assertEqual(code, 200, out)
        self.assertNotEqual(self.state(), before)
        self.assertEqual(self.studio.recent_actions(0)[-1]["why"], "Bob crosses to the stool")

    def test_a_walk_applied_ends_where_the_preview_said(self):
        plan = self.preview("walk", {"start": 12, "to": [3, 1], "via": [[1, -1]], "pace": "walk"})
        # Applying what the preview worked out (its end frame, not the pace again) gives exactly that plan.
        code, done = self.call("POST", f"{self.base}/walk", {"start": 12, "end": plan["end"], "to": [3, 1], "via": [[1, -1]]},
                               why="the walk I looked at")
        self.assertEqual((code, done["end"], done["start"]), (200, plan["end"], 12))
        self.assertNotIn("note", done)
        keys = self.keys()
        end = rig.evaluate(keys, plan["end"])["root"]["pos"]
        self.assertAlmostEqual(end[0], 3, delta=0.05)
        self.assertAlmostEqual(end[2], 1, delta=0.05)
        # The pace asked for the real thing gives the same time as its preview.
        code, again = self.call("POST", f"{self.base}/walk", {"start": 120, "to": [0, 0], "pace": "walk"}, why="back again")
        check = self.preview("walk", {"start": 120, "to": [0, 0], "pace": "walk"})
        self.assertEqual((code, again["end"]), (200, check["end"]))

    def test_the_footsteps_shown_are_where_the_feet_land(self):
        body = self.cast["body"]
        for style in ("normal", "sneak", "waddle"):
            req = {"start": 0, "end": 110, "to": [3, 1], "via": [[1, -1.2]], "style": style}
            plan = self.preview("walk", req)
            self.assertEqual(plan["style"], style)
            self.assertGreaterEqual(plan["steps"], 6)
            sides = [s["side"] for s in plan["footsteps"]]
            self.assertTrue(all(a != b for a, b in zip(sides, sides[1:])), sides)       # left, right, left...
            self.assertEqual(set(sides), {"l", "r"})
            self.assertEqual([s["f"] for s in plan["footsteps"]], sorted(s["f"] for s in plan["footsteps"]))
            self.assertTrue(all(plan["start"] < s["f"] < plan["end"] for s in plan["footsteps"]))
            code, _ = self.call("POST", f"{self.base}/walk", req, why=f"a {style} walk")
            self.assertEqual(code, 200)
            keys = self.keys()
            for st in plan["footsteps"]:
                world = rig.solve(rig.evaluate(keys, st["f"] + 4), body)             # the foot has just come down and is flat
                ankle = world[f"{st['side']}_ankle"]["pos"]
                self.assertLess(math.hypot(ankle[0] - st["x"], ankle[2] - st["z"]), 0.03, (style, st))

    def test_a_runs_footsteps_are_where_the_feet_land_too(self):
        req = {"start": 0, "to": [6, 2], "via": [[3, -1]], "pace": "run"}
        plan = self.preview("walk", req)
        self.assertEqual(plan["gait"], "run")
        code, _ = self.call("POST", f"{self.base}/walk", {"start": 0, "end": plan["end"], "to": [6, 2], "via": [[3, -1]], "run": True},
                            why="a run")
        self.assertEqual(code, 200)
        keys = self.keys()
        for st in plan["footsteps"]:
            ankle = rig.solve(rig.evaluate(keys, round(st["f"]) + 1), self.cast["body"])[f"{st['side']}_ankle"]["pos"]   # a running foot is down just after it lands
            self.assertLess(math.hypot(ankle[0] - st["x"], ankle[2] - st["z"]), 0.03, st)

    # -- time from a pace ---------------------------------------------------------------------------------------------------
    def test_a_pace_sets_the_time_from_the_path(self):
        path = {"start": 0, "to": [4, 1.5], "via": [[1.5, -1]]}
        got = {pace: self.preview("walk", {**path, "pace": pace}) for pace in gait.PACES}
        for pace, out in got.items():
            self.assertEqual(out["end"], out["start"] + out["frames"], pace)
            self.assertEqual(out["gait"], "run" if pace == "run" else "walk", pace)
            self.assertAlmostEqual(out["speed"] / gait.pace_speed(pace, self.cast["body"]), 1.0, delta=0.1, msg=pace)
            self.assertFalse(out["capped"], pace)
            self.assertEqual(out["note"], "", pace)
        frames = [got[p]["frames"] for p in ("stroll", "walk", "brisk", "run")]
        self.assertEqual(frames, sorted(set(frames), reverse=True))                      # each pace is quicker than the one before
        # Longer paths take longer, in proportion.
        far = self.preview("walk", {"start": 0, "to": [8, 3], "via": [[3, -2]], "pace": "walk"})
        self.assertGreater(far["frames"], 1.5 * got["walk"]["frames"])
        # Other bodies take their own legs' time: the same path takes a chibi longer than Bob.
        for name, body in (("chibi", {"height_m": 1.1, "preset": "chibi"}), ("tall", {"height_m": 1.95, "build": 1.2})):
            for pace in ("walk", "run"):
                frames = gait.pace_frames([0, 0], [4, 1.5], body, pace, 24.0, [[1.5, -1]])
                target = gait.pace_speed(pace, body)
                self.assertAlmostEqual(frames["speed"] / target, 1.0, delta=0.1, msg=(name, pace))
        self.assertGreater(gait.pace_frames([0, 0], [4, 1.5], {"height_m": 1.1, "preset": "chibi"}, "walk", 24.0)["frames"],
                           gait.pace_frames([0, 0], [4, 1.5], {"height_m": 1.7}, "walk", 24.0)["frames"])

    def test_a_walk_needs_an_end_or_a_pace_and_says_so(self):
        for body, words in (({"start": 0, "to": [2, 0]}, "how fast it goes"), ({"start": 0, "to": [2, 0], "pace": "dash"}, "pace is one of"),
                            ({"start": 0, "to": [0.01, 0], "pace": "walk"}, "too close to walk"),
                            ({"start": 0, "end": 2, "to": [2, 0]}, "at least 4 frames"), ({"start": 0, "end": 40, "to": [2, 0], "style": "cool"}, "style is one of")):
            before = self.state()
            code, out = self.call("POST", f"{self.base}/walk", {**body, "preview": True})
            self.assertEqual(code, 400, body)
            self.assertIn(words, out["error"], body)
            self.assertEqual(self.state(), before)

    # -- what a person is told ------------------------------------------------------------------------------------------------
    def test_too_fast_to_walk_is_said_and_the_extra_time_really_keeps_it_a_walk(self):
        s = self.studio
        pip = s.add_cast(self.sid, s.create_asset("character", "Pip", "a penguin", body={"height_m": 0.9, "preset": "penguin"})["id"],
                         pos=[0, 0, 0])
        for who, base in (("Bob", self.base), ("Pip", f"/api/shots/{self.sid}/cast/{pip['id']}")):
            def plan(end):
                code, out = self.call("POST", f"{base}/walk", {"start": 0, "end": end, "to": [3, 1], "via": [[1, -1]], "preview": True})
                self.assertEqual(code, 200, out)
                return out
            fast = plan(10)
            self.assertEqual(fast["gait"], "run", who)
            self.assertTrue(fast["became_run"], who)
            self.assertIn("too fast to walk", fast["note"])
            self.assertIn(f"{fast['walk_more_frames']} more frames to keep it a walk", fast["note"])
            self.assertGreater(fast["walk_more_frames"], 10, who)
            slow = plan(10 + fast["walk_more_frames"])                    # the time the note asked for: a walk, with nothing to say
            self.assertEqual((slow["gait"], slow["became_run"], slow["note"]), ("walk", False, ""), who)
            self.assertTrue(plan(10 + fast["walk_more_frames"] - 1)["became_run"], f"{who}: one frame fewer is the least")

    def test_a_run_that_is_too_fast_to_run_says_how_much_time_fixes_it(self):
        code, fast = self.call("POST", f"{self.base}/walk", {"start": 0, "end": 12, "to": [8, 1], "run": True, "preview": True})
        self.assertEqual(code, 200, fast)
        self.assertEqual(fast["gait"], "run")
        self.assertGreater(fast["more_frames"], 0)
        self.assertIn("feet may skate", fast["note"])
        self.assertIn(f"{fast['more_frames']} more frames to fix it", fast["note"])
        code, fixed = self.call("POST", f"{self.base}/walk", {"start": 0, "end": 12 + fast["more_frames"], "to": [8, 1], "run": True, "preview": True})
        self.assertEqual((fixed["more_frames"], fixed["note"]), (0, ""))

    def test_a_pace_the_legs_cannot_walk_is_the_fastest_walk_they_have(self):
        s = self.studio
        pip = s.add_cast(self.sid, s.create_asset("character", "Pip", "a penguin", body={"height_m": 0.9, "preset": "penguin"})["id"],
                         pos=[0, 0, 0])
        code, out = self.call("POST", f"/api/shots/{self.sid}/cast/{pip['id']}/walk",
                              {"start": 0, "to": [4, 1.5], "via": [[1.5, -1]], "pace": "brisk", "preview": True})
        self.assertEqual(code, 200, out)
        self.assertTrue(out["capped"])
        self.assertEqual((out["gait"], out["became_run"], out["note"]), ("walk", False, ""))      # still a walk: it was not turned into a run
        self.assertLess(out["speed"], gait.pace_speed("brisk", pip["body"]))
        again = self.preview("walk", {"start": 0, "to": [4, 1.5], "via": [[1.5, -1]], "pace": "brisk"})
        self.assertFalse(again["capped"])                                                         # Bob's legs can

    # -- the other motions ---------------------------------------------------------------------------------------------------
    def test_turn_preview_says_how_far_and_in_how_many_steps(self):
        out = self.preview("turn", {"start": 0, "end": 24, "toward": [2, 2]})
        self.assertAlmostEqual(out["turned"], 45.0, places=1)
        self.assertAlmostEqual(out["to_yaw"], 45.0, places=1)
        self.assertEqual((out["from_yaw"], out["frames"], out["at"]), (0.0, 24, [0.0, 0.0]))
        self.assertGreaterEqual(out["steps"], 2)
        self.assertEqual(out["steps"], len(out["footsteps"]))             # every foot that comes down, the closing one too
        self.assertLessEqual(max(s["f"] for s in out["footsteps"]), 24)
        right = self.preview("turn", {"start": 0, "end": 36, "yaw": -90})
        self.assertAlmostEqual(right["turned"], -90.0)                    # the turn to the right is negative
        half = self.preview("turn", {"start": 0, "end": 48, "yaw": 180})
        self.assertAlmostEqual(abs(half["turned"]), 180.0)
        self.assertGreater(half["steps"], out["steps"])                   # a step for every 55 degrees or so
        for body, words in (({"start": 0, "end": 24}, "direction to face"), ({"start": 0, "end": 24, "toward": [0, 0]}, "where the character stands"),
                            ({"start": 0, "end": 2, "yaw": 90}, "at least 4 frames")):
            code, err = self.call("POST", f"{self.base}/turn", {**body, "preview": True})
            self.assertEqual(code, 400, body)
            self.assertIn(words, err["error"])

    def test_jump_preview_is_the_arc_the_jump_will_fly(self):
        out = self.preview("jump", {"start": 0, "end": 24, "to": [2, 0], "height": 0.8})
        arc = out["arc"]
        self.assertEqual(arc, rig.jump_arc([0.0, 0.0], [2, 0], 0.8))
        self.assertAlmostEqual(max(p[1] for p in arc), 0.8, places=6)                     # as high as asked
        self.assertEqual((arc[0][1], arc[-1][1]), (0.0, 0.0))                              # from the floor to the floor
        self.assertEqual([round(c, 3) for c in arc[-1]], [2.0, 0.0, 0.0])                  # and it lands where it was told to
        self.assertAlmostEqual(out["natural_hang"], 2 * math.sqrt(2 * 0.8 / 9.81), places=2)
        self.assertGreater(out["hang"], 0)
        self.assertEqual((out["land"], out["height"], out["seated"]), ("superhero_landing", 0.8, False))
        for body, words in (({"start": 0, "end": 4, "to": [2, 0]}, "at least 6 frames"), ({"start": 0, "end": 24, "to": [2, 0], "land": "splat"}, "unknown landing")):
            code, err = self.call("POST", f"{self.base}/jump", {**body, "preview": True})
            self.assertEqual(code, 400, body)
            self.assertIn(words, err["error"])

    def test_sit_and_stand_previews_say_where_the_hips_land_and_what_is_wrong(self):
        near = self.preview("sit", {"start": 0, "f": 30, "object_id": self.stool["id"]})
        self.assertEqual((near["on"], near["over_block"], near["warnings"], near["frames"]), ("Stool", True, [], 30))
        self.assertAlmostEqual(near["hips"][1], 0.45 + 0.1, delta=0.03)                    # the hips rest just above the seat
        self.assertAlmostEqual(near["hips"][2], -0.3, delta=0.05)                          # over the stool, behind where Bob stands
        self.assertGreater(near["back"], 0.2)
        far = self.preview("sit", {"start": 0, "f": 30, "object_id": self.table["id"]})
        self.assertFalse(far["over_block"])
        self.assertGreater(far["gap"], 2)
        self.assertEqual(len(far["warnings"]), 2)
        self.assertIn("Table", far["warnings"][0])
        self.assertIn("right behind Bob", far["warnings"][0])
        self.assertIn("too high", far["warnings"][1])
        self.assertGreater(far["sunk"], 0.03)
        floor = self.preview("sit", {"f": 30, "seat": 0})
        self.assertEqual((floor["on"], floor["over_block"], floor["warnings"]), ("the floor", None, []))
        code, err = self.call("POST", f"{self.base}/sit", {"start": 0, "f": 30, "seat": 0, "preview": True})   # no way to sit on the floor over time
        self.assertEqual(code, 400)
        self.assertIn("something to sit on", err["error"])
        code, err = self.call("POST", f"{self.base}/sit", {"start": 30, "f": 30, "object_id": self.stool["id"], "preview": True})
        self.assertEqual(code, 400)
        self.assertIn("has to start before", err["error"])
        code, err = self.call("POST", f"{self.base}/sit", {"start": 0, "f": 30, "object_id": "obj_none", "preview": True})
        self.assertEqual(code, 404)
        # Standing up asks to be seated first, and knows when Bob is.
        standing = self.preview("stand", {"start": 0, "f": 26})
        self.assertFalse(standing["seated"])
        self.assertIn("is not sitting at frame 0", standing["warnings"][0])
        code, _ = self.call("POST", f"{self.base}/sit", {"start": 0, "f": 30, "object_id": self.stool["id"]}, why="Bob sits on the stool")
        self.assertEqual(code, 200)
        seated = self.preview("stand", {"start": 30, "f": 56})
        self.assertEqual((seated["seated"], seated["warnings"]), (True, []))
        self.assertGreaterEqual(seated["replaces"], 1)

    def test_a_character_who_is_sitting_is_flagged_for_motions_that_start_from_standing(self):
        code, _ = self.call("POST", f"{self.base}/sit", {"start": 0, "f": 30, "object_id": self.stool["id"]}, why="sit")
        self.assertEqual(code, 200)
        for route, make in (("walk", lambda f: {"start": f, "to": [2, 1], "pace": "walk"}),
                            ("turn", lambda f: {"start": f, "end": f + 24, "yaw": 90}),
                            ("jump", lambda f: {"start": f, "end": f + 24, "to": [1, 0]})):
            for start, low in ((30, True), (0, False)):                        # sitting on the stool at frame 30, standing at frame 0
                self.assertEqual(self.preview(route, make(start))["seated"], low, (route, start))

    # -- the flag is strict ----------------------------------------------------------------------------------------------------
    def test_a_preview_flag_that_is_not_understood_applies_nothing(self):
        walk = {"start": 12, "end": 60, "to": [2, 1]}
        for flag in ("true", "false", 1, 0, [True], {"yes": 1}):
            before = self.state()
            for route, body in (("walk", walk), ("turn", {"start": 0, "end": 24, "yaw": 90}), ("jump", {"start": 0, "end": 24, "to": [1, 0]}),
                                ("sit", {"f": 30, "seat": 0}), ("stand", {"start": 0, "f": 24})):
                code, out = self.call("POST", f"{self.base}/{route}", {**body, "preview": flag}, why="with a good reason")
                self.assertEqual(code, 400, (flag, route, out))
                self.assertIn("preview", out["error"])
                code, out = self.call("POST", f"{self.base}/{route}", {**body, "preview": flag})       # and with no reason: not waved through
                self.assertEqual(code, 428, (flag, route))
            self.assertEqual(self.state(), before, flag)
        # null is the same as leaving it out
        code, out = self.call("POST", f"{self.base}/walk", {**walk, "preview": None}, why="a null flag")
        self.assertEqual(code, 200)
        self.assertNotIn("preview", out)

    def test_only_the_motion_routes_are_waved_through_without_a_reason(self):
        for method, path in (("PUT", f"{self.base}/keys"), ("POST", f"{self.base}/preset"), ("POST", f"{self.base}/reach"),
                             ("POST", f"/api/shots/{self.sid}/objects")):
            before = self.state()
            code, out = self.call(method, path, {"f": 3, "preset": "wave_right", "name": "x", "preview": True})
            self.assertEqual(code, 428, path)
            self.assertEqual(self.state(), before)
        self.assertTrue(server.is_preview("POST", f"{self.base}/walk", b'{"preview": true}'))
        self.assertFalse(server.is_preview("POST", f"{self.base}/walk", b'{"preview": "true"}'))
        self.assertFalse(server.is_preview("POST", f"{self.base}/walk", b"{}"))
        self.assertFalse(server.is_preview("POST", f"{self.base}/walk", b"not json"))
        self.assertFalse(server.is_preview("GET", f"{self.base}/walk", b'{"preview": true}'))
        self.assertFalse(server.is_preview("POST", f"{self.base}/keys", b'{"preview": true}'))

    # -- the plan itself ---------------------------------------------------------------------------------------------------------
    def test_describe_is_the_plan_in_milliseconds_and_names_every_step(self):
        import time
        body = self.cast["body"]
        p = gait.plan(0, 120, [0, 0], [3, 1], body, False, None, 24.0, [[1, -1]])
        t = time.time()
        d = gait.describe(p, body)
        self.assertLess(time.time() - t, 1.0)                      # (a walk's keys take seconds to solve; the footsteps do not)
        self.assertEqual(d["steps"], len(d["footsteps"]))
        self.assertEqual(d["path"][0], [0.0, 0.0])
        self.assertEqual(d["path"][-1], [3.0, 1.0])
        self.assertAlmostEqual(d["length"], p["D"], places=2)
        self.assertGreater(d["length"], math.dist([0, 0], [3, 1]))                      # the route bends through its via point
        self.assertTrue({"heel", "tip", "width"} <= set(d["foot"]))
        for st in d["footsteps"]:
            self.assertEqual(set(st), {"side", "f", "x", "z", "yaw"})
        # a turn on the spot has no route, only feet
        t = gait.plan(0, 30, [1, 1], [1, 1], body, False, None, 24.0, (), "normal", turn=130.0, yaw0=20.0)
        d = gait.describe(t, body)
        self.assertEqual((d["length"], d["path"], d["speed"]), (0.0, [[1.0, 1.0]], None))
        self.assertAlmostEqual(d["end_yaw"], 150.0)


if __name__ == "__main__":
    unittest.main()
