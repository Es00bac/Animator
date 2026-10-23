"""Outdated drawings: a drawing made from something that has since changed is flagged (never redrawn on its own), with the reason, and
the flag clears when the cause is undone. Offline: no model turn; the "image worker" is a stand-in that returns a picture for a frozen job.
One studio is built once (three approved drawings: two keys and the in-between between them) and every test starts from a copy of it."""

import copy
import io
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from animator import outdated as od
from animator import compose, rig, server

VIEWS = (("front", "red"), ("side", "green"), ("back", "blue"), ("three_quarter_bust", "gray"))


def png(color, size=(64, 64)):
    buf = io.BytesIO()
    Image.new("RGBA", size, color).save(buf, "PNG")
    return buf.getvalue()


def decide(s, job_id, color="blue", by="user"):
    """What the image worker and the reviewer do for a job: freeze it (the studio decides what the model is given), draw a picture
    (`color` tells pictures apart), review it, approve it."""
    job = s._get("jobs", job_id)
    job["frozen"] = s.freeze(job)
    job["result"] = {"blob": s.store.put_blob(png(color, (200, 300)))}
    s.set_job(job, "review", "codex-1", f"Ready for review: {job['title']}")
    return s.approve(job_id, by)


COLLECTIONS = ("shots", "drawings", "jobs", "assets", "actions", "scenes")


def snapshot(store):
    return {c: {d["id"]: copy.deepcopy(d) for d in store.list(c)} for c in COLLECTIONS}


def restore(store, snap):
    for c, docs in snap.items():
        for d in store.list(c):
            if d["id"] not in docs:
                store.delete(c, d["id"])
        for d in docs.values():
            store.put(c, copy.deepcopy(d))


_FX = {}


def fixture():
    """The studio every test starts from, built once for the whole module: Bob, a shot of 48 frames where he waves, and three approved
    drawings (the keys at frames 0 and 12, and the in-between at 6)."""
    if not _FX:
        tmp = tempfile.TemporaryDirectory()
        s = server.build(Path(tmp.name) / "data", start_engine=False)
        s.update_settings({"require_previs": False})   # (the gate has its own test below)
        bob = s.create_asset("character", "Bob", "courier")
        for v, c in VIEWS:
            s.import_view(bob["id"], v, png(c))
        rob = s.create_asset("character", "Rob", "his brother")
        p = s.create_project("Pilot")
        shot = s.create_shot(p["id"], "Wave", duration=48)
        cast = s.add_cast(shot["id"], bob["id"])
        s.apply_preset(shot["id"], cast["id"], 12, "wave_right")
        sid, lid = shot["id"], cast["layer_id"]
        decide(s, s.request_key(sid, lid, 0)["id"], "blue")
        decide(s, s.request_key(sid, lid, 12)["id"], "green")
        plan = s.plan_inbetweens(sid, lid, 0, 12, step=6)
        assert plan["frames"] == [6], plan
        decide(s, plan["jobs"][0], "orange")
        _FX.update(tmp=tmp, s=s, bob=bob, rob=rob, sid=sid, cid=cast["id"], lid=lid, job6=plan["jobs"][0], snap=snapshot(s.store))
    return _FX


def tearDownModule():
    if _FX:
        _FX["s"].engine.stop()
        _FX["tmp"].cleanup()


class OutdatedBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for k, v in fixture().items():
            setattr(cls, k, v)

    def setUp(self):
        restore(self.s.store, self.snap)
        self.s.update_settings({"require_previs": False})

    # (small helpers the tests share)
    def drawing(self, frame):
        return next(d for d in self.s.drawings(self.sid, self.lid) if d["frame"] == frame)

    def flagged(self):
        return {f: e for f, e in self.s.outdated(self.sid).get(self.lid, {}).items()}

    def key12(self):
        return next(k for k in self.s.shot(self.sid)["cast"][0]["keys"] if k["f"] == 12)


