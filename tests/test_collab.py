"""Phase 1 collaboration: the person's edits carry a reason, are recorded and reach the director; production focus;
per-frame states; notes on frame ranges."""
import http.client
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from animator import model, server
from animator.director import DirectorManager


class CollabTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.studio = server.build(Path(self.tmp.name) / "data", start_engine=False)
        server.Handler.studio = self.studio
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        p = self.studio.create_project("Film")
        self.shot = self.studio.create_shot(p["id"], "One", duration=24)
        bob = self.studio.create_asset("character", "Bob", "courier")
        self.cast = self.studio.add_cast(self.shot["id"], bob["id"])
        self.project = p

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
            return e.code, json.loads(e.read() or b"null")

    def test_refused_edit_leaves_the_connection_usable(self):
        """The browser keeps its connection open: the refused request's unread body must not corrupt the retry that carries
        the reason (the server answered 501 to it)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        self.addCleanup(conn.close)
        path = f"/api/shots/{self.shot['id']}/camera3d/keys"
        body = json.dumps({"f": 0, "pos": [1, 1.5, 5], "target": [0, 1, 0]})
        head = {"Content-Type": "application/json", "X-Animator-Agent": "user"}
        conn.request("PUT", path, body, head)
        r = conn.getresponse()
        r.read()
        self.assertEqual(r.status, 428)
        conn.request("PUT", path, body, {**head, "X-Animator-Why": urllib.parse.quote("a street-side angle")})
        r = conn.getresponse()
        self.assertEqual(r.status, 200, r.read())

    def test_edits_need_a_reason_and_are_recorded(self):
        path = f"/api/shots/{self.shot['id']}/cast/{self.cast['id']}/keys"
        code, body = self.call("PUT", path, {"f": 6, "joints": {"neck": [10, 0, 0]}})
        self.assertEqual(code, 428, body)
        code, _ = self.call("PUT", path, {"f": 6, "joints": {"neck": [10, 0, 0]}}, why="she looks down at the note")
        self.assertEqual(code, 200)
        acts = self.studio.recent_actions(0)
        self.assertEqual(acts[-1]["why"], "she looks down at the note")
        # Agents need no reason (their reasoning is in their conversation), and generation requests need none.
        code, _ = self.call("PUT", path, {"f": 8, "joints": {"neck": [12, 0, 0]}}, agent="claude")
        self.assertEqual(code, 200)
        self.assertFalse(server.is_edit("POST", f"/api/shots/{self.shot['id']}/layers/x/key-drawing"))
        self.assertTrue(server.is_edit("DELETE", f"/api/shots/{self.shot['id']}/objects/obj_1"))
        self.assertTrue(server.is_edit("PUT", f"/api/shots/{self.shot['id']}/layers/l/keys"))

    def test_refused_edit_keeps_the_connection_usable(self):
        # The browser retries on the same keep-alive connection once the person has given a reason: the refused request's body
        # must have been read, or it is taken for the start of the next request (501).
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        try:
            path = f"/api/shots/{self.shot['id']}/layers/{self.cast['layer_id']}/keys"
            body = json.dumps({"prop": "x", "f": 0, "v": 12.5, "ease": "ease_in_out"})
            hdr = {"Content-Type": "application/json", "X-Animator-Agent": "user"}
            conn.request("PUT", path, body, hdr)
            r = conn.getresponse()
            r.read()
            self.assertEqual(r.status, 428)
            conn.request("PUT", path, body, {**hdr, "X-Animator-Why": urllib.parse.quote("the sign sits too high")})
            r = conn.getresponse()
            self.assertEqual((r.status, json.loads(r.read())["transform"]["keys"]["x"][0]["v"]), (200, 12.5))
        finally:
            conn.close()

    def test_director_sees_the_persons_changes_and_open_notes(self):
        mgr = DirectorManager(self.studio)
        d = mgr.create(project_id=self.project["id"], shot_id=self.shot["id"])
        time.sleep(0.01)   # the person acts after the conversation began (timestamps are whole milliseconds)
        self.studio.set_why("tilt the head toward the window")
        self.studio.set_pose_key(self.shot["id"], self.cast["id"], 10, joints={"head": [0, 20, 0]}, by="user")
        self.studio.add_note(self.shot["id"], "the hand pops here", "user", frame=10, frame_end=14, primary=12,
                             intent="conform")
        text = mgr.awareness(d, {"shot_id": self.shot["id"], "project_id": self.project["id"]})
        self.assertIn("tilt the head toward the window", text)
        self.assertIn("frames 10-14 (primary 12) [conform]: the hand pops here", text)

    def test_focus_limits_the_queue_to_one_shot(self):
        other = self.studio.create_shot(self.project["id"], "Two", duration=24)
        self.studio.set_focus(self.project["id"], self.shot["id"])
        self.assertTrue(self.studio.focus_allows({"shot_id": self.shot["id"]}))
        self.assertFalse(self.studio.focus_allows({"shot_id": other["id"]}))
        self.assertTrue(self.studio.focus_allows({"asset_id": "a"}))   # library work always runs
        self.studio.set_focus(self.project["id"], None)
        self.assertTrue(self.studio.focus_allows({"shot_id": other["id"]}))

    def test_frame_states(self):
        self.studio.update_settings({"require_previs": False})   # with the gate on a held drawing shows as "previs" (tests/test_previs.py)
        layer = next(l for l in self.studio.shot(self.shot["id"])["layers"] if l["kind"] == "cel")
        self.studio.request_key(self.shot["id"], layer["id"], 4)
        st = self.studio.frame_states(self.shot["id"])[layer["id"]]
        self.assertEqual(len(st["states"]), 24)
        self.assertEqual(st["states"][4], "waiting")
        self.assertEqual(st["states"][0], "empty")
