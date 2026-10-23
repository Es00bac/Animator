"""The previs approval gate (docs/design.md "Previs"): nothing is drawn for a shot until the person has watched its 3D animatic and
approved it. The gate holds drawings (not reference sheets, not sound), a change to the staging asks again, only the person
decides, work already prepared is left alone, and scenes keep one approval for all their cuts. Offline: the fake Codex draws, the
fake ElevenLabs speaks, no model is started."""

import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from audio_helpers import SoundCase  # noqa: E402

from animator import previs, scenes, server  # noqa: E402
from animator.director import DirectorManager  # noqa: E402
from animator.errors import Forbidden, NotFound, StudioError  # noqa: E402

FAKE = str(Path(__file__).with_name("fake_codex.py"))
VIEWS = ("front", "side", "back", "three_quarter_bust")


def png(color=(180, 120, 90), size=(64, 96)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", size, color + (255,)).save(buf, "PNG")
    return buf.getvalue()


def drain(engine, timeout=40):
    """Run the queue until nothing is queued or running (waiting jobs may stay: they wait for something)."""
    end = time.time() + timeout
    while time.time() < end:
        engine._tick()
        if not engine.running and not engine.store.list("jobs", status="queued"):
            engine._tick()
            if not engine.running and not engine.store.list("jobs", status="queued"):
                return
        time.sleep(0.05)
    raise AssertionError("the queue did not drain")


class PrevisCase(unittest.TestCase):
    """Mara (every view approved) in a one-second shot with a pose at frame 12. The previs gate is on, as it is by default."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ.pop("FAKE_CODEX_MODE", None)
        self.s = s = server.build(self.tmp.name, start_engine=False)
        s.update_settings({"codex_command": FAKE})
        self.engine = s.engine
        self.mara = s.create_asset("character", "Mara", "courier with a green scarf")
        for v in VIEWS:
            s.import_view(self.mara["id"], v, png())
        self.project = s.create_project("Pilot", width=320, height=180)
        self.shot = s.create_shot(self.project["id"], "Leap", "Mara leaps", seconds=1)
        self.sid = self.shot["id"]
        self.cast = s.add_cast(self.sid, self.mara["id"])
        s.apply_preset(self.sid, self.cast["id"], 12, "wave_right")
        self.layer = self.cast["layer_id"]

    def tearDown(self):
        self.engine.stop()
        self.tmp.cleanup()

    def state(self, sid=None):
        return self.s.previs_state(sid or self.sid)

    def job(self, jid):
        return self.s._get("jobs", jid)


class GateTest(PrevisCase):
    def test_a_drawing_waits_for_the_previs_and_is_drawn_after_the_approval(self):
        s = self.s
        s.update_settings({"queue_paused": True})
        job = s.request_key(self.sid, self.layer, 12)
        self.assertEqual(job["status"], "waiting")
        self.assertIn("previs", job["events"][0]["message"])
        self.assertIn("waiting for previs approval", [e for e in s.bus.since(0, 500) if e["type"] == "job.created"][-1]["message"])
        self.engine._tick()
        held = self.job(job["id"])
        self.assertEqual((held["status"], held["frozen"]), ("waiting", None))   # not promoted: nothing was prepared for it
        st = s.frame_states(self.sid)[self.layer]
        self.assertEqual((st["states"][12], st["jobs"][12]), ("previs", job["id"]))
        self.assertEqual(s.previs_overview(), {"required": True, "held": 1, "shots": {self.sid: 1}})
        self.assertEqual((self.state()["held"], self.state()["ok"]), (1, False))
        s.approve_previs(self.sid, "user")
        self.assertEqual(s.previs_overview()["held"], 0)
        self.engine._tick()
        queued = self.job(job["id"])
        self.assertEqual(queued["status"], "queued")   # promoted: its pictures are fixed
        self.assertTrue(queued["frozen"]["images"])
        self.assertEqual(s.frame_states(self.sid)[self.layer]["states"][12], "queued")
        s.update_settings({"queue_paused": False})
        drain(self.engine)
        self.assertEqual(self.job(job["id"])["status"], "review")

    def test_every_kind_of_drawing_of_the_shot_is_held_and_reference_sheets_are_not(self):
        s = self.s
        s.update_settings({"queue_paused": True})
        k0 = s.request_key(self.sid, self.layer, 0)
        k12 = s.request_key(self.sid, self.layer, 12)
        between = s.plan_inbetweens(self.sid, self.layer, 0, 12, step=6)["jobs"]
        plate = s.request_background(self.sid)
        plates = [p["job"] for p in s.paint_plates(self.sid, 0, 20)["plates"]]
        crate = s.create_asset("prop", "Crate", "a wooden crate")
        s.import_view(crate["id"], "front", png())
        block = s.add_object(self.sid, "Crate", asset_id=crate["id"])
        cutout = s.request_prop(self.sid, block["id"])
        gated = [k0, k12, plate, cutout, *[self.job(j) for j in between], *[self.job(j) for j in plates]]
        self.assertEqual({j["type"] for j in gated}, {"key", "inbetween", "background", "prop"})
        sam = s.create_asset("character", "Sam", "a clerk")
        sheet = s.request_sheet(sam["id"])
        self.assertTrue(all(s.previs_allows(j) for j in sheet))
        self.assertFalse(any(s.previs_allows(j) for j in gated))
        for _ in range(2):
            self.engine._tick()
        self.assertEqual([self.job(j["id"])["status"] for j in gated if j["type"] != "inbetween"], ["waiting"] * 4 + ["waiting"] * len(plates))
        self.assertTrue(all(self.job(j)["status"] == "waiting" for j in between))
        self.assertEqual(self.job(sheet[0]["id"])["status"], "queued")   # the hero view of a library sheet goes ahead
        s.approve_previs(self.sid, "user")
        for _ in range(3):
            self.engine._tick()
        self.assertEqual(self.job(k0["id"])["status"], "queued")
        self.assertEqual(self.job(plate["id"])["status"], "queued")

    def test_the_setting_turns_the_gate_off_and_only_the_person_changes_it(self):
        s = self.s
        self.assertIs(s.settings()["require_previs"], True)
        s.update_settings({"queue_paused": True})
        job = s.request_key(self.sid, self.layer, 12)
        with self.assertRaises(Forbidden):
            s.update_settings({"require_previs": False}, by="claude")
        with self.assertRaisesRegex(StudioError, "true or false"):
            s.update_settings({"require_previs": "no"})
        self.assertIs(s.settings()["require_previs"], True)
        s.update_settings({"require_previs": False}, by="user")
        st = self.state()
        self.assertEqual((st["required"], st["status"], st["ok"], st["held"]), (False, "none", True, 0))
        self.assertIn("switched off", st["text"])
        self.assertEqual(s.previs_overview(), {"required": False, "held": 0, "shots": {}})
        self.assertEqual(s.frame_states(self.sid)[self.layer]["states"][12], "waiting")
        self.engine._tick()
        self.assertEqual(self.job(job["id"])["status"], "queued")   # no approval needed
        later = s.request_key(self.sid, self.layer, 0)
        self.assertEqual(later["events"], [])   # and nothing said about a previs
        s.update_settings({"require_previs": True})
        self.engine._tick()
        self.assertEqual(self.job(later["id"])["status"], "waiting")   # held again
        self.assertEqual(self.job(job["id"])["status"], "queued")      # but the prepared one is left alone

    def test_work_already_prepared_or_running_is_left_alone_when_the_approval_is_taken_back(self):
        s = self.s
        s.update_settings({"queue_paused": True})
        s.approve_previs(self.sid, "user")
        first = s.request_key(self.sid, self.layer, 12)
        self.engine._tick()
        frozen = self.job(first["id"])
        self.assertEqual(frozen["status"], "queued")
        s.revoke_previs(self.sid, "user")
        second = s.request_key(self.sid, self.layer, 0)
        self.engine._tick()
        self.assertEqual(self.state()["status"], "none")
        again = self.job(first["id"])
        self.assertEqual((again["status"], again["frozen"]), ("queued", frozen["frozen"]))   # untouched
        self.assertEqual((self.job(second["id"])["status"], self.job(second["id"])["frozen"]), ("waiting", None))
        s.update_settings({"queue_paused": False})
        drain(self.engine)
        self.assertEqual(self.job(first["id"])["status"], "review")   # the prepared drawing was drawn all the same
        self.assertEqual(self.job(second["id"])["status"], "waiting")

    def test_a_drawing_that_is_being_drawn_when_the_staging_changes_finishes(self):
        s = self.s
        s.approve_previs(self.sid, "user")
        job = s.request_key(self.sid, self.layer, 12)
        self.engine._tick()
        self.assertEqual(self.job(job["id"])["status"], "running")   # started on the spot (the queue is not paused)
        s.set_pose_key(self.sid, self.cast["id"], 12, joints={"neck": [20, 0, 0]})
        self.assertEqual(self.state()["status"], "changed")
        drain(self.engine)
        self.assertEqual(self.job(job["id"])["status"], "review")

    def test_taking_back_what_was_never_approved_says_nothing(self):
        s = self.s
        mark = s.bus.seq
        self.assertEqual(s.revoke_previs(self.sid, "user")["status"], "none")
        self.assertEqual([e for e in s.bus.since(mark, 50) if e["data"].get("previs")], [])
        self.assertFalse([a for a in s.recent_actions(0) if "previs" in a["message"]])

    def test_a_redraw_or_retry_of_a_drawing_waits_again(self):
        s = self.s
        s.update_settings({"queue_paused": True})
        s.approve_previs(self.sid, "user")
        job = s.request_key(self.sid, self.layer, 12)
        self.engine._tick()
        s.cancel(job["id"])
        s.revoke_previs(self.sid, "user")
        s.retry(job["id"])
        self.engine._tick()
        retried = self.job(job["id"])
        self.assertEqual((retried["status"], retried["frozen"]), ("waiting", None))
        redo = s.redraw(job["id"], "a little taller")
        self.assertEqual(self.job(redo["id"])["status"], "waiting")
        self.assertIn("previs", redo["events"][0]["message"])

    def test_what_the_model_sees_says_a_held_drawing_waits_for_the_previs(self):
        s = self.s
        job = s.request_key(self.sid, self.layer, 12)
        got = s.job_inputs(job["id"])
        self.assertFalse(got["ready"])
        self.assertEqual([(w["what"], w["status"]) for w in got["waiting_on"]], [("the shot’s previs", "previs")])
        self.assertIn("has not been approved", got["waiting_on"][0]["text"])
        s.approve_previs(self.sid, "user")
        got = s.job_inputs(job["id"])
        self.assertTrue(got["ready"])
        self.assertEqual(got["waiting_on"], [])
        s.set_camera3d_key(self.sid, 0, pos=[2, 1.5, 5])
        self.assertIn("cameras", s.job_inputs(job["id"])["waiting_on"][0]["text"])

    def test_the_previews_of_the_watch_page_are_not_redrawn_for_an_approval(self):
        s = self.s
        before = s.previews.signature(s.shot(self.sid))
        s.approve_previs(self.sid, "user")
        self.assertEqual(s.previews.signature(s.shot(self.sid)), before)


class SignatureTest(PrevisCase):
    def test_a_change_to_the_staging_asks_for_the_approval_again(self):
        s, sid, cid = self.s, self.sid, self.cast["id"]
        s.approve_previs(sid, "user")
        self.assertEqual((self.state()["status"], self.state()["ok"], self.state()["changed"]), ("approved", True, []))
        edits = [
            ("poses", lambda: s.set_pose_key(sid, cid, 6, joints={"neck": [12, 0, 0]})),
            ("poses", lambda: s.update_cast(sid, cid, {"body": {"height_m": 1.9}})),
            ("poses", lambda: s.delete_pose_key(sid, cid, 6)),
            ("cameras", lambda: s.set_camera3d_key(sid, 0, pos=[1, 1.5, 5])),
            ("set", lambda: s.add_object(sid, "Bench", "box", pos=[1, 0, 0])),
            ("lights", lambda: s.update_shot(sid, {"lights": [{"name": "Key", "role": "key", "color": "#ffffff", "intensity": 1}]})),
            ("frames", lambda: s.update_shot(sid, {"duration": 30})),
            ("frames", lambda: s.update_shot(sid, {"fps": 12})),
        ]
        for part, edit in edits:
            edit()
            st = self.state()
            self.assertEqual((part, st["status"], st["ok"]), (part, "changed", False), part)
            self.assertEqual(st["changed"], [part])
            self.assertIn("changed since the person approved", st["text"])
            s.approve_previs(sid, "user")   # the person watches it again
            self.assertEqual(self.state()["status"], "approved", part)

    def test_what_changed_is_named_in_order_and_in_plain_words(self):
        s, sid, cid = self.s, self.sid, self.cast["id"]
        s.approve_previs(sid, "user")
        s.set_camera3d_key(sid, 0, pos=[1, 1.5, 5])
        s.set_pose_key(sid, cid, 6, joints={"neck": [12, 0, 0]})
        s.add_object(sid, "Bench", "box")
        st = self.state()
        self.assertEqual(st["changed"], ["poses", "set", "cameras"])
        self.assertIn("(poses, set and cameras)", st["text"])
        self.assertEqual(previs.words(["frames"]), "length or size")
        self.assertEqual(previs.words([]), "")

    def test_what_the_drawings_do_not_depend_on_leaves_the_approval_alone(self):
        s, sid, cid = self.s, self.sid, self.cast["id"]
        s.approve_previs(sid, "user")
        sam = s.create_asset("character", "Sam", "a clerk")
        same = [
            lambda: s.set_pose_key(sid, cid, 12),   # the same key written again: 5 and 5.0 are the same staging
            lambda: s.update_cast(sid, cid, {"name": "Mara the courier"}),
            lambda: s.update_cast(sid, cid, {"asset_id": sam["id"]}),   # recast as the composite before drawing
            lambda: s.update_shot(sid, {"action": "Mara leaps over the lens, then lands"}),
            lambda: s.update_shot(sid, {"transition_in": {"type": "fade", "frames": 6}}),
            lambda: s.update_shot(sid, {"environment_id": None}),
            lambda: s.set_camera_key(sid, 0, {"zoom": 1.2}),   # the 2D camera move is not staging
            lambda: s.add_layer(sid, "vector", "Speed lines"),
            lambda: s.update_layer(sid, self.layer, {"step": 3}),
            lambda: s.add_cue(sid, "sfx", "a whoosh", 4, length=12),
        ]
        for i, edit in enumerate(same):
            edit()
            self.assertEqual(self.state()["status"], "approved", i)

    def test_a_signature_stands_for_rounded_numbers_and_ignores_order(self):
        s, sid = self.s, self.sid
        doc = s.store.get("shots", sid)
        a = previs.fingerprint(doc)
        pos = doc["cast"][0]["keys"][0]["root"]["pos"]
        doc["cast"][0]["keys"][0]["root"]["pos"] = [float(c) + 0.00001 for c in pos]   # noise far below what any drawing shows
        doc["cast"][0]["keys"][0]["root"]["pos"][1] = int(pos[1]) if float(pos[1]).is_integer() else pos[1]   # 0 and 0.0 are one number
        self.assertEqual(previs.fingerprint(doc), a)
        doc["cast"][0] = dict(reversed(list(doc["cast"][0].items())))   # the same member, its fields in another order
        doc["objects"] = list(reversed(doc["objects"]))
        self.assertEqual(previs.fingerprint(doc), a)
        doc["cast"][0]["keys"][0]["root"]["pos"][0] += 0.01
        self.assertEqual(previs.changed(a["parts"], previs.fingerprint(doc)["parts"]), ["poses"])
        self.assertEqual(set(a["parts"]), set(previs.PARTS))
        self.assertEqual(previs.fingerprint(doc), previs.fingerprint(doc), "a fingerprint is the same every time")
        # a number inside a list is rounded like any other, and a list that holds more than numbers is walked into
        self.assertEqual(previs.digest({"a": [1, 2.00004, [3, "x"]]}), previs.digest({"a": [1.0, 2.0, [3.0, "x"]]}))
        self.assertNotEqual(previs.digest({"a": [True]}), previs.digest({"a": [1.0]}), "true is not the number one")

    def test_an_approval_of_staging_that_changed_meanwhile_is_refused(self):
        s, sid, cid = self.s, self.sid, self.cast["id"]
        shown = self.state()["signature"]   # what the person's screen showed while they watched
        s.set_pose_key(sid, cid, 6, joints={"neck": [12, 0, 0]})   # the director changed it meanwhile
        with self.assertRaisesRegex(StudioError, "staging changed after you last looked"):
            s.approve_previs(sid, "user", signature=shown)
        self.assertEqual(self.state()["status"], "none")
        s.approve_previs(sid, "user", signature=self.state()["signature"])
        self.assertEqual(self.state()["status"], "approved")


class HttpCase(PrevisCase):
    """The same studio served over HTTP, called as the person (no agent header) or as an agent."""

    def setUp(self):
        super().setUp()
        server.Handler.studio = self.s
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def call(self, method, path, body=None, agent="user"):
        req = urllib.request.Request(self.url + path, method=method, data=json.dumps(body or {}).encode(),
                                     headers={"Content-Type": "application/json", "X-Animator-Agent": agent})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")


class PersonOnlyTest(HttpCase):
    def test_an_agent_is_refused_with_a_message_that_says_to_ask_the_person(self):
        s = self.s
        for agent in ("claude", "codex", "claude-ab12"):
            with self.assertRaisesRegex(Forbidden, "Only the person can approve .* ask them to watch it"):
                s.approve_previs(self.sid, agent)
        code, body = self.call("POST", f"/api/shots/{self.sid}/previs", agent="claude")
        self.assertEqual(code, 403)
        self.assertIn("ask them", body["error"])
        self.assertEqual(self.state()["status"], "none")
        code, body = self.call("POST", f"/api/shots/{self.sid}/previs")
        self.assertEqual(code, 200)
        self.assertEqual((body["status"], body["ok"], body["by"]), ("approved", True, "user"))
        code, body = self.call("DELETE", f"/api/shots/{self.sid}/previs", agent="claude")
        self.assertEqual(code, 403)
        self.assertIn("Only the person can take back", body["error"])
        self.assertEqual(self.state()["status"], "approved")
        code, _ = self.call("DELETE", f"/api/shots/{self.sid}/previs")
        self.assertEqual(code, 200)
        self.assertEqual(self.state()["status"], "none")

    def test_an_agent_cannot_write_the_approval_through_another_door(self):
        s = self.s
        fake = {"approved_at": 1, "by": "user", "signature": self.state()["signature"], "parts": {}}
        code, body = self.call("PATCH", f"/api/shots/{self.sid}", {"previs": fake}, agent="claude")
        self.assertEqual(code, 400)
        self.assertIn("cannot change previs", body["error"])
        with self.assertRaisesRegex(StudioError, "cannot change previs"):
            s.update_shot(self.sid, {"previs": fake}, by="claude")
        code, _ = self.call("PATCH", "/api/settings", {"require_previs": False}, agent="claude")
        self.assertEqual(code, 403)
        sc = s.scene_from_shot(self.sid)
        with self.assertRaisesRegex(StudioError, "cannot change previs"):
            s.update_scene(sc["id"], {"previs": fake}, by="claude")
        self.assertEqual(self.state()["status"], "none")
        self.assertIs(s.settings()["require_previs"], True)

    def test_the_state_travels_with_the_shot_and_to_the_director(self):
        s = self.s
        code, shot = self.call("GET", f"/api/shots/{self.sid}")
        self.assertEqual((code, shot["previs_state"]["status"], shot["previs_state"]["required"]), (200, "none", True))
        code, proj = self.call("GET", f"/api/projects/{self.project['id']}?previs=1")
        self.assertEqual(proj["shot_docs"][0]["previs_state"]["status"], "none")
        code, light = self.call("GET", f"/api/projects/{self.project['id']}")   # the shot list's summary: no staging, no previs
        self.assertEqual((light["shot_docs"][0]["id"], "cast" in light["shot_docs"][0], "previs_state" in light["shot_docs"][0]),
                         (self.sid, False, False))
        code, summary = self.call("GET", f"/api/shots/{self.sid}/summary", agent="claude")   # what shot_get returns
        self.assertEqual((summary["previs_state"]["ok"], summary["previs_state"]["status"]), (False, "none"))
        self.assertIn("ask the person to press Play and Approve", summary["previs_state"]["text"])
        code, state = self.call("GET", "/api/state")
        self.assertEqual(state["previs"], {"required": True, "held": 0, "shots": {}})
        self.assertIs(state["settings"]["require_previs"], True)
        code, got = self.call("GET", f"/api/shots/{self.sid}/previs", agent="claude")   # agents may read it
        self.assertEqual((code, got["status"]), (200, "none"))
        mark = s.bus.seq
        self.call("POST", f"/api/shots/{self.sid}/previs")
        events = [e for e in s.bus.since(mark, 100) if e["data"].get("previs")]
        self.assertEqual([(e["type"], e["data"]["shot_id"], e["data"]["previs"]) for e in events], [("shot.updated", self.sid, "approved")])
        code, shot = self.call("GET", f"/api/shots/{self.sid}")
        self.assertEqual((shot["previs_state"]["status"], shot["previs"]["by"]), ("approved", "user"))
        self.assertEqual(shot["previs"]["signature"], shot["previs_state"]["signature"])
        # the director reads the person's decision at the start of its next turn, and what holds a shot back while it is open
        mgr = DirectorManager(s)
        d = mgr.create(project_id=self.project["id"], shot_id=self.sid)
        acts = s.recent_actions(0)
        self.assertIn("Approved the previs of “Leap”", acts[-1]["message"])
        self.assertNotIn("[Previs:", mgr.awareness(d, {"shot_id": self.sid, "project_id": self.project["id"]}))
        s.set_camera3d_key(self.sid, 0, pos=[2, 1.5, 5])
        text = mgr.awareness(d, {"shot_id": self.sid, "project_id": self.project["id"]})
        self.assertIn("[Previs: The staging changed since the person approved the previs (cameras)", text)


class DirectorToolsTest(HttpCase):
    """What the director sees through its MCP tools: the state in shot_get, a drawing it queues waiting, and the refusal."""

    def setUp(self):
        super().setUp()
        from test_mcp import McpClient
        self.mcp = McpClient(self.url, env={"ANIMATOR_HOME": self.tmp.name})
        self.mcp.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
        self.mcp.raw(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def tearDown(self):
        self.mcp.close()
        super().tearDown()

    def test_the_director_reads_the_state_queues_and_is_told_to_ask(self):
        c, s = self.mcp, self.s
        s.update_settings({"queue_paused": True})
        st = c.data("shot_get", shot_id=self.sid)["previs_state"]
        self.assertEqual((st["status"], st["ok"], st["required"]), ("none", False, True))
        self.assertIn("ask the person to press Play and Approve", st["text"])
        job = c.data("draw_key", shot_id=self.sid, layer_id=self.layer, frame=12)
        self.assertEqual(job["status"], "waiting")
        self.assertEqual(c.data("shot_get", shot_id=self.sid)["previs_state"]["held"], 1)
        self.assertEqual(c.data("studio_overview")["previs"], {"required": True, "held": 1, "shots": {self.sid: 1}})
        self.engine._tick()
        self.assertEqual(self.job(job["id"])["status"], "waiting")   # nothing is prepared for a drawing the person has not approved
        # the director's own request to approve is refused, in words it can pass on
        from animator.mcp import Api, ToolError
        with self.assertRaisesRegex(ToolError, "Only the person can approve .* ask them to watch it"):
            Api(self.url, agent="claude").post(f"/api/shots/{self.sid}/previs")
        s.approve_previs(self.sid, "user")
        self.assertEqual(c.data("shot_get", shot_id=self.sid)["previs_state"]["status"], "approved")
        self.engine._tick()
        self.assertEqual(self.job(job["id"])["status"], "queued")
        self.assertIs(c.data("settings_get")["require_previs"], True)


class SceneTest(PrevisCase):
    """One approval for a scene, one fingerprint per cut: a camera moved in one cut only un-approves that cut."""

    def make_scene(self):
        s = self.s
        scene = s.scene_from_shot(self.sid)
        cam_b = s.add_camera(scene["id"], "B")
        cam_a = scene["cameras"][0]["id"]
        s.set_cuts(scene["id"], [{"camera_id": cam_a, "start": 0, "end": 12}, {"camera_id": cam_b["id"], "start": 12, "end": 24}])
        a, b = sorted(scenes.shots_of(s.store, scene["id"]), key=lambda x: x["scene"]["start"])
        return scene, cam_a, cam_b["id"], a["id"], b["id"]

    def test_the_approval_moves_to_the_scene_with_the_staging(self):
        s = self.s
        s.approve_previs(self.sid, "user")
        scene = s.scene_from_shot(self.sid)
        st = self.state()
        self.assertEqual((st["status"], st["scope"], st["scene_id"], st["cuts"]), ("approved", "scene", scene["id"], 1))
        self.assertNotIn("previs", s._get("shots", self.sid))   # a linked shot keeps no record of its own
        self.assertEqual(s._get("scenes", scene["id"])["previs"]["by"], "user")
        # a shot that was not approved stays unapproved as a scene
        other = s.create_shot(self.project["id"], "Two", seconds=1)
        s.scene_from_shot(other["id"])
        self.assertEqual(s.previs_state(other["id"])["status"], "none")

    def test_an_approval_of_the_scene_covers_every_cut_and_a_changed_camera_only_its_own(self):
        s = self.s
        scene, cam_a, cam_b, a, b = self.make_scene()
        self.assertEqual(self.state(a)["status"], "none")
        s.approve_previs(a, "user")   # from the first cut: the scene's animatic as a whole
        self.assertEqual([self.state(x)["status"] for x in (a, b)], ["approved", "approved"])
        self.assertEqual(self.state(b)["cuts"], 2)
        self.assertIn("scene", self.state(a)["text"])
        s.set_scene_camera_key(scene["id"], cam_b, 12, pos=[3, 1.6, 4])
        self.assertEqual([self.state(x)["status"] for x in (a, b)], ["approved", "changed"])
        self.assertEqual(self.state(b)["changed"], ["cameras"])
        s.approve_previs(b, "user")
        self.assertEqual([self.state(x)["status"] for x in (a, b)], ["approved", "approved"])
        s.set_pose_key(a, self.cast["id"], 6, joints={"neck": [14, 0, 0]})   # the action belongs to the scene: every cut sees it
        self.assertEqual([(self.state(x)["status"], self.state(x)["changed"]) for x in (a, b)], [("changed", ["poses"])] * 2)
        s.approve_previs(b, "user")
        s.revoke_previs(a, "user")   # taking it back is the scene's too
        self.assertEqual([self.state(x)["status"] for x in (a, b)], ["none", "none"])
        self.assertNotIn("previs", s._get("scenes", scene["id"]))

    def test_a_cut_added_after_the_approval_needs_its_own(self):
        s = self.s
        scene, cam_a, cam_b, a, b = self.make_scene()
        s.approve_previs(a, "user")
        cam_c = s.add_camera(scene["id"], "C")
        out = s.set_cuts(scene["id"], [{"camera_id": cam_a, "start": 0, "end": 12}, {"camera_id": cam_b, "start": 12, "end": 18},
                                       {"camera_id": cam_c["id"], "start": 18, "end": 24}])
        c = out["created"][0]
        self.assertEqual(self.state(a)["status"], "approved")
        self.assertEqual(self.state(b)["status"], "changed")   # its cut got shorter: its frame range is not what was approved
        self.assertEqual(self.state(b)["changed"], ["frames"])
        st = self.state(c)
        self.assertEqual((st["status"], st["new_cut"], st["ok"]), ("none", True, False))
        self.assertIn("added after the previs of its scene was approved", st["text"])
        job = s.request_key(c, s._get("shots", c)["cast_layers"][self.cast["id"]], 3)
        self.assertFalse(s.previs_allows(job))
        self.assertTrue(s.previs_allows(s.request_key(a, s._get("shots", a)["cast_layers"][self.cast["id"]], 3)))

    def test_the_approval_message_says_the_scene(self):
        s = self.s
        scene, _a, _b, a, b = self.make_scene()
        mark = s.bus.seq
        s.approve_previs(b, "user")
        events = [e for e in s.bus.since(mark, 50) if e["data"].get("previs")]
        self.assertEqual([(e["type"], e["data"]["scene_id"], e["data"]["previs"]) for e in events], [("scene.updated", scene["id"], "approved")])
        self.assertIn("2 cuts", events[0]["message"])
        self.assertIn(scene["name"], s.recent_actions(0)[-1]["message"])


class StoreRevTest(unittest.TestCase):
    def test_a_document_has_a_new_rev_whenever_it_is_written_or_deleted(self):
        from animator.store import Store
        with tempfile.TemporaryDirectory() as tmp:
            st = Store(Path(tmp))
            self.assertEqual(st.rev("shots", "a"), 0)
            st.put("shots", {"id": "a", "n": 1})
            st.put("shots", {"id": "a", "n": 1})   # the same content written again is still a write, in the same millisecond or not
            self.assertEqual(st.rev("shots", "a"), 2)
            self.assertEqual((st.rev("shots", "b"), st.rev("scenes", "a")), (0, 0))   # another document, another collection
            st.delete("shots", "a")
            self.assertEqual(st.rev("shots", "a"), 3)
            st.put("shots", {"id": "a", "n": 2})
            self.assertEqual(st.rev("shots", "a"), 4)


class CacheTest(PrevisCase):
    """Where a shot stands is worked out once per revision of the shot and of its scene, and again exactly when one of them was
    written: a heavy shot costs tens of milliseconds to fingerprint, and every job, every pass of the engine and every refresh asks."""

    def counted(self):
        from unittest import mock
        patch = mock.patch.object(previs, "fingerprint", wraps=previs.fingerprint)
        self.addCleanup(patch.stop)
        return patch.start()

    def test_repeated_questions_cost_one_fingerprint(self):
        s = self.s
        fp = self.counted()
        for _ in range(5):
            self.state()
        self.assertEqual(fp.call_count, 1)
        s.update_settings({"queue_paused": True})
        k0 = s.request_key(self.sid, self.layer, 0)
        k12 = s.request_key(self.sid, self.layer, 12)
        s.plan_inbetweens(self.sid, self.layer, 0, 12, step=1)   # eleven jobs, each asks the gate
        s.job_inputs(k0["id"])
        s.frame_states(self.sid)
        s.previs_overview()
        self.assertEqual(fp.call_count, 1, "nothing about the staging was written, so nothing was worked out again")
        s.set_pose_key(self.sid, self.cast["id"], 6, joints={"neck": [9, 0, 0]})
        self.assertEqual(self.state()["status"], "none")
        self.assertEqual(fp.call_count, 2)
        for _ in range(3):
            self.state()
            s.previs_allows(k12)
        self.assertEqual(fp.call_count, 2)

    def test_an_edit_is_seen_at_once_even_when_two_edits_land_in_the_same_millisecond(self):
        s, sid, cid = self.s, self.sid, self.cast["id"]
        s.approve_previs(sid, "user")
        for i in range(20):   # the second edit of each pair undoes the first: quick enough for equal timestamps
            s.set_pose_key(sid, cid, 6, joints={"neck": [10 + i, 0, 0]})
            self.assertEqual(self.state()["status"], "changed", i)
            s.set_pose_key(sid, cid, 6, joints={"neck": [10 + i, 0, 0]})
            s.delete_pose_key(sid, cid, 6)
            self.assertEqual(self.state()["status"], "approved", i)   # back to what was approved: no neck key at frame 6

    def test_another_shot_being_written_leaves_this_one_alone(self):
        s = self.s
        other = s.create_shot(self.project["id"], "Two", seconds=1)
        self.state(), self.state(other["id"])
        fp = self.counted()
        s.add_object(other["id"], "Bench", "box")
        self.state(), self.state(other["id"])
        self.assertEqual(fp.call_count, 1)   # only the other shot was worked out again

    def test_a_scene_edit_reaches_every_cut_through_the_cache(self):
        s = self.s
        scene = s.scene_from_shot(self.sid)
        cam_a = scene["cameras"][0]["id"]
        cam_b = s.add_camera(scene["id"], "B")
        s.set_cuts(scene["id"], [{"camera_id": cam_a, "start": 0, "end": 12}, {"camera_id": cam_b["id"], "start": 12, "end": 24}])
        a, b = [x["id"] for x in sorted(scenes.shots_of(s.store, scene["id"]), key=lambda x: x["scene"]["start"])]
        s.approve_previs(a, "user")
        self.assertEqual([self.state(a)["status"], self.state(b)["status"]], ["approved", "approved"])   # kept now
        s.set_pose_key(b, self.cast["id"], 6, joints={"neck": [14, 0, 0]})   # written through the second cut: the scene changes
        self.assertEqual([self.state(a)["status"], self.state(b)["status"]], ["changed", "changed"])
        s.delete_shot(b, "user")
        self.assertEqual(self.state(a)["status"], "changed")
        with self.assertRaises(NotFound):
            self.state(b)
        self.assertIsNone(s._previs_summary(b))

    def test_the_cuts_of_a_scene_share_the_digests_of_its_cast_set_and_lights(self):
        """An episode scene's cast is a megabyte of pose keys: it is hashed once per revision of the scene, not once per cut, and
        the shared digests are exactly what each cut works out alone (a stored approval must keep matching)."""
        from unittest import mock
        s = self.s
        scene = s.scene_from_shot(self.sid)
        cam_a = scene["cameras"][0]["id"]
        cam_b = s.add_camera(scene["id"], "B")
        s.set_cuts(scene["id"], [{"camera_id": cam_a, "start": 0, "end": 12}, {"camera_id": cam_b["id"], "start": 12, "end": 24}])
        a, b = [x["id"] for x in sorted(scenes.shots_of(s.store, scene["id"]), key=lambda x: x["scene"]["start"])]
        patch = mock.patch.object(previs, "scene_parts", wraps=previs.scene_parts)
        self.addCleanup(patch.stop)
        hashed = patch.start()
        self.state(a), self.state(b), self.state(a)
        self.assertEqual(hashed.call_count, 1)
        s.set_pose_key(b, self.cast["id"], 6, joints={"neck": [14, 0, 0]})
        self.state(a), self.state(b)
        self.assertEqual(hashed.call_count, 2)
        sc = s.store.get("scenes", scene["id"])
        for sid in (a, b):
            doc = s.store.get("shots", sid)
            self.assertEqual(previs.fingerprint(doc, sc, previs.scene_parts(sc)), previs.fingerprint(doc, sc))
        plain = s.store.get("shots", s.create_shot(self.project["id"], "Plain", seconds=1)["id"])
        wrong = {"poses": "x", "set": "x", "lights": "x"}
        self.assertEqual(previs.fingerprint(plain, None, wrong), previs.fingerprint(plain))   # only for a cut of that scene

    def test_what_a_shot_is_made_of_is_read_as_the_rest_of_the_studio_reads_it(self):
        """previs.staging reads the stored documents without copying them; scenes.resolve is the shot as everything else sees it.
        They must agree (the scene's action in scene frames against the same shifted by the shot's start), or an edit could be
        approved that the person was never shown."""
        s = self.s
        s.add_object(self.sid, "Wall", "box", pos=[1, 0, -2])
        s.update_shot(self.sid, {"lights": [{"name": "Key", "role": "key", "color": "#ffffff", "intensity": 1, "keys": [{"f": 3, "v": 0.5}]}]})
        scene = s.scene_from_shot(self.sid)
        cam_a = scene["cameras"][0]["id"]
        cam_b = s.add_camera(scene["id"], "B", pos=[3, 1.5, 4], target=[0, 1, 0])
        s.set_cuts(scene["id"], [{"camera_id": cam_a, "start": 0, "end": 12}, {"camera_id": cam_b["id"], "start": 12, "end": 24}])
        for shot in scenes.shots_of(s.store, scene["id"]):
            sc, start = s.store.get("scenes", scene["id"]), shot["scene"]["start"]
            view, st = scenes.resolve(s.store, shot), previs.staging(shot, sc)
            self.assertEqual(st["start"], start)

            def shifted(keys):
                return [{**k, "f": k["f"] - start} for k in keys]

            self.assertEqual([m["id"] for m in view["cast"]], [m["id"] for m in st["cast"]])
            for mine, theirs in zip(view["cast"], st["cast"]):
                self.assertEqual(mine["keys"], shifted(theirs["keys"]))
                self.assertEqual(mine["body"], theirs["body"])
            self.assertEqual(view["objects"], st["objects"])
            self.assertEqual([L.get("keys") for L in view["lights"]], [shifted(L["keys"]) if L.get("keys") else None for L in st["lights"]])
            self.assertEqual(view["camera3d"]["keys"], shifted(st["cameras"]))
        # a plain shot is its own staging; a shot whose scene is gone is read as the plain shot it is
        plain = s.create_shot(self.project["id"], "Plain", seconds=1)
        doc = s.store.get("shots", plain["id"])
        self.assertEqual(previs.staging(doc)["cameras"], doc["camera3d"]["keys"])
        doc["scene"] = {"id": "scn_gone", "camera_id": "cam_x", "start": 5}
        self.assertEqual(previs.staging(doc, None)["start"], 0)


class SoundIsNotHeldTest(SoundCase):
    def test_takes_go_ahead_while_the_previs_is_unapproved(self):
        s = self.s
        self.assertIs(s.settings()["require_previs"], True)
        _project, shot = self.plain_shot()
        cue = s.add_cue(shot["id"], "sfx", "a bell", 0, length=24)
        job = self.take(shot["id"], cue["id"], approve=False)[0]
        self.assertEqual(job["status"], "review", job.get("error"))
        self.assertFalse(s.previs_state(shot["id"])["ok"])
        self.assertTrue(s.previs_allows(job))
        self.assertEqual(s.previs_overview()["held"], 0)


if __name__ == "__main__":
    unittest.main()