class MadeFromTest(OutdatedBase):
    def test_a_drawing_remembers_what_it_was_made_from(self):
        s = self.s
        job = s._get("jobs", self.job6)
        mf = job["frozen"]["made_from"]
        self.assertEqual(mf["v"], od.VERSION)
        self.assertEqual((mf["frame"], mf["asset"]), (6, self.bob["id"]))
        for part in ("pose", "body", "camera"):
            self.assertRegex(mf[part], r"^[0-9a-f]{16}$")
        # the two drawings it is drawn between: the drawing, its picture and the job that approved it
        ends = {e["frame"]: e for e in mf["ends"]}
        self.assertEqual(sorted(ends), [0, 12])
        for f in (0, 12):
            d = self.drawing(f)
            self.assertEqual((ends[f]["drawing"], ends[f]["blob"], ends[f]["job"], ends[f]["origin"]), (d["id"], d["blob"], d["approved_job"], "key"))
        # the character's reference views the model was given: library item, view and the approved picture
        views = {v["view"]: v for v in mf["views"]}
        self.assertEqual(set(views), {"front", "side", "back", "three_quarter_bust"})
        bob = s.asset(self.bob["id"])
        for name, v in views.items():
            self.assertEqual((v["asset"], v["blob"]), (bob["id"], bob["views"][name]["approved"]["blob"]))
        # a key is drawn between nothing; approval copies the record to the drawing
        self.assertEqual(s._get("jobs", self.drawing(0)["approved_job"])["frozen"]["made_from"]["ends"], [])
        self.assertEqual(self.drawing(6)["made_from"], mf)
        # and nothing is out of date right after it was drawn
        self.assertEqual(s.outdated(self.sid), {})
        self.assertNotIn("outdated", s.frame_states(self.sid)[self.lid])
        self.assertNotIn("outdated", s.frame_states(self.sid)[self.lid]["states"])

    def test_the_list_of_drawings_does_not_carry_it(self):
        listed = server._drawings(self.s, {"id": self.sid}, {}, {}, "user")
        self.assertEqual(len(listed), 3)
        self.assertTrue(all("made_from" not in d for d in listed))


