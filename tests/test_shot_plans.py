"""Shot plans and acceptance criteria (animator/shotplan.py, studio_plan.py, docs/design.md "Shot plans"): writing a plan (merged by
field, validated in plain words), who may tick what (only the person ticks a judged criterion), the measured checks on synthetic rigs
(a walk that slides fails its contact, a walk left to right passes its screen direction, framing, coverage, duration), the beat in the
frozen drawing prompt, and the routes and tools. No model turn is ever started."""

import json
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_mcp import StudioCase  # noqa: E402

from animator import rig, sees, server, shotplan, titles  # noqa: E402
from animator.errors import Forbidden, StudioError  # noqa: E402


class PlanCase(unittest.TestCase):
    """One studio with a shot of 72 frames (3 s at 24 fps) and one character, Hana, standing at the middle."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.s = s = server.build(self.tmp / "data", start_engine=False)
        s.update_settings({"queue_paused": True, "require_previs": False})
        self.hana = s.create_asset("character", "Hana", "a courier in a green scarf")
        self.project = s.create_project("Pilot")
        self.shot = s.create_shot(self.project["id"], "Letter", "Hana finds a letter", duration=72)
        self.sid = self.shot["id"]
        self.cast = s.add_cast(self.sid, self.hana["id"])
        self.cid = self.cast["id"]

    def tearDown(self):
        self.s.engine.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def plan(self):
        return self.s.shot(self.sid).get("plan")

    def put(self, by="user", **plan):
        return self.s.update_shot(self.sid, {"plan": plan}, by)

    def criteria(self):
        return {c["text"]: c for c in (self.plan() or {}).get("acceptance") or []}

    def result(self, text):
        return next(c for c in self.s.acceptance(self.sid)["criteria"] if c["text"] == text)

    def glide(self, x0=-1.0, x1=1.0, frames=48):
        """Hana in one standing pose gliding along the floor: her legs never move, so her feet slide."""
        s = self.s
        key = s.shot(self.sid)["cast"][0]["keys"][0]
        root = key["root"]
        s.set_pose_key(self.sid, self.cid, 0, root={**root, "pos": [x0, root["pos"][1], 0], "yaw": 90})
        s.set_pose_key(self.sid, self.cid, frames, root={**root, "pos": [x1, root["pos"][1], 0], "yaw": 90})

    def approve_drawing(self, f):
        s = self.s
        shot = s.shot(self.sid)
        layer = s._layer(shot, self.cast["layer_id"])
        d = s._new_drawing(shot, layer, f, "key")
        d.update({"blob": s.store.put_blob_image(Image.new("RGBA", (32, 48), (200, 80, 80, 255))), "status": "approved"})
        s.store.put("drawings", d)


class WritingAPlanTest(PlanCase):
    def test_a_plan_is_merged_by_field(self):
        self.put(purpose="Hana finds the letter and freezes.", beats=[{"start": 24, "end": 48, "text": "She reads it"},
                                                                    {"start": 0, "end": 23, "text": "She walks in, humming"}])
        plan = self.plan()
        self.assertEqual(plan["purpose"], "Hana finds the letter and freezes.")
        self.assertEqual([b["start"] for b in plan["beats"]], [0, 24])   # kept in the order of time
        self.put(contacts=[{"who": "Hana", "part": "left foot", "start": 0, "end": 23}])
        plan = self.plan()
        self.assertEqual((plan["purpose"], len(plan["beats"]), len(plan["contacts"])), ("Hana finds the letter and freezes.", 2, 1))
        self.put(beats=[{"start": 5, "text": "A single frame"}], timing="Slow, then a snap", key_poses=[{"frame": 30, "text": "Freezes"}])
        plan = self.plan()
        self.assertEqual(plan["beats"], [{"start": 5, "end": 5, "text": "A single frame"}])   # a list given replaces the list
        self.assertEqual((plan["timing"], plan["key_poses"], plan["purpose"]), ("Slow, then a snap", [{"frame": 30, "text": "Freezes"}],
                                                                              "Hana finds the letter and freezes."))
        self.put(purpose="", beats=[])
        self.assertNotIn("purpose", self.plan())
        self.assertNotIn("beats", self.plan())
        self.assertIn("timing", self.plan())
        self.s.update_shot(self.sid, {"plan": None})
        self.assertIsNone(self.plan())
        self.assertNotIn("plan", self.s._get("shots", self.sid))

    def test_mistakes_are_told_in_plain_words(self):
        bad = [({"colour": "red"}, "no 'colour'"),
               ({"beats": "the whole shot"}, "beats is a list like"),
               ({"beats": [{"start": 30, "end": 10, "text": "x"}]}, "ends (frame 10) before it starts (frame 30)"),
               ({"beats": [{"start": 3}]}, "beats[0].text needs words"),
               ({"beats": [{"start": -2, "text": "x"}]}, "beats[0].start must be a frame number"),
               ({"contacts": [{"who": "Hana", "part": "knee"}]}, "part is one of left foot"),
               ({"contacts": [{"part": "left foot"}]}, "contacts[0].who needs words"),
               ({"key_poses": [{"text": "x"}]}, "key_poses[0].frame needs a frame number"),
               ({"purpose": "x" * 700}, "purpose is too long"),
               ({"acceptance": [{"text": "Every frame is drawn", "kind": "measured"}]}, "needs a check"),
               ({"acceptance": [{"text": "x", "check": {"type": "vibes"}}]}, "which the studio cannot measure. coverage:"),
               ({"acceptance": [{"text": "x", "check": {"type": "direction"}}]}, "dir is left, right, toward or away"),
               ({"acceptance": [{"text": "x", "check": {"type": "duration"}}]}, "needs min or max"),
               ({"acceptance": [{"text": "x", "check": {"type": "framing", "area": "wall"}}]}, "area is one of frame, action_safe, title_safe"),
               ({"acceptance": [{"text": "She smiles", "kind": "judged", "check": {"type": "coverage"}}]}, "judged: the person ticks it"),
               ({"acceptance": [{"id": "acc_nope", "note": "hi"}]}, "no criterion with"),
               ({"acceptance": [{"kind": "judged"}]}, "needs text")]
        for plan, words in bad:
            with self.assertRaises(StudioError, msg=str(plan)) as caught:
                self.put(**plan)
            self.assertIn(words, str(caught.exception), plan)
        self.assertIsNone(self.plan())   # nothing half-written

    def test_parts_and_directions_are_understood_in_the_words_people_use(self):
        for said, part in (("left foot", "left foot"), ("l_foot", "left foot"), ("Right Hand", "right hand"), ("both feet", "both feet"),
                           ("feet", "both feet"), ("r wrist", "right hand"), ("hands", "both hands")):
            self.assertEqual(shotplan.part_name(said), part, said)
        for said, way in (("left to right", "right"), ("right", "right"), ("L2R", "right"), ("right-to-left", "left"), ("to the left", "left"),
                          ("toward the camera", "toward"), ("approaching", "toward"), ("away from camera", "away")):
            self.assertEqual(shotplan.direction_word(said), way, said)
        self.assertEqual(shotplan.normalize_check("coverage"), {"type": "coverage"})
        self.assertEqual(shotplan.normalize_check({"type": "screen direction", "who": "Hana", "direction": "left to right"}),
                         {"type": "direction", "who": "Hana", "dir": "right"})
        self.assertEqual(shotplan.normalize_check({"type": "length", "max": 4})["type"], "duration")

    def test_the_person_edits_without_a_reason_and_the_director_reads_what_changed(self):
        self.put(purpose="Hana finds the letter.")
        def plan_actions():
            return [a for a in self.s.recent_actions(0) if a["message"].startswith("Updated the plan")]
        self.assertEqual([a["message"] for a in plan_actions()], ["Updated the plan of “Letter”: purpose"])
        self.s.set_why("an old reason from some other edit")
        self.put(beats=[{"start": 0, "end": 10, "text": "She enters"}])
        self.assertEqual(plan_actions()[-1]["why"], "")   # the stale reason is not attached to the plan
        self.assertEqual(len(plan_actions()), 2)
        self.put(beats=[{"start": 0, "end": 10, "text": "She enters"}])   # the same again: nothing new, nothing recorded
        self.assertEqual(len(plan_actions()), 2)


class CollectionRevisionTest(PlanCase):
    def test_a_collection_counts_every_write_and_delete_of_its_documents(self):
        store = self.s.store
        n = store.coll_rev("things")
        self.assertEqual(n, 0)
        store.put("things", {"id": "a"})
        store.put("things", {"id": "b"})
        store.put("others", {"id": "a"})
        self.assertEqual((store.coll_rev("things"), store.coll_rev("others")), (2, 1))
        store.put("things", {"id": "a", "again": True})
        store.delete("things", "b")
        self.assertEqual(store.coll_rev("things"), 4)
        self.assertEqual(store.rev("things", "a"), 2)   # (the document's own count is unchanged in meaning)


class WhoTicksTest(PlanCase):
    def setUp(self):
        super().setUp()
        self.put(acceptance=[{"text": "Hana reads as surprised", "kind": "judged"},
                             {"text": "Every frame is drawn", "check": {"type": "coverage"}}], by="claude")
        self.surprised = self.criteria()["Hana reads as surprised"]

    def test_a_criterion_gets_an_id_and_a_kind(self):
        c = self.criteria()
        self.assertEqual((c["Hana reads as surprised"]["kind"], c["Every frame is drawn"]["kind"]), ("judged", "measured"))
        self.assertTrue(c["Hana reads as surprised"]["id"].startswith("acc_"))
        self.assertEqual(c["Hana reads as surprised"]["status"], "open")
        self.assertEqual(c["Every frame is drawn"]["check"], {"type": "coverage"})

    def test_an_agent_cannot_tick_a_judged_criterion_but_can_add_a_note(self):
        for status in ("pass", "fail"):
            with self.assertRaises(Forbidden) as caught:
                self.put(by="claude", acceptance=[{"id": self.surprised["id"], "status": status}])
            self.assertEqual(Forbidden.status, 403)
            self.assertIn("Only the person can tick", str(caught.exception))
        with self.assertRaises(Forbidden):   # not by adding one that is already ticked either
            self.put(by="claude", acceptance=[{"text": "She smiles", "kind": "judged", "status": "pass"}])
        self.assertNotIn("She smiles", self.criteria())
        self.put(by="claude", acceptance=[{"id": self.surprised["id"], "note": "Frame 14 has the wide eyes; frame 20 reads calm again."}])
        c = self.criteria()["Hana reads as surprised"]
        self.assertEqual((c["status"], c["note"], c["note_by"]), ("open", "Frame 14 has the wide eyes; frame 20 reads calm again.", "claude"))
        r = self.result("Hana reads as surprised")
        self.assertEqual(r["status"], "open")
        self.assertIn("Waiting for the person to judge it. The note so far: Frame 14 has the wide eyes", r["why"])

    def test_the_person_ticks_and_the_tick_is_theirs(self):
        self.put(acceptance=[{"id": self.surprised["id"], "status": "pass", "note": "Yes, at frame 14"}])
        c = self.criteria()["Hana reads as surprised"]
        self.assertEqual((c["status"], c["by"], c["note"]), ("pass", "user", "Yes, at frame 14"))
        self.assertIsInstance(c["ts"], float)
        self.assertIn("Updated the plan of “Letter”: noted “Hana reads as surprised”; ticked “Hana reads as surprised” as passing",
                      [a["message"] for a in self.s.recent_actions(0)])
        # an agent that sends the list back as it read it changes nothing, and so is not refused
        self.put(by="claude", acceptance=[dict(c)])
        self.assertEqual(self.criteria()["Hana reads as surprised"]["status"], "pass")
        # it cannot take the tick back, remove the criterion, clear the list or the plan
        with self.assertRaises(Forbidden):
            self.put(by="claude", acceptance=[{"id": c["id"], "status": "open"}])
        with self.assertRaises(Forbidden):
            self.put(by="claude", acceptance=[{"id": c["id"], "remove": True}])
        with self.assertRaises(Forbidden):
            self.put(by="claude", acceptance=None)
        with self.assertRaises(Forbidden):
            self.s.update_shot(self.sid, {"plan": None}, "claude")
        self.assertEqual(self.criteria()["Hana reads as surprised"]["status"], "pass")
        # rewording it asks the person again: the tick was for the old words
        self.put(by="claude", acceptance=[{"id": c["id"], "text": "Hana reads as shocked"}])
        c2 = self.criteria()["Hana reads as shocked"]
        self.assertEqual((c2["status"], c2["id"]), ("open", c["id"]))
        self.assertNotIn("by", c2)
        # the person alone unticks and removes
        self.put(acceptance=[{"id": c["id"], "status": "fail"}])
        self.assertEqual(self.criteria()["Hana reads as shocked"]["status"], "fail")
        self.put(acceptance=[{"id": c["id"], "remove": True}])
        self.assertNotIn("Hana reads as shocked", self.criteria())

    def test_a_measured_criterion_has_nothing_to_tick(self):
        measured = self.criteria()["Every frame is drawn"]
        with self.assertRaises(StudioError) as caught:
            self.put(acceptance=[{"id": measured["id"], "status": "pass"}])
        self.assertIn("is measured", str(caught.exception))
        self.put(acceptance=[{"id": measured["id"], "status": "open"}])   # (echoing what it read is fine)

    def test_the_same_words_are_the_same_criterion_and_acceptance_merges_by_id(self):
        self.put(by="claude", acceptance=[{"text": "hana reads as surprised.", "kind": "judged"}])
        self.assertEqual(len(self.plan()["acceptance"]), 2)   # not a third
        self.put(acceptance=[{"text": "She keeps her eyes on the letter", "kind": "judged"}])
        self.assertEqual(len(self.plan()["acceptance"]), 3)
        self.put(by="claude", acceptance=[{"id": self.criteria()["Every frame is drawn"]["id"], "check": {"type": "duration", "min": 2}}])
        self.assertEqual(len(self.plan()["acceptance"]), 3)   # criteria it did not mention stay
        self.assertEqual(self.criteria()["Every frame is drawn"]["check"], {"type": "duration", "min": 2.0})
        self.put(by="claude", acceptance=[{"id": self.criteria()["She keeps her eyes on the letter"]["id"], "remove": True}])
        self.assertEqual(len(self.plan()["acceptance"]), 2)


class MeasuredChecksTest(PlanCase):
    def acceptance(self, *items, by="claude"):
        self.put(by=by, acceptance=list(items))
        return {r["text"]: r for r in self.s.acceptance(self.sid)["criteria"]}

    def walk(self, a=(-2, 0), b=(2, 0)):
        self.s.walk(self.sid, self.cid, 0, 72, list(b), frm=list(a))

    # screen direction -------------------------------------------------------------------------------------------------
    def test_a_walk_left_to_right_passes_its_screen_direction(self):
        self.walk()
        got = self.acceptance({"text": "Hana walks left to right", "check": {"type": "direction", "who": "Hana", "dir": "left to right"}},
                              {"text": "Hana walks right to left", "check": {"type": "direction", "who": "Hana", "dir": "left"}},
                              {"text": "Hana walks at the camera", "check": {"type": "direction", "dir": "toward"}})
        r = got["Hana walks left to right"]
        self.assertEqual(r["status"], "pass", r)
        self.assertRegex(r["why"], r"Hana travels 4\.\d m left to right between frames 0 and 71")
        r = got["Hana walks right to left"]
        self.assertEqual(r["status"], "fail")
        self.assertRegex(r["why"], r"travels 4\.\d m left to right, the other way from right to left")
        self.assertEqual(got["Hana walks at the camera"]["status"], "fail")
        self.assertIn("moves mostly left to right", got["Hana walks at the camera"]["why"])

    def test_toward_and_away_follow_the_camera_and_a_following_camera_changes_nothing(self):
        self.walk((0, -3), (0, 2))   # the camera is at +z looking toward -z: z grows toward it
        got = self.acceptance({"text": "Toward", "check": {"type": "direction", "dir": "toward"}},
                              {"text": "Away", "check": {"type": "direction", "dir": "away"}})
        self.assertEqual((got["Toward"]["status"], got["Away"]["status"]), ("pass", "fail"))
        self.walk()
        # a camera that follows her along the floor keeps her still on screen, but she still travels left to right
        view = self.s.shot(self.sid)
        for f in range(0, 72, 12):
            x = rig.evaluate(view["cast"][0]["keys"], f)["root"]["pos"][0]
            self.s.set_camera3d_key(self.sid, f, pos=[x, 1.4, 6.0], target=[x, 1.0, 0])
        got = self.acceptance({"text": "Right", "check": {"type": "direction", "who": "Hana", "dir": "right"}})
        self.assertEqual(got["Right"]["status"], "pass", got["Right"])

    def test_standing_still_has_no_direction_and_a_stranger_is_unknown(self):
        got = self.acceptance({"text": "Right", "check": {"type": "direction", "who": "Hana", "dir": "right"}},
                              {"text": "Bob", "check": {"type": "direction", "who": "Bob", "dir": "right"}})
        self.assertEqual(got["Right"]["status"], "fail")
        self.assertIn("hardly travels", got["Right"]["why"])
        self.assertEqual(got["Bob"]["status"], "unknown")
        self.assertIn("Nobody called “Bob” is cast in this shot yet (cast: Hana)", got["Bob"]["why"])

    # contacts ---------------------------------------------------------------------------------------------------------
    def test_a_walk_that_slides_fails_its_contact_and_a_planted_foot_passes(self):
        self.glide()
        self.put(by="claude", contacts=[{"who": "Hana", "part": "left foot", "start": 0, "end": 48, "note": "she is meant to stand here"}])
        got = self.acceptance({"text": "Her feet stay put", "check": "contacts"})
        r = got["Her feet stay put"]
        self.assertEqual(r["status"], "fail", r)
        self.assertRegex(r["why"], r"Hana's left foot slides [\d.]+ m by frame \d+, though it should stay put from 0 to 48 \(allowed 3\.0 cm\)")
        self.assertGreater(r["at"], 0)
        # the same pose standing still holds
        self.s.update_shot(self.sid, {"plan": None})
        view = self.s.shot(self.sid)
        for k in list(view["cast"][0]["keys"]):
            if k["f"] > 0:
                self.s.delete_pose_key(self.sid, self.cid, k["f"])
        self.put(by="claude", contacts=[{"who": "Hana", "part": "both feet", "start": 0, "end": 60}])
        got = self.acceptance({"text": "Her feet stay put", "check": "contacts"})
        self.assertEqual(got["Her feet stay put"]["status"], "pass", got)
        self.assertIn("Hana's feet stay put from frame 0 to 60 (moved less than 1 mm)", got["Her feet stay put"]["why"])

    def test_a_real_walk_plants_each_foot_through_its_step_and_lifts_it_between(self):
        self.walk()
        view = self.s.shot(self.sid)
        member = view["cast"][0]
        ctx = shotplan.Ctx(view, self.s.store, self.s)
        sole = rig.foot_sole(member["body"])

        def stance(side):
            run = []
            for f in range(72):
                cs = rig.sole_corners(ctx.world(member, f), side, sole)
                if min(c[1] for c in cs) < 0.004:
                    run.append(f)
                elif len(run) > 7:
                    break
                else:
                    run = []
            return run[0], run[-1]
        a, b = stance("l")
        self.assertGreater(b - a, 6)
        ok = shotplan.measure_contact(ctx, {"who": "Hana", "part": "left foot", "start": a, "end": b})
        self.assertEqual(ok["status"], "pass", ok)
        # from the first step to the end the foot leaves the floor and lands somewhere else
        broke = shotplan.measure_contact(ctx, {"who": "Hana", "part": "left foot", "start": 0, "end": 71})
        self.assertEqual(broke["status"], "fail", broke)
        self.assertRegex(broke["why"], r"leaves the floor by [\d.]+ cm at frame \d+|slides")
        both = shotplan.measure_contact(ctx, {"who": "Hana", "part": "both feet", "start": 0, "end": 71})
        self.assertEqual(both["status"], "fail")

    def test_a_hand_that_stays_on_something_holds_and_one_that_waves_does_not(self):
        s = self.s
        s.apply_preset(self.sid, self.cid, 24, "wave_right")
        got = self.acceptance({"text": "Left hand rests", "check": {"type": "contacts", "who": "Hana", "part": "left hand", "start": 0, "end": 24}},
                              {"text": "Right hand rests", "check": {"type": "contacts", "who": "Hana", "part": "right hand", "start": 0, "end": 24}})
        self.assertEqual(got["Left hand rests"]["status"], "pass", got["Left hand rests"])
        r = got["Right hand rests"]
        self.assertEqual(r["status"], "fail")
        self.assertRegex(r["why"], r"Hana's right hand moves \d+ cm by frame \d+, though it should stay put from 0 to 24 \(allowed 4\.0 cm\)")

    def test_contacts_with_nothing_to_measure_are_unknown(self):
        got = self.acceptance({"text": "Planted", "check": "contacts"})
        self.assertEqual(got["Planted"]["status"], "unknown")
        self.assertIn("The plan lists no contact to measure", got["Planted"]["why"])
        self.put(by="claude", contacts=[{"who": "Bob", "part": "left foot"}])
        self.assertEqual(self.result("Planted")["status"], "unknown")
        self.assertIn("Nobody called “Bob”", self.result("Planted")["why"])

    # framing, length, drawings ------------------------------------------------------------------------------------------
    def test_framing_keeps_a_character_inside_the_frame_or_the_title_safe_area(self):
        s = self.s
        got = self.acceptance({"text": "In frame", "check": {"type": "framing", "who": "Hana"}},
                              {"text": "In title safe", "check": {"type": "framing", "area": "title-safe"}})
        self.assertEqual((got["In frame"]["status"], got["In title safe"]["status"]), ("pass", "pass"))
        self.assertIn("Hana stays inside the frame from frame 0 to 71", got["In frame"]["why"])
        # near the right edge: inside the frame, outside the title-safe area (the default camera sees about 3.4 m either side at 6 m)
        key = s.shot(self.sid)["cast"][0]["keys"][0]
        s.set_pose_key(self.sid, self.cid, 0, root={**key["root"], "pos": [2.9, key["root"]["pos"][1], 0]})
        got = {r["text"]: r for r in s.acceptance(self.sid)["criteria"]}
        self.assertEqual(got["In frame"]["status"], "pass")
        self.assertEqual(got["In title safe"]["status"], "fail", got["In title safe"])
        self.assertRegex(got["In title safe"]["why"], r"Hana leaves the title-safe area on the right \(by \d+% of the frame width\) at frames 0–71")
        s.set_pose_key(self.sid, self.cid, 0, root={**key["root"], "pos": [-5.0, key["root"]["pos"][1], 0]})
        got = {r["text"]: r for r in s.acceptance(self.sid)["criteria"]}
        self.assertEqual(got["In frame"]["status"], "fail")
        self.assertIn("leaves the frame on the left", got["In frame"]["why"])

    def test_the_length_of_the_shot(self):
        got = self.acceptance({"text": "Three seconds, give or take", "check": {"type": "duration", "min": 2.5, "max": 3.5}},
                              {"text": "Under two", "check": {"type": "duration", "max": 2}},
                              {"text": "At least four", "check": {"type": "duration", "min": 4}})
        self.assertEqual(got["Three seconds, give or take"]["status"], "pass")
        self.assertIn("The shot runs 3.00 s (72 frames), between 2.5 and 3.5 s", got["Three seconds, give or take"]["why"])
        self.assertEqual((got["Under two"]["status"], got["At least four"]["status"]), ("fail", "fail"))
        self.assertIn("but the criterion asks for at most 2 s", got["Under two"]["why"])
        self.s.update_shot(self.sid, {"duration": 120})   # the answer follows the shot (it is not kept past a change)
        self.assertEqual(self.result("At least four")["status"], "pass")

    def test_the_checklist_reuses_the_frame_states_the_strip_just_worked_out_until_something_changes(self):
        s, calls = self.s, []
        real = s.frame_states
        s.frame_states = lambda shot_id: (calls.append(shot_id), real(shot_id))[1]
        self.acceptance({"text": "Drawn", "check": "coverage"}, {"text": "Short", "check": {"type": "duration", "max": 10}})
        self.assertEqual(len(calls), 1)                       # (it had nothing to reuse)
        s.frame_states(self.sid)                              # what the timeline's strip asks for
        self.assertEqual(len(calls), 2)
        s.acceptance(self.sid)
        s.acceptance(self.sid)
        self.assertEqual(len(calls), 2)                       # the checklist used that answer, twice
        self.approve_drawing(0)                               # a drawing was approved: what the frames show may have changed
        self.assertEqual(self.result("Drawn")["status"], "pass")
        self.assertEqual(len(calls), 3)
        self.put(timing="slow")                               # the shot changed (the plan is on it)
        s.acceptance(self.sid)
        self.assertEqual(len(calls), 4)
        s.frame_states = real

    def test_coverage_counts_frames_that_show_an_approved_drawing(self):
        got = self.acceptance({"text": "Every frame is drawn", "check": "coverage"})
        r = got["Every frame is drawn"]
        self.assertEqual(r["status"], "fail")
        self.assertIn("Hana: 72 frames with no drawing (frames 0–71)", r["why"])
        self.approve_drawing(0)   # she stands still: one drawing held for the whole shot covers it
        r = self.result("Every frame is drawn")
        self.assertEqual((r["status"], r["why"]), ("pass", "Every frame from 0 to 71 of Hana shows an approved drawing."))
        self.walk()   # now she moves and the drawing of frame 0 is left behind
        r = self.result("Every frame is drawn")
        self.assertEqual(r["status"], "fail")
        self.assertRegex(r["why"], r"Hana: \d+ frames showing a drawing the pose has left behind")
        # a drawing waiting for its approval does not count
        for f in range(1, 72):
            self.approve_drawing(f)
        self.assertEqual(self.result("Every frame is drawn")["status"], "pass")
        job = self.s.request_key(self.sid, self.cast["layer_id"], 10)
        job = self.s._get("jobs", job["id"])
        self.assertEqual(job["status"], "waiting")
        r = self.result("Every frame is drawn")
        self.assertEqual(r["status"], "fail")
        self.assertIn("1 frame waiting for a drawing or its approval (frame 10)", r["why"])

    def test_the_pixel_review_of_a_sequence_is_a_hook_that_reads_unknown_until_something_registers_it(self):
        got = self.acceptance({"text": "It reads well in a row", "check": {"type": "sequence", "question": "does the walk read?"}})
        self.assertEqual(got["It reads well in a row"]["status"], "unknown")
        self.assertIn("not available in this studio yet", got["It reads well in a row"]["why"])
        self.assertEqual(self.criteria()["It reads well in a row"]["check"], {"type": "sequence", "question": "does the walk read?"})
        saved = shotplan.CHECKS["sequence"]
        try:
            shotplan.register_check("sequence", lambda ctx, check: {"status": "pass", "why": f"reviewed {ctx.duration} frames: {check['question']}"})
            self.assertEqual(self.result("It reads well in a row"), {
                "id": self.criteria()["It reads well in a row"]["id"], "text": "It reads well in a row", "kind": "measured",
                "status": "pass", "why": "reviewed 72 frames: does the walk read?"})
        finally:
            shotplan.CHECKS["sequence"] = saved

    def test_one_broken_check_does_not_take_the_others_down(self):
        saved = shotplan.CHECKS["duration"]
        try:
            shotplan.CHECKS["duration"] = lambda ctx, check: 1 / 0
            got = self.acceptance({"text": "Length", "check": {"type": "duration", "max": 5}}, {"text": "Drawn", "check": "coverage"})
        finally:
            shotplan.CHECKS["duration"] = saved
        self.assertEqual(got["Length"]["status"], "unknown")
        self.assertIn("could not measure this (ZeroDivisionError", got["Length"]["why"])
        self.assertEqual(got["Drawn"]["status"], "fail")

    def test_done_means_every_criterion_passes(self):
        self.assertFalse(self.s.acceptance(self.sid)["done"])
        self.assertIn("This shot has no plan yet", self.s.acceptance(self.sid)["summary"])
        self.put(purpose="x")
        self.assertIn("The plan has no acceptance criteria yet", self.s.acceptance(self.sid)["summary"])
        self.acceptance({"text": "Short", "check": {"type": "duration", "max": 10}}, {"text": "She looks surprised", "kind": "judged"})
        a = self.s.acceptance(self.sid)
        self.assertEqual((a["done"], a["counts"]), (False, {"pass": 1, "fail": 0, "unknown": 0, "open": 1}))
        self.assertEqual(a["summary"], "1 of 2 pass, 1 waits for the person to judge.")
        self.put(acceptance=[{"id": self.criteria()["She looks surprised"]["id"], "status": "pass"}])
        a = self.s.acceptance(self.sid)
        self.assertTrue(a["done"])
        self.assertEqual(a["summary"], "Done: 2 of 2 pass.")
        self.put(acceptance=[{"id": self.criteria()["She looks surprised"]["id"], "status": "fail", "note": "She looks bored"}])
        a = self.s.acceptance(self.sid)
        self.assertEqual((a["done"], a["summary"]), (False, "1 of 2 pass, 1 fails."))
        self.assertIn("The person judged this not there yet: She looks bored", [c for c in a["criteria"] if c["kind"] == "judged"][0]["why"])

    def test_the_safe_areas_are_the_ones_the_titles_use(self):
        self.assertEqual(shotplan.AREAS["title_safe"], titles.TITLE_SAFE)

    def test_a_contact_can_have_a_tolerance_of_its_own(self):
        self.glide(-0.1, 0.1, 24)    # 20 cm of glide
        self.put(by="claude", contacts=[{"who": "Hana", "part": "left foot", "start": 0, "end": 24}])
        got = self.acceptance({"text": "Planted", "check": "contacts"})
        self.assertEqual(got["Planted"]["status"], "fail")
        self.put(by="claude", contacts=[{"who": "Hana", "part": "left foot", "start": 0, "end": 24, "tolerance": 0.5}])
        self.assertEqual(self.result("Planted")["status"], "pass")
        self.assertEqual(self.plan()["contacts"][0]["tolerance"], 0.5)

    def test_behind_the_camera_is_out_of_sight(self):
        self.s.set_camera3d_key(self.sid, 0, pos=[0, 1.4, -6.0], target=[0, 1.0, -12])   # looking away from her
        got = self.acceptance({"text": "In frame", "check": {"type": "framing"}})
        self.assertEqual(got["In frame"]["status"], "fail")
        self.assertIn("Hana is out of sight (behind the camera) at frames 0–71", got["In frame"]["why"])

    def test_a_cut_of_a_scene_is_measured_in_its_own_frames(self):
        self.walk()
        scene = self.s.scene_from_shot(self.sid)
        cam = scene["cameras"][0]["id"]
        out = self.s.set_cuts(scene["id"], [{"camera_id": cam, "start": 0, "end": 36}, {"camera_id": cam, "start": 36, "end": 72}])
        second = out["shots"][1]
        self.s.update_shot(second, {"plan": {"acceptance": [{"text": "She keeps going right", "check": {"type": "direction", "who": "Hana", "dir": "right"}},
                                                           {"text": "Half as long", "check": {"type": "duration", "max": 1.6}}]}}, "claude")
        got = {c["text"]: c for c in self.s.acceptance(second)["criteria"]}
        self.assertEqual(got["She keeps going right"]["status"], "pass", got)
        self.assertIn("between frames 0 and 35", got["She keeps going right"]["why"])     # the cut's own frames
        self.assertEqual(got["Half as long"]["status"], "pass")
        self.assertIsNone(self.s.shot(self.sid).get("plan"))                               # the other cut has its own plan (none)

    def test_a_plan_has_limits_and_says_so(self):
        with self.assertRaises(StudioError) as caught:
            self.put(beats=[{"start": i, "text": f"b{i}"} for i in range(61)])
        self.assertIn("beats can hold 60 entries at most", str(caught.exception))
        with self.assertRaises(StudioError) as caught:
            self.put(acceptance=[{"text": "x" * 301, "kind": "judged"}])
        self.assertIn("acceptance[0].text is too long (301 characters; at most 300)", str(caught.exception))


class TheDrawingKnowsItsMomentTest(PlanCase):
    def test_the_beat_that_covers_the_frame_is_in_the_frozen_prompt(self):
        self.put(beats=[{"start": 0, "end": 71, "text": "Hana crosses the room"},
                        {"start": 20, "end": 40, "text": "Hana notices the letter and freezes"}])
        s = self.s
        inside = s.freeze(s.request_key(self.sid, self.cast["layer_id"], 30))["prompt"]
        self.assertIn("This moment: Hana notices the letter and freezes", inside)    # the narrowest beat wins
        self.assertEqual(inside.count("This moment:"), 1)
        outer = s.freeze(s.request_key(self.sid, self.cast["layer_id"], 60))["prompt"]
        self.assertIn("This moment: Hana crosses the room", outer)
        self.assertNotIn("notices the letter", outer)
        self.assertLess(inside.index("What happens in this shot"), inside.index("This moment:"))   # a line of its own, after the action
        self.put(beats=[{"start": 0, "end": 10, "text": "Hana walks in"}])
        late = s.freeze(s.request_key(self.sid, self.cast["layer_id"], 30))["prompt"]
        self.assertNotIn("This moment", late)    # no beat covers it: nothing is said
        self.assertEqual(shotplan.moment_at(s.shot(self.sid), 5), "Hana walks in")
        self.assertEqual(shotplan.moment_at({"name": "no plan"}, 5), "")

    def test_what_the_model_sees_names_the_paragraph(self):
        self.put(beats=[{"start": 0, "end": 71, "text": "Hana crosses the room"}])
        prompt = self.s.freeze(self.s.request_key(self.sid, self.cast["layer_id"], 3))["prompt"]
        parts = [p["title"] for p in sees.prompt_parts(prompt)]
        self.assertIn("The moment of the story", parts)
        self.assertEqual([p["text"][:40] for p in sees.prompt_parts(prompt) if not p["title"]], [])


class RoutesAndToolsTest(PlanCase):
    def setUp(self):
        super().setUp()
        server.Handler.studio = self.s
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def call(self, method, path, body=None, agent=None, why=None):
        headers = {"Content-Type": "application/json", **({"X-Animator-Agent": agent} if agent else {}),
                   **({"X-Animator-Why": why} if why else {})}
        req = urllib.request.Request(self.base + path, json.dumps(body).encode() if body is not None else None, headers, method=method)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_the_person_may_edit_the_plan_without_a_reason_but_not_the_rest_of_the_shot(self):
        code, shot = self.call("PATCH", f"/api/shots/{self.sid}", {"plan": {"purpose": "Hana finds the letter."}})
        self.assertEqual((code, shot["plan"]["purpose"]), (200, "Hana finds the letter."))
        code, body = self.call("PATCH", f"/api/shots/{self.sid}", {"name": "Letter, take 2"})
        self.assertEqual(code, 428)                                        # a change to the shot itself still asks why
        code, body = self.call("PATCH", f"/api/shots/{self.sid}", {"name": "Letter, take 2", "plan": {"timing": "slow"}})
        self.assertEqual(code, 428)                                        # (a plan beside other changes is not exempt)
        code, shot = self.call("PATCH", f"/api/shots/{self.sid}", {"name": "Letter, take 2"}, why="a better name")
        self.assertEqual(code, 200)

    def test_an_agent_is_refused_the_tick_with_a_403(self):
        self.call("PATCH", f"/api/shots/{self.sid}", {"plan": {"acceptance": [{"text": "She reads as surprised"}]}}, agent="claude")
        cid = self.plan()["acceptance"][0]["id"]
        code, body = self.call("PATCH", f"/api/shots/{self.sid}", {"plan": {"acceptance": [{"id": cid, "status": "pass"}]}}, agent="claude")
        self.assertEqual(code, 403)
        self.assertIn("Only the person can tick", body["error"])
        code, body = self.call("PATCH", f"/api/shots/{self.sid}", {"plan": {"acceptance": [{"id": cid, "status": "pass", "note": "yes"}]}})
        self.assertEqual(code, 200)
        self.assertEqual(self.plan()["acceptance"][0]["by"], "user")

    def test_the_acceptance_route_and_the_qa_route_answer_with_the_results(self):
        self.put(by="claude", acceptance=[{"text": "Three seconds", "check": {"type": "duration", "min": 2, "max": 4}},
                                          {"text": "She looks surprised", "kind": "judged"}])
        code, got = self.call("GET", f"/api/shots/{self.sid}/acceptance")
        self.assertEqual(code, 200)
        self.assertEqual([(c["text"], c["status"]) for c in got["criteria"]], [("Three seconds", "pass"), ("She looks surprised", "open")])
        self.assertFalse(got["done"])
        code, qa = self.call("GET", f"/api/shots/{self.sid}/qa")
        self.assertEqual(code, 200)
        self.assertEqual(qa["acceptance"]["counts"], got["counts"])
        self.assertIn("Hana", qa)    # the per-layer numbers are still there
        code, doc = self.call("GET", f"/api/shots/{self.sid}")
        self.assertEqual(len(doc["plan"]["acceptance"]), 2)
        code, summary = self.call("GET", f"/api/shots/{self.sid}/summary")
        self.assertEqual(summary["plan"], doc["plan"])

    def test_a_shot_of_a_scene_keeps_its_own_plan(self):
        self.put(purpose="Hana finds the letter.", beats=[{"start": 0, "end": 10, "text": "She enters"}])
        scene = self.s.scene_from_shot(self.sid)
        self.assertEqual(self.plan()["purpose"], "Hana finds the letter.")
        self.put(timing="slow")
        self.assertEqual(self.s.shot(self.sid)["plan"]["timing"], "slow")
        self.assertNotIn("plan", self.s.scene(scene["id"]))      # the plan belongs to the shot, not the scene


class ThroughTheToolsTest(StudioCase):
    """What the director gets: shot_update writes the plan and answers with it (ids included), shot_get shows it, shot_qa measures it."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.hana = cls.studio.create_asset("character", "Hana", "a courier")
        cls.project = cls.studio.create_project("Pilot")
        cls.sid = cls.studio.create_shot(cls.project["id"], "Letter", duration=48)["id"]
        cls.studio.add_cast(cls.sid, cls.hana["id"])

    def test_the_director_writes_reads_and_measures_a_plan(self):
        c = self.mcp
        out = c.data("shot_update", shot_id=self.sid, plan={
            "purpose": "Hana finds the letter.", "beats": [{"start": 0, "end": 20, "text": "She enters"}],
            "acceptance": [{"text": "Short", "check": {"type": "duration", "max": 4}}, {"text": "She looks surprised", "kind": "judged"}]})
        self.assertEqual(out["plan"]["purpose"], "Hana finds the letter.")
        ids = {a["text"]: a["id"] for a in out["plan"]["acceptance"]}
        self.assertEqual(len(ids), 2)
        self.assertEqual(c.data("shot_get", shot_id=self.sid)["plan"]["beats"][0]["text"], "She enters")
        qa = c.data("shot_qa", shot_id=self.sid)
        self.assertEqual(qa["acceptance"]["counts"], {"pass": 1, "fail": 0, "unknown": 0, "open": 1})
        refused = c.call("shot_update", shot_id=self.sid, plan={"acceptance": [{"id": ids["She looks surprised"], "status": "pass"}]})
        self.assertTrue(refused["isError"])
        self.assertIn("Only the person can tick", refused["content"][0]["text"])
        wrong = c.call("shot_update", shot_id=self.sid, plan={"acceptance": [{"text": "x", "check": {"type": "vibes"}}]})
        self.assertTrue(wrong["isError"])
        self.assertIn("coverage: every frame shows an approved drawing", wrong["content"][0]["text"])   # the error teaches the checks
        noted = c.data("shot_update", shot_id=self.sid, plan={"acceptance": [{"id": ids["She looks surprised"], "note": "Frame 12 has it"}]})
        self.assertEqual([a["note"] for a in noted["plan"]["acceptance"] if a["text"] == "She looks surprised"], ["Frame 12 has it"])


if __name__ == "__main__":
    unittest.main()
