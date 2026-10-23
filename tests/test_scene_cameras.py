"""Scenes with several cameras, as the interface and agents drive them: placing and naming cameras, keys that track or chase
a character, validated cut lists that report what they did to the shots, the scene as one read, the reasons the person's
edits carry, and the production focus."""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from animator import rig, scenes, server
from animator.director import DirectorManager
from animator.studio import Forbidden, NotFound, StudioError


class SceneFixture(unittest.TestCase):
    """A 48-frame shot with Bob walking, turned into a scene with Camera A."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = server.build(Path(self.tmp.name) / "data", start_engine=False)
        self.p = self.s.create_project("Film")
        self.shot = self.s.create_shot(self.p["id"], "Chase", duration=48)
        bob = self.s.create_asset("character", "Bob", "runner")
        self.cast = self.s.add_cast(self.shot["id"], bob["id"], pos=[0, 0, 0])
        self.s.walk(self.shot["id"], self.cast["id"], 0, 47, [0, -6])
        self.sc = self.s.scene_from_shot(self.shot["id"])
        self.camA = self.sc["cameras"][0]["id"]

    def tearDown(self):
        self.s.engine.stop()
        self.tmp.cleanup()

    def cuts(self, *spec):
        return [{"camera_id": c, "start": a, "end": b} for c, a, b in spec]


class CameraTest(SceneFixture):
    def test_a_camera_placed_from_a_view_is_one_key_for_the_whole_scene(self):
        cam = self.s.add_camera(self.sc["id"], "Street", pos=[4, 1.6, -2], target=[0, 1.1, -3], fov=50)
        self.assertEqual(cam["name"], "Street")
        self.assertEqual(len(cam["keys"]), 1)
        k = cam["keys"][0]
        self.assertEqual((k["f"], k["pos"], k["target"], k["fov"], k["roll"]), (0, [4.0, 1.6, -2.0], [0.0, 1.1, -3.0], 50.0, 0.0))
        # Held for the whole scene: the same view at any frame.
        sc = self.s.scene(self.sc["id"])
        for f in (0, 20, 47):
            self.assertEqual(rig.camera_at({"camera3d": {"keys": cam["keys"]}, "cast": sc["cast"]}, f)["pos"], [4.0, 1.6, -2.0])

    def test_cameras_get_free_letters_and_unique_names(self):
        a = self.s.add_camera(self.sc["id"])
        b = self.s.add_camera(self.sc["id"])
        self.assertEqual((a["name"], b["name"]), ("Camera B", "Camera C"))
        self.s.update_camera(self.sc["id"], a["id"], {"name": "Wide"})
        self.assertEqual(self.s.add_camera(self.sc["id"])["name"], "Camera B")       # the letter that came free is reused
        with self.assertRaises(StudioError):
            self.s.add_camera(self.sc["id"], "wide")                                  # names are compared without case
        with self.assertRaises(StudioError):
            self.s.update_camera(self.sc["id"], b["id"], {"name": "WIDE"})
        self.assertEqual(self.s.update_camera(self.sc["id"], a["id"], {"name": "WIDE"})["name"], "WIDE")   # its own name
        with self.assertRaises(StudioError):
            self.s.update_camera(self.sc["id"], a["id"], {"name": "  "})
        with self.assertRaises(StudioError):
            self.s.update_camera(self.sc["id"], a["id"], {"keys": []})

    def test_a_copy_keeps_the_keys_and_a_bad_view_is_refused(self):
        self.s.set_scene_camera_key(self.sc["id"], self.camA, 30, pos=[1, 2, 3])
        copy = self.s.add_camera(self.sc["id"], "Copy", copy_from=self.camA)
        self.assertEqual([k["f"] for k in copy["keys"]], [0, 30])
        copy["keys"][0]["pos"][0] = 99                                                # a copy, not the same list
        self.assertNotEqual(self.s.scene(self.sc["id"])["cameras"][0]["keys"][0]["pos"][0], 99)
        with self.assertRaises(StudioError):
            self.s.add_camera(self.sc["id"], "Bad", pos=[1, 2])
        with self.assertRaises(StudioError):
            self.s.add_camera(self.sc["id"], "Bad", pos=[1, 2, "x"])
        self.assertEqual(len(self.s.scene(self.sc["id"])["cameras"]), 2)

    def test_scene_camera_keys_can_track_and_chase_a_character(self):
        sid = self.sc["id"]
        cam = self.s.add_camera(sid, "Chase", pos=[0, 1.5, 6], target=[0, 1, 0])
        self.s.set_scene_camera_key(sid, cam["id"], 10, look_at={"cast_id": self.cast["id"], "joint": "head"})
        self.s.set_scene_camera_key(sid, cam["id"], 30, follow={"cast_id": self.cast["id"], "offset": [2, 0.5, 4]})
        keys = {k["f"]: k for k in self.s.scene(sid)["cameras"][1]["keys"]}
        self.assertEqual(keys[10]["look_at"], {"cast_id": self.cast["id"], "joint": "head", "offset": [0.0, 0.0, 0.0]})
        self.assertEqual(keys[30]["follow"]["joint"], "pelvis")
        # The aim really follows the walker: it moves with Bob between frames.
        sc = self.s.scene(sid)
        view = {"camera3d": {"keys": [keys[10]]}, "cast": sc["cast"]}
        z10, z40 = (rig.camera_at(view, f)["target"][2] for f in (10, 40))
        self.assertLess(z40, z10 - 2)
        # Re-keying the same frame keeps the setting; False clears it; strangers and unknown joints are refused.
        self.s.set_scene_camera_key(sid, cam["id"], 10, fov=40)
        self.assertIn("look_at", {k["f"]: k for k in self.s.scene(sid)["cameras"][1]["keys"]}[10])
        self.s.set_scene_camera_key(sid, cam["id"], 10, look_at=False)
        self.assertNotIn("look_at", {k["f"]: k for k in self.s.scene(sid)["cameras"][1]["keys"]}[10])
        with self.assertRaises(NotFound):
            self.s.set_scene_camera_key(sid, cam["id"], 12, look_at={"cast_id": "cst_nobody"})
        with self.assertRaises(StudioError):
            self.s.set_scene_camera_key(sid, cam["id"], 12, follow={"cast_id": self.cast["id"], "joint": "tail"})

    def test_deleting_a_camera_key(self):
        sid = self.sc["id"]
        self.s.set_scene_camera_key(sid, self.camA, 24, pos=[2, 2, 2])
        self.assertEqual(self.s.delete_scene_camera_key(sid, self.camA, 24), {"removed": 24})
        self.assertEqual([k["f"] for k in self.s.scene(sid)["cameras"][0]["keys"]], [0])
        with self.assertRaises(StudioError):
            self.s.delete_scene_camera_key(sid, self.camA, 0)                         # a camera keeps one key
        self.s.set_scene_camera_key(sid, self.camA, 24, pos=[2, 2, 2])
        with self.assertRaises(NotFound):
            self.s.delete_scene_camera_key(sid, self.camA, 25)


class CutsTest(SceneFixture):
    def setUp(self):
        super().setUp()
        self.camB = self.s.add_camera(self.sc["id"], "Side", pos=[6, 1.5, -3], target=[0, 1, -3])["id"]

    def test_cuts_must_be_in_order_inside_the_scene_and_not_overlap(self):
        sid, A, B = self.sc["id"], self.camA, self.camB
        for bad in ([], self.cuts((A, 0, 30), (B, 20, 48)), self.cuts((A, 0, 49)), self.cuts((A, -1, 10)),
                    self.cuts((A, 10, 10)), self.cuts(("cam_nobody", 0, 48))):
            with self.assertRaises(StudioError, msg=bad):
                self.s.set_cuts(sid, bad)
        # Nothing of a refused edit sticks.
        self.assertEqual(self.s.scene(sid)["cuts"], self.cuts((A, 0, 48)))
        # Given out of order they are put in order of time; gaps are allowed.
        out = self.s.set_cuts(sid, self.cuts((B, 30, 48), (A, 0, 20)))
        self.assertEqual([c["start"] for c in out["scene"]["cuts"]], [0, 30])
        self.assertEqual(self.s.project(self.p["id"])["shots"], out["shots"])

    def test_the_report_says_which_shots_are_new_and_which_are_kept_aside(self):
        sid, A, B = self.sc["id"], self.camA, self.camB
        first = self.s.set_cuts(sid, self.cuts((A, 0, 24), (B, 24, 48)))
        self.assertEqual(len(first["created"]), 1)                                    # the original shot became cut 1
        self.assertEqual(first["aside"], [])
        second_id = first["shots"][1]
        self.assertEqual(first["scene"]["cuts"][1]["shot_id"], second_id)
        # Move the cut: the later shot starts on another frame, so it is a new shot; the old one waits, with its drawings.
        self.s.store.put("drawings", {"id": "drw_x", "shot_id": second_id, "layer_id": "l", "frame": 3, "blob": "ab" * 32})
        moved = self.s.set_cuts(sid, self.cuts((A, 0, 30), (B, 30, 48)))
        self.assertEqual(len(moved["created"]), 1)
        self.assertNotEqual(moved["shots"][1], second_id)
        self.assertEqual(moved["shots"][0], first["shots"][0])                       # same camera and start: kept
        self.assertEqual(self.s.shot(first["shots"][0])["duration"], 30)
        self.assertEqual([(a["id"], a["drawings"]) for a in moved["aside"]], [(second_id, 1)])
        self.assertEqual(self.s.project(self.p["id"])["shots"], moved["shots"])      # the old one has left the order
        # Moving it back brings the old shot (and its drawings) back; the newer one is kept aside in its turn.
        back = self.s.set_cuts(sid, self.cuts((A, 0, 24), (B, 24, 48)))
        self.assertEqual((back["shots"][1], back["created"]), (second_id, []))
        self.assertEqual(self.s.shot(second_id)["duration"], 24)
        self.assertEqual([a["id"] for a in back["aside"]], [moved["shots"][1]])

    def test_a_cuts_shot_is_as_long_as_its_cut(self):
        sid = self.sc["id"]
        first, second = self.s.set_cuts(sid, self.cuts((self.camA, 0, 24), (self.camB, 24, 48)))["shots"]
        with self.assertRaises(StudioError):
            self.s.update_shot(second, {"duration": 30})                              # would run past the scene's edit
        self.assertEqual(self.s.shot(second)["duration"], 24)
        self.s.update_shot(second, {"duration": 24, "name": "The side angle"})        # what it already is, and anything else, is fine
        self.assertEqual(self.s.shot(second)["name"], "The side angle")
        self.s.update_shot(self.s.create_shot(self.p["id"], "Plain", duration=10)["id"], {"duration": 12})   # plain shots are free

    def test_the_scene_is_read_with_the_shot_behind_every_cut(self):
        sid, A, B = self.sc["id"], self.camA, self.camB
        # Right after "make this a scene" the one cut is the original shot, with no set_cuts call yet.
        v = self.s.scene_view(sid)
        self.assertEqual([c["shot_id"] for c in v["cuts"]], [self.shot["id"]])
        self.assertEqual(v["shots"], [{"id": self.shot["id"], "name": "Chase", "camera_id": A, "start": 0, "duration": 48}])
        self.assertEqual(v["aside"], [])
        out = self.s.set_cuts(sid, self.cuts((A, 0, 12), (B, 12, 30), (A, 30, 48)))
        v = self.s.scene_view(sid)
        self.assertEqual([c["shot_id"] for c in v["cuts"]], out["shots"])
        self.assertEqual([(x["camera_id"], x["start"], x["duration"]) for x in v["shots"]], [(A, 0, 12), (B, 12, 18), (A, 30, 18)])
        self.assertEqual(len(set(c["shot_id"] for c in v["cuts"])), 3)                # two cuts of one camera are two shots

    def test_the_persons_scene_edits_reach_the_director_with_their_reasons(self):
        sid, A, B = self.sc["id"], self.camA, self.camB
        mgr = DirectorManager(self.s)
        d = mgr.create(project_id=self.p["id"], shot_id=self.shot["id"])
        import time
        time.sleep(0.01)
        self.s.set_why("the second angle shows his face when he turns")
        self.s.set_cuts(sid, self.cuts((A, 0, 24), (B, 24, 48)), "user")
        self.s.set_scene_camera_key(sid, B, 30, fov=28, by="user")
        self.s.set_why("")
        self.s.set_scene_camera_key(sid, B, 36, fov=26, by="claude")                  # an agent's own edit is not the person's
        text = mgr.awareness(d, {"shot_id": self.shot["id"], "project_id": self.p["id"]})
        self.assertIn('scene "Chase": Changed the edit of scene “Chase” to 2 cuts (scene frames): Camera A 0–24, Side 24–48', text)
        self.assertIn("why: the second angle shows his face when he turns", text)
        self.assertIn("Keyed Side at scene frame 30", text)
        self.assertNotIn("scene frame 36", text)
        acts = self.s.recent_actions(0)
        self.assertTrue(all(a["scene_id"] == sid and a["project_id"] == self.p["id"] for a in acts if "scene" in a["message"]))
        self.assertIn('scene camera cam_1', mgr.context_line(d, {"selection": {"cameraId": "cam_1"}}))


class FocusTest(SceneFixture):
    def test_only_the_person_sets_the_focus_and_the_director_is_told(self):
        pid, sid = self.p["id"], self.shot["id"]
        mgr = DirectorManager(self.s)
        d = mgr.create(project_id=pid, shot_id=sid)
        with self.assertRaises(Forbidden):
            self.s.set_focus(pid, sid, "claude")
        import time
        time.sleep(0.01)
        self.s.set_focus(pid, sid)
        self.assertEqual(self.s.project(pid)["focus_shot_id"], sid)
        self.assertIn('"Chase": Now drawing only “Chase”', mgr.awareness(d, {"project_id": pid}))
        self.s.set_focus(pid, None)
        self.assertIsNone(self.s.project(pid)["focus_shot_id"])
        self.assertIn("Now drawing every shot again", mgr.awareness(d, {"project_id": pid}))
        with self.assertRaises(StudioError):
            self.s.set_focus(pid, "sht_elsewhere")

    def test_the_focus_is_lifted_when_its_shot_leaves_the_edit_or_is_deleted(self):
        """A focus on a shot nobody can see any more would stop the whole queue: it is lifted, and the event says so."""
        pid, sid = self.p["id"], self.sc["id"]
        camB = self.s.add_camera(sid, "Side")["id"]
        first, second = self.s.set_cuts(sid, self.cuts((self.camA, 0, 24), (camB, 24, 48)))["shots"]
        self.s.set_focus(pid, second)
        seq = self.s.bus.seq
        # Cutting at another frame makes the later shot a new one and sets the old one aside: the focus goes.
        self.s.set_cuts(sid, self.cuts((self.camA, 0, 30), (camB, 30, 48)))
        self.assertIsNone(self.s.project(pid)["focus_shot_id"])
        lifted = [e for e in self.s.bus.since(seq) if e["type"] == "project.focus"]
        self.assertEqual(len(lifted), 1)
        self.assertIn("left the edit", lifted[0]["message"])
        # A cut that keeps the focus shot (same camera and start) leaves the focus alone.
        self.s.set_focus(pid, first)
        self.s.set_cuts(sid, self.cuts((self.camA, 0, 20), (camB, 30, 48)))
        self.assertEqual(self.s.project(pid)["focus_shot_id"], first)
        # Deleting the shot in focus lifts it too.
        self.s.delete_shot(first)
        self.assertIsNone(self.s.project(pid)["focus_shot_id"])


class SceneRoutesTest(SceneFixture):
    """The same through HTTP, the way the browser calls it."""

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

    def test_which_calls_need_a_reason(self):
        sid, cam, shot = self.sc["id"], self.camA, self.shot["id"]
        for method, path in (("POST", f"/api/scenes/{sid}/cameras"), ("PATCH", f"/api/scenes/{sid}/cameras/{cam}"),
                             ("PUT", f"/api/scenes/{sid}/cameras/{cam}/keys"), ("DELETE", f"/api/scenes/{sid}/cameras/{cam}/keys/3"),
                             ("PUT", f"/api/scenes/{sid}/cuts"), ("PATCH", f"/api/scenes/{sid}"), ("POST", f"/api/shots/{shot}/to-scene")):
            self.assertTrue(server.is_edit(method, path), (method, path))
        for method, path in (("GET", f"/api/scenes/{sid}"), ("POST", f"/api/projects/{self.p['id']}/scenes"),
                             ("POST", f"/api/projects/{self.p['id']}/focus"), ("GET", f"/api/projects/{self.p['id']}/scenes")):
            self.assertFalse(server.is_edit(method, path), (method, path))
        code, body = self.call("POST", f"/api/scenes/{sid}/cameras", {"name": "Side", "pos": [5, 1.5, 2], "target": [0, 1, 0]})
        self.assertEqual(code, 428, body)
        self.assertEqual(len(self.s.scene(sid)["cameras"]), 1)
        code, cam2 = self.call("POST", f"/api/scenes/{sid}/cameras", {"name": "Side", "pos": [5, 1.5, 2], "target": [0, 1, 0], "fov": 28},
                               why="a second angle for the turn")
        self.assertEqual((code, cam2["keys"][0]["fov"]), (200, 28.0))
        # An agent needs no reason: its reasoning is in its conversation.
        code, _ = self.call("POST", f"/api/scenes/{sid}/cameras", {"name": "Top", "pos": [0, 8, 1], "target": [0, 0, 0]}, agent="claude")
        self.assertEqual(code, 200)
        self.assertEqual(self.s.recent_actions(0)[-1]["why"], "a second angle for the turn")

    def test_the_routes(self):
        sid, A = self.sc["id"], self.camA
        why = "testing"
        code, cam = self.call("POST", f"/api/scenes/{sid}/cameras", {"name": "Side", "pos": [6, 1.5, -3], "target": [0, 1, -3]}, why=why)
        self.assertEqual(code, 200)
        code, out = self.call("PUT", f"/api/scenes/{sid}/cuts", {"cuts": self.cuts((A, 0, 24), (cam["id"], 24, 48))}, why=why)
        self.assertEqual(code, 200)
        self.assertEqual((len(out["created"]), out["aside"]), (1, []))
        code, sc = self.call("GET", f"/api/scenes/{sid}")
        self.assertEqual([c["shot_id"] for c in sc["cuts"]], out["shots"])
        self.assertEqual([x["id"] for x in sc["shots"]], out["shots"])               # a shot's own id, not the scene's
        code, body = self.call("PUT", f"/api/scenes/{sid}/cuts", {"cuts": self.cuts((A, 0, 30), (cam["id"], 20, 48))}, why=why)
        self.assertEqual(code, 400)
        self.assertIn("overlap", body["error"])
        code, _ = self.call("PUT", f"/api/scenes/{sid}/cameras/{cam['id']}/keys",
                            {"f": 30, "fov": 24, "follow": {"cast_id": self.cast["id"], "offset": [1, 0, 3]}}, why=why)
        self.assertEqual(code, 200)
        keys = self.s.scene(sid)["cameras"][1]["keys"]
        self.assertEqual((keys[1]["f"], keys[1]["follow"]["cast_id"]), (30, self.cast["id"]))
        code, renamed = self.call("PATCH", f"/api/scenes/{sid}/cameras/{cam['id']}", {"name": "Over the shoulder"}, why=why)
        self.assertEqual((code, renamed["name"]), (200, "Over the shoulder"))
        code, _ = self.call("PATCH", f"/api/scenes/{sid}/cameras/{cam['id']}", {"fov": 3}, why=why)
        self.assertEqual(code, 400)
        code, _ = self.call("DELETE", f"/api/scenes/{sid}/cameras/{cam['id']}/keys/30", why=why)
        self.assertEqual(code, 200)
        code, _ = self.call("DELETE", f"/api/scenes/{sid}/cameras/{cam['id']}/keys/30", why=why)
        self.assertEqual(code, 404)

    def test_focus_over_http(self):
        pid, sid = self.p["id"], self.shot["id"]
        code, p = self.call("POST", f"/api/projects/{pid}/focus", {"shot_id": sid})
        self.assertEqual((code, p["focus_shot_id"]), (200, sid))
        code, p = self.call("GET", f"/api/projects/{pid}")
        self.assertEqual(p["focus_shot_id"], sid)
        code, body = self.call("POST", f"/api/projects/{pid}/focus", {"shot_id": None}, agent="claude")
        self.assertEqual(code, 403, body)
        code, p = self.call("POST", f"/api/projects/{pid}/focus", {"shot_id": None})
        self.assertEqual((code, p["focus_shot_id"]), (200, None))


class SceneHelpersTest(unittest.TestCase):
    def test_camera_name_and_cut_normalising(self):
        sc = {"cameras": [{"name": "Camera A"}, {"name": "Camera C"}], "duration": 24}
        self.assertEqual(scenes.camera_name(sc), "Camera B")
        self.assertEqual(scenes.camera_name(sc, "  Over   the shoulder "), "Over the shoulder")
        with self.assertRaises(ValueError):
            scenes.camera_name(sc, "camera a")
        sc["cameras"] = [{"id": "a", "name": "x"}, {"id": "b", "name": "y"}]
        self.assertEqual(scenes.normalize_cuts([{"camera_id": "b", "start": "12", "end": 24}, {"camera_id": "a", "start": 0, "end": 12.0}], sc),
                         [{"camera_id": "a", "start": 0, "end": 12}, {"camera_id": "b", "start": 12, "end": 24}])


if __name__ == "__main__":
    unittest.main()