class ReasonTest(OutdatedBase):
    def test_the_pose_at_its_frame_changed_and_changing_it_back_clears_it(self):
        s = self.s
        was = copy.deepcopy(self.key12())
        s.set_pose_key(self.sid, self.cid, 12, joints={"r_shoulder": [0, 0, 150]})
        found = self.flagged()
        # the key moved, and so did the in-between between it and the first key; the first key is where it was
        self.assertEqual(sorted(found), [6, 12])
        self.assertEqual(found[12]["why"], ["pose"])
        self.assertEqual(found[12]["text"], "The pose at frame 12 changed after this was drawn.")
        self.assertEqual(found[6]["text"], "The pose at frame 6 changed after this was drawn.")
        self.assertEqual((found[12]["drawing"], found[12]["job"]), (self.drawing(12)["id"], self.drawing(12)["approved_job"]))
        # nothing was redrawn or removed because of it
        self.assertEqual([d["status"] for d in s.drawings(self.sid, self.lid)], ["approved"] * 3)
        self.assertEqual(s.frame_states(self.sid)[self.lid]["states"][12], "outdated")
        self.assertEqual(s.frame_states(self.sid)[self.lid]["states"][0], "drawn")
        # the same pose again, by other means (the key put back as it was): the drawings are right again
        s.set_pose_key(self.sid, self.cid, 12, joints=was["joints"], root=was["root"], replace=True)
        self.assertEqual(self.flagged(), {})

    def test_saving_the_same_keys_again_changes_nothing(self):
        s = self.s
        key = self.key12()
        # the same numbers as whole numbers and as floats, and with noise far below what could be seen
        s.set_pose_key(self.sid, self.cid, 12, joints={n: [round(c) if c == round(c) else c for c in v] for n, v in key["joints"].items()},
                       root=key["root"], replace=True)
        self.assertEqual(self.flagged(), {})
        s.set_pose_key(self.sid, self.cid, 12, joints={n: [c + 1e-7 for c in v] for n, v in key["joints"].items()}, root=key["root"], replace=True)
        self.assertEqual(self.flagged(), {})
        # a joint at rest is the same as a joint nobody mentioned, however it was written
        unused = next(n for n in rig.POSABLE if n not in key["joints"])
        s.set_pose_key(self.sid, self.cid, 12, joints={unused: [0, 0, 1e-6]})
        self.assertIn(unused, self.key12()["joints"])
        self.assertEqual(self.flagged(), {})
        s.update_cast(self.sid, self.cid, {"name": "Bob"})              # (the shot is written again)
        s.set_camera3d_key(self.sid, 0, pos=[0, 1.4, 6.0])               # the camera as it was
        s.set_camera_key(self.sid, 0, {"zoom": 1.5})                     # the 2D camera move is not what a drawing is made from
        self.assertEqual(self.flagged(), {})
        self.assertEqual(s.frame_states(self.sid)[self.lid]["states"].count("outdated"), 0)

    def test_the_camera_at_its_frame_changed(self):
        s = self.s
        s.set_camera3d_key(self.sid, 0, pos=[0.6, 1.4, 6.0])
        found = self.flagged()
        self.assertEqual(sorted(found), [0, 6, 12])
        self.assertEqual({e["text"] for e in found.values()}, {f"The camera at frame {f} changed after this was drawn." for f in (0, 6, 12)})
        self.assertTrue(all(e["why"] == ["camera"] for e in found.values()))
        s.set_camera3d_key(self.sid, 0, pos=[0, 1.4, 6.0])
        self.assertEqual(self.flagged(), {})

    def test_the_body_changed(self):
        s = self.s
        s.update_cast(self.sid, self.cid, {"body": {"height_m": 2.1}})
        found = self.flagged()
        self.assertEqual(sorted(found), [0, 6, 12])
        self.assertIn("Bob's body (proportions or markers) changed after this was drawn.", found[0]["text"])
        s.update_cast(self.sid, self.cid, {"body": {"height_m": self.snap["shots"][self.sid]["cast"][0]["body"]["height_m"]}})
        self.assertEqual(self.flagged(), {})

    def test_a_key_it_was_drawn_between_was_redrawn_and_drawing_it_again_clears_it(self):
        s = self.s
        old_job = self.drawing(12)["approved_job"]
        new = s.redraw(old_job, "the hand was wrong")
        decide(s, new["id"], "pink")
        self.assertNotEqual(self.drawing(12)["approved_job"], old_job)
        found = self.flagged()
        # only the in-between, which was drawn from the old key; the new key is made from the pose as it is, and the first key from nothing
        self.assertEqual(sorted(found), [6])
        self.assertEqual(found[6]["why"], ["endpoint"])
        self.assertEqual(found[6]["text"], "Drawn from Bob's key at 12 before that key was redrawn.")
        # drawing it again from the new key makes it right
        again = s.redraw(self.drawing(6)["approved_job"], "from the new key")
        decide(s, again["id"], "teal")
        self.assertEqual(self.flagged(), {})

    def test_a_drawing_registered_to_the_rig_again_is_still_the_same_drawing(self):
        s = self.s
        d = self.drawing(12)
        d["blob"] = s.store.put_blob(png("black", (200, 300)))   # (what registering again does: new pixels, same job)
        s.store.put("drawings", d)
        self.assertEqual(self.flagged(), {})

    def test_a_key_that_is_gone_or_drawn_from_nothing_again(self):
        s = self.s
        s.clear_drawings(self.sid, self.lid, frames=[12])
        found = self.flagged()
        self.assertEqual(sorted(found), [6])
        self.assertEqual(found[6]["text"], "Drawn from Bob's key at 12 before that key was replaced.")

    def test_a_model_sheet_view_was_replaced_and_putting_the_same_picture_back_clears_it(self):
        s = self.s
        s.import_view(self.bob["id"], "front", png("purple"))
        found = self.flagged()
        self.assertEqual(sorted(found), [0, 6, 12])
        self.assertTrue(all(e["why"] == ["design"] for e in found.values()))
        self.assertEqual(found[6]["text"], "The approved front view of Bob was replaced after this was drawn.")
        s.import_view(self.bob["id"], "front", png("red"))   # the picture the drawings were made from
        self.assertEqual(self.flagged(), {})
        # a view that none of them was given changes nothing
        s.import_view(self.bob["id"], "expressions", png("yellow"))
        self.assertEqual(self.flagged(), {})

    def test_the_character_was_recast(self):
        s = self.s
        s.update_cast(self.sid, self.cid, {"asset_id": self.rob["id"]})
        found = self.flagged()
        self.assertEqual(sorted(found), [0, 6, 12])
        self.assertIn("is now played by Rob; this was drawn as Bob.", found[0]["text"])
        s.update_cast(self.sid, self.cid, {"asset_id": self.bob["id"]})
        self.assertEqual(self.flagged(), {})

    def test_several_reasons_are_all_told(self):
        s = self.s
        s.set_pose_key(self.sid, self.cid, 12, joints={"r_shoulder": [0, 0, 150]})
        s.set_camera3d_key(self.sid, 0, pos=[0.6, 1.4, 6.0])
        found = self.flagged()
        self.assertEqual(found[12]["why"], ["pose", "camera"])
        self.assertEqual(found[0]["why"], ["camera"])
        self.assertEqual(found[12]["text"], "The pose at frame 12 changed after this was drawn. The camera at frame 12 changed after this was drawn.")

    def test_drawings_from_before_it_was_recorded_are_never_flagged(self):
        s = self.s
        for d in s.drawings(self.sid):
            d.pop("made_from")                     # (as a drawing approved by the studio of an earlier day is)
            s.store.put("drawings", d)
        s.set_pose_key(self.sid, self.cid, 12, joints={"r_shoulder": [0, 0, 150]})
        s.set_camera3d_key(self.sid, 0, pos=[0.6, 1.4, 6.0])
        s.import_view(self.bob["id"], "front", png("purple"))
        self.assertEqual(s.outdated(self.sid), {})
        self.assertEqual(s.frame_states(self.sid)[self.lid]["states"].count("outdated"), 0)
        self.assertEqual(s.qa_report(self.sid)["Bob"]["outdated"], {"count": 0})
        # a drawing approved from a job frozen before this existed has none either
        d = self.drawing(12)
        job = s._get("jobs", d["approved_job"])
        job["frozen"].pop("made_from")
        s.store.put("jobs", job)
        self.assertEqual(s.outdated(self.sid), {})


class KeptAnswerTest(OutdatedBase):
    def test_signatures_are_kept_under_the_revisions_of_the_documents(self):
        s = self.s
        s.set_pose_key(self.sid, self.cid, 12, joints={"r_shoulder": [0, 0, 150]})
        with mock.patch.object(od, "pose_signature", wraps=od.pose_signature) as pose, \
                mock.patch.object(od, "camera_signature", wraps=od.camera_signature) as cam:
            self.assertEqual(sorted(self.flagged()), [6, 12])
            first = (pose.call_count, cam.call_count)
            self.assertEqual(first, (3, 3))                       # one for each drawing
            for _ in range(5):
                s.outdated(self.sid)
                s.frame_states(self.sid)
            self.assertEqual((pose.call_count, cam.call_count), first)   # nothing was worked out again: the shot was not written
            s.set_pose_key(self.sid, self.cid, 12, joints={"r_shoulder": [0, 0, 100]})
            s.outdated(self.sid)
            self.assertEqual(pose.call_count, first[0] + 3)       # worked out again, once, when the shot was written
        self.assertEqual(sorted(self.flagged()), [6, 12])

    def test_what_a_frame_shows_is_kept_too(self):
        s = self.s
        with mock.patch.object(compose, "_stale", wraps=compose._stale) as stale:
            s.frame_states(self.sid)
            n = stale.call_count
            self.assertGreater(n, 0)
            s.frame_states(self.sid)
            self.assertEqual(stale.call_count, n)
            s.set_pose_key(self.sid, self.cid, 30, joints={"r_shoulder": [0, 0, 50]})
            s.frame_states(self.sid)
            self.assertGreater(stale.call_count, n)

    def test_a_shot_that_is_not_there(self):
        with self.assertRaises(Exception) as cm:
            self.s.frame_states("sht_nothere")
        self.assertIn("no shot with id sht_nothere", str(cm.exception))
        with self.assertRaises(Exception):
            self.s.outdated_view("sht_nothere")


class SceneTest(OutdatedBase):
    def test_a_shot_in_a_scene_is_checked_against_the_scene(self):
        s = self.s
        s.scene_from_shot(self.sid)
        self.assertEqual(self.flagged(), {})            # the same action in the same frames: nothing changed by making it a scene
        s.set_pose_key(self.sid, self.cid, 12, joints={"r_shoulder": [0, 0, 150]})   # (written to the scene)
        self.assertEqual(sorted(self.flagged()), [6, 12])
        self.assertEqual(s.frame_states(self.sid)[self.lid]["states"][12], "outdated")


class RedrawTest(OutdatedBase):
    def test_redrawing_what_is_out_of_date_in_the_right_order(self):
        s = self.s
        s.set_pose_key(self.sid, self.cid, 12, joints={"r_shoulder": [0, 0, 150]})
        res = s.redraw_outdated(self.sid)
        self.assertEqual([q["frame"] for q in res["queued"]], [12, 6])            # the key first, then the in-between drawn from it
        self.assertEqual((res["skipped"], res["held"]), ([], 0))
        self.assertIn("Queued 2 redraws of outdated drawings", res["text"])
        j12, j6 = (s._get("jobs", q["job_id"]) for q in res["queued"])
        # through the redraw path: the reason is the note, it is a second attempt of the job that drew it, it is reviewed like any other
        self.assertIn("The pose at frame 12 changed after this was drawn.", j12["request"]["note"])
        self.assertEqual((j12["previous"], j12["attempt"], j12["review_class"], j12["status"]), (self.drawing(12)["approved_job"], 2, "key", "waiting"))
        self.assertEqual((j6["previous"], j6["review_class"], j6["type"]), (self.drawing(6)["approved_job"], "inbetween", "inbetween"))
        self.assertEqual(j12["request"]["flag"], "outdated")
        # the in-between is drawn from the new version of the key: it waits for the key's redraw to be decided
        self.assertEqual(j12["deps"], [])
        self.assertEqual(j6["deps"], [{"drawing": self.drawing(0)["id"]}, {"drawing": self.drawing(12)["id"], "after": j12["id"]}])
        self.assertEqual((s.deps_state(j12), s.deps_state(j6)), ("ready", "waiting"))
        waits = s._waiting_on(j6)
        self.assertEqual([w["status"] for w in waits], ["waiting"])
        self.assertIn(j12["title"], waits[0]["text"])
        # what the timeline shows meanwhile: the redraws are on their way, and the old drawings are still the ones that are out of date
        fs = s.frame_states(self.sid)[self.lid]
        self.assertEqual((fs["states"][12], fs["states"][6]), ("waiting", "waiting"))
        self.assertEqual({f: e["redrawing"] for f, e in fs["outdated"].items()}, {12: True, 6: True})
        # asking again leaves them alone
        again = s.redraw_outdated(self.sid)
        self.assertEqual(again["queued"], [])
        self.assertEqual({k["text"] for k in again["skipped"]}, {"already being redrawn"})
        # the key is drawn and approved: the in-between may start, and is drawn from the new key
        decide(s, j12["id"], "pink")
        self.assertEqual(s.deps_state(s._get("jobs", j6["id"])), "ready")
        decide(s, j6["id"], "teal")
        self.assertEqual(s.outdated(self.sid), {})                                  # everything is made from what is now
        new = s._get("jobs", self.drawing(6)["approved_job"])
        self.assertEqual([e["job"] for e in new["frozen"]["made_from"]["ends"] if e["frame"] == 12], [j12["id"]])
        # a second try that was asked for for another reason is told apart from this kind of redraw
        retry = s.redraw(j6["id"], "the face is off")
        self.assertNotIn("flag", retry["request"])

    def test_a_second_try_of_a_redraw_is_what_the_in_between_waits_for(self):
        s = self.s
        s.set_pose_key(self.sid, self.cid, 12, joints={"r_shoulder": [0, 0, 150]})
        j12, j6 = (s._get("jobs", q["job_id"]) for q in s.redraw_outdated(self.sid)["queued"])
        again = s.redraw(j12["id"], "the hand is wrong again")        # (a rejected redraw asks again the same way)
        self.assertEqual(s._get("jobs", j6["id"])["deps"][1], {"drawing": self.drawing(12)["id"], "after": again["id"]})
        self.assertEqual(s.deps_state(s._get("jobs", j6["id"])), "waiting")
        s.cancel(again["id"])
        s.cancel(j12["id"])                                           # nothing is on its way now: it is drawn from the key there is
        self.assertEqual(s.deps_state(s._get("jobs", j6["id"])), "ready")

    def test_a_selection_a_layer_and_the_gate(self):
        s = self.s
        s.set_pose_key(self.sid, self.cid, 12, joints={"r_shoulder": [0, 0, 150]})
        res = s.redraw_outdated(self.sid, self.lid, frames=[6])
        self.assertEqual([q["frame"] for q in res["queued"]], [6])
        j6 = s._get("jobs", res["queued"][0]["job_id"])
        self.assertEqual(j6["deps"][1], {"drawing": self.drawing(12)["id"]})        # (the key is not being redrawn: nothing to wait for)
        self.assertEqual(s.deps_state(j6), "ready")
        with self.assertRaises(Exception):
            s.redraw_outdated(self.sid, "lyr_nothere")
        # the previs gate holds the redraw like any other drawing
        s.update_settings({"require_previs": True})
        res = s.redraw_outdated(self.sid, frames=[12])
        self.assertEqual((len(res["queued"]), res["held"]), (1, 1))
        self.assertIn("wait for the previs to be approved", res["text"])
        job = s._get("jobs", res["queued"][0]["job_id"])
        self.assertIn("Waiting for previs approval", job["events"][0]["message"])
        self.assertEqual(s.frame_states(self.sid)[self.lid]["states"][12], "previs")

    def test_the_person_s_request_reaches_the_director(self):
        s = self.s
        s.set_pose_key(self.sid, self.cid, 12, joints={"r_shoulder": [0, 0, 150]})
        before = len(s.recent_actions())
        s.redraw_outdated(self.sid, by="user")
        acts = s.recent_actions()[before:]
        self.assertEqual(len(acts), 1)
        self.assertIn("Asked for 2 outdated drawings of “Wave” to be redrawn", acts[0]["message"])
        self.assertTrue(any(e["type"] == "drawings.outdated" for e in s.bus.since(0)))

    def test_nothing_to_redraw(self):
        res = self.s.redraw_outdated(self.sid)
        self.assertEqual((res["queued"], res["text"]), ([], "Nothing outdated to redraw."))

    def test_an_end_drawing_that_is_gone_is_said_and_left(self):
        s = self.s
        s.set_pose_key(self.sid, self.cid, 12, joints={"r_shoulder": [0, 0, 150]})
        s.clear_drawings(self.sid, self.lid, frames=[0])
        res = s.redraw_outdated(self.sid)
        self.assertEqual(sorted(q["frame"] for q in res["queued"]), [12])
        self.assertEqual([(k["frame"], "draw that one first" in k["text"]) for k in res["skipped"]], [(6, True)])


class ReportTest(OutdatedBase):
    def test_shot_qa_lists_them_with_the_reason_and_the_frames(self):
        s = self.s
        self.assertEqual(s.qa_report(self.sid)["Bob"]["outdated"], {"count": 0})
        s.set_pose_key(self.sid, self.cid, 12, joints={"r_shoulder": [0, 0, 150]})
        s.set_camera3d_key(self.sid, 0, pos=[0.6, 1.4, 6.0])
        out = server._qa(s, {"id": self.sid}, {}, {}, "claude")["Bob"]["outdated"]
        self.assertEqual((out["count"], out["frames"]), (3, [0, 6, 12]))
        by = {g["why"]: g for g in out["reasons"]}
        self.assertEqual(by["pose"]["frames"], [6, 12])
        self.assertEqual(by["camera"]["frames"], [0, 6, 12])
        self.assertIn("The pose at these frames changed", by["pose"]["text"])
        # the jobs that drew them, in the order of the frames: what job_redraw takes
        self.assertEqual(by["camera"]["job_ids"], [self.drawing(f)["approved_job"] for f in (0, 6, 12)])
        # the usual numbers are still there
        self.assertIn("pose_err_p50", server._qa(s, {"id": self.sid}, {}, {}, "claude")["Bob"])

    def test_the_route_for_the_interface(self):
        s = self.s
        s.set_pose_key(self.sid, self.cid, 12, joints={"r_shoulder": [0, 0, 150]})
        v = server._outdated(s, {"id": self.sid}, {}, {}, "user")
        self.assertEqual(v["count"], 2)
        layer = v["layers"][0]
        self.assertEqual((layer["layer_id"], layer["name"], layer["frames"]), (self.lid, "Bob", [6, 12]))
        self.assertEqual(layer["drawings"]["12"]["text"], "The pose at frame 12 changed after this was drawn.")
        res = server._redraw_outdated(s, {"id": self.sid}, {}, {"layer_id": self.lid, "frames": [12]}, "user")
        self.assertEqual([q["frame"] for q in res["queued"]], [12])
        # asking for new drawings is not an edit of the shot: it needs no reason (it carries its own: what changed)
        self.assertFalse(server.is_edit("POST", f"/api/shots/{self.sid}/redraw-outdated"))

    def test_the_frame_states_for_the_interface(self):
        s = self.s
        s.set_pose_key(self.sid, self.cid, 12, joints={"r_shoulder": [0, 0, 150]})
        fs = server._frames(s, {"id": self.sid}, {}, {}, "user")[self.lid]
        self.assertEqual(fs["states"][12], "outdated")
        self.assertEqual(fs["outdated"][12], {"why": ["pose"], "text": "The pose at frame 12 changed after this was drawn.", "redrawing": False})
        self.assertEqual(set(fs["outdated"]), {6, 12})


FAKE = str(Path(__file__).with_name("fake_codex.py"))


def settle(engine, timeout=180):
    """Run the queue until nothing is waiting, queued or running (the waiting ones start when what they wait for is decided)."""
    end = time.time() + timeout
    while time.time() < end:
        engine._tick()
        busy = [j for j in engine.store.list("jobs") if j["status"] in ("waiting", "queued", "running")]
        if not busy and not engine.running:
            return
        time.sleep(0.05)
    raise AssertionError("queue did not settle")


class EngineTest(unittest.TestCase):
    """The same through the real job engine and the offline fake Codex: no model quota is used."""

    def test_the_engine_draws_the_key_before_the_in_between_drawn_from_it(self):
        os.environ.pop("FAKE_CODEX_MODE", None)
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(Path(tmp) / "data", start_engine=False)
            self.addCleanup(s.engine.stop)
            auto = {**s.settings()["review_policy"], "reference": "auto", "key": "auto", "inbetween": "auto"}
            s.update_settings({"codex_command": FAKE, "require_previs": False, "review_policy": auto})
            bob = s.create_asset("character", "Bob", "courier")
            for v, c in VIEWS:
                s.import_view(bob["id"], v, png(c))
            shot = s.create_shot(s.create_project("P")["id"], "Wave", duration=24)
            cast = s.add_cast(shot["id"], bob["id"])
            s.apply_preset(shot["id"], cast["id"], 12, "wave_right")
            sid, lid = shot["id"], cast["layer_id"]
            decide(s, s.request_key(sid, lid, 0)["id"], "blue")                  # (drawn and approved by the person's hand, as above)
            decide(s, s.request_key(sid, lid, 12)["id"], "green")
            decide(s, s.plan_inbetweens(sid, lid, 0, 12, step=6)["jobs"][0], "orange")
            self.assertEqual({d["status"] for d in s.drawings(sid, lid)}, {"approved"})
            self.assertEqual(s.outdated(sid), {})
            # the arm comes up: the key and the in-between are out of date, and asking for them again draws the key first
            s.set_pose_key(sid, cast["id"], 12, joints={"r_shoulder": [0, 0, 150]})
            self.assertEqual(sorted(s.outdated(sid)[lid]), [6, 12])
            res = s.redraw_outdated(sid)
            redo_key, redo_mid = (q["job_id"] for q in res["queued"])
            s.engine._tick()
            self.assertEqual(s._get("jobs", redo_mid)["status"], "waiting")             # the key is on its way: the in-between is not started
            self.assertIn(s._get("jobs", redo_key)["status"], ("queued", "running", "review", "approved"))
            settle(s.engine)
            key, between = s._get("jobs", redo_key), s._get("jobs", redo_mid)
            self.assertEqual((key["status"], between["status"]), ("approved", "approved"))
            started = next(e["ts"] for e in between["events"] if e["status"] == "running")
            decided = next(e["ts"] for e in key["events"] if e["status"] == "approved")
            self.assertGreaterEqual(started, decided)                                 # drawn after the new key was approved...
            self.assertEqual([e["job"] for e in between["frozen"]["made_from"]["ends"] if e["frame"] == 12], [redo_key])   # ...and from it
            self.assertEqual(s.outdated(sid), {})                                      # so nothing is out of date any more
            self.assertEqual(s.frame_states(sid)[lid]["states"][12], "drawn")
            self.assertIn("The pose at frame 6 changed after this was drawn.", between["request"]["note"])
            # throughput counts what happened: five drawings asked for, all approved, the two redraws told apart from second tries
            m = s.metrics()
            self.assertEqual((m["drawings"]["asked"], m["drawings"]["approved"], m["drawings"]["redone_for_changes"], m["drawings"]["redraws"]), (5, 5, 2, 0))
            self.assertEqual((m["drawings"]["first_pass"]["rate"], m["drawings"]["redraws_per_approved"]), (1.0, 0.0))
            self.assertEqual(m["time"]["review_wait_s"]["n"], 3)                        # (the three the person approved; the two approved automatically waited for nobody)
            self.assertEqual(m["time"]["machine_s"]["n"], 2)                            # (the two the image worker drew)


if __name__ == "__main__":
    unittest.main()
