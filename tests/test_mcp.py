"""MCP server tests: the real `python3 -m animator mcp` process talking to a real studio HTTP server on a free port."""
import base64
import io
import json
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from animator import mcp, server  # noqa: E402

EXPECTED = """studio_overview say set_status library_list library_get library_create library_update request_sheet
create_composite create_variant project_list project_create shot_create shot_get shot_update cast_add pose_set pose_preset
pose_delete pose_walk pose_get rig_info camera3d_key camera_key camera_key_delete object_add object_update object_delete
layer_add layer_update layer_delete layer_key layer_key_delete title_add title_update credits_generate draw_key plan_inbetweens
paint_background jobs_list job_get
review_queue job_approve job_reject job_redraw job_cancel job_retry notes_list note_add note_reply note_resolve render_guide
render_frame view_image export_shot settings_get""".split()


class McpClient:
    """Speaks newline-delimited JSON-RPC to an `animator mcp` subprocess."""

    def __init__(self, url, agent="claude-test", env=None, cwd=None):
        full = {**os.environ, "PYTHONPATH": str(ROOT), "ANIMATOR_URL": url, **(env or {})}
        full.pop("ANIMATOR_AGENT", None)
        if agent:
            full["ANIMATOR_AGENT"] = agent
        self.err = tempfile.TemporaryFile()
        self.proc = subprocess.Popen([sys.executable, "-m", "animator", "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=self.err, text=True, env=full, cwd=cwd or tempfile.gettempdir())
        self.lines, self.n = queue.Queue(), 0
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def raw(self, text):
        self.proc.stdin.write(text + "\n")
        self.proc.stdin.flush()

    def recv(self, timeout=60):
        line = self.lines.get(timeout=timeout)
        if line is None:
            self.err.seek(0)
            raise AssertionError("MCP server exited: " + self.err.read().decode()[-800:])
        return json.loads(line)

    def rpc(self, method, params=None):
        self.n += 1
        self.raw(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}))
        reply = self.recv()
        assert reply["id"] == self.n, reply
        return reply

    def call(self, tool, /, **args):
        reply = self.rpc("tools/call", {"name": tool, "arguments": args})
        assert "result" in reply, reply
        return reply["result"]

    def data(self, tool, /, **args):
        res = self.call(tool, **args)
        assert not res.get("isError"), res
        return json.loads(res["content"][0]["text"])

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(10)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()
        self.proc.stdout.close()
        self.err.close()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class StudioCase(unittest.TestCase):
    """A studio served over HTTP in this process plus an MCP client against it."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.studio = server.build(cls.tmp / "data", start_engine=False)
        server.Handler.studio = cls.studio
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.httpd.daemon_threads = True
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        cls.mcp = McpClient(cls.url, env={"ANIMATOR_HOME": str(cls.tmp / "data")})
        cls.mcp.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
        cls.mcp.raw(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    @classmethod
    def tearDownClass(cls):
        cls.mcp.close()
        cls.httpd.shutdown()
        cls.httpd.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)


class ProtocolTest(StudioCase):
    def test_initialize(self):
        r = self.mcp.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}})["result"]
        self.assertEqual(r["protocolVersion"], "2025-03-26")  # the client's version is echoed
        self.assertEqual(r["capabilities"], {"tools": {}})
        self.assertEqual(r["serverInfo"]["name"], "animator")
        self.assertIn("studio_overview", r["instructions"])
        self.assertEqual(self.mcp.rpc("initialize")["result"]["protocolVersion"], "2025-06-18")
        quiet = McpClient(self.url, env={"ANIMATOR_INSTRUCTIONS": "0"})
        self.addCleanup(quiet.close)
        self.assertNotIn("instructions", quiet.rpc("initialize")["result"])

    def test_ping_notifications_and_errors(self):
        self.mcp.raw(json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}}))
        self.assertEqual(self.mcp.rpc("ping")["result"], {})  # nothing was sent for the notifications
        self.assertEqual(self.mcp.rpc("nope/nothing")["error"]["code"], -32601)
        self.assertEqual(self.mcp.rpc("tools/call", {"name": "no_such_tool"})["error"]["code"], -32602)
        self.mcp.raw("{not json")
        self.assertEqual(self.mcp.recv()["error"]["code"], -32700)
        self.mcp.raw(json.dumps({"jsonrpc": "2.0", "id": 99}))
        bad = self.mcp.recv()
        self.assertEqual((bad["id"], bad["error"]["code"]), (99, -32600))

    def test_tool_list(self):
        tools = self.mcp.rpc("tools/list")["result"]["tools"]
        names = [t["name"] for t in tools]
        self.assertEqual(len(names), len(set(names)))
        self.assertLessEqual(set(EXPECTED), set(names))
        for t in tools:
            schema = t["inputSchema"]
            self.assertEqual(schema["type"], "object", t["name"])
            self.assertGreater(len(t["description"]), 15, t["name"])
            self.assertLessEqual(set(schema.get("required", ())), set(schema["properties"]), t["name"])
            for name, prop in schema["properties"].items():  # function-calling APIs reject arrays without `items`
                if prop.get("type") == "array":
                    self.assertIn("items", prop, f"{t['name']}.{name}")
        by = {t["name"]: t for t in tools}
        self.assertTrue(by["library_list"]["annotations"]["readOnlyHint"])
        self.assertTrue(by["render_guide"]["annotations"]["readOnlyHint"])
        self.assertNotIn("annotations", by["pose_set"])
        self.assertIn("shoulder z 90", by["pose_set"]["description"])  # the rig conventions travel with the tool
        self.assertIn("wave_right", by["pose_preset"]["description"])
        self.assertIn("speedlines", by["layer_add"]["inputSchema"]["properties"]["shapes"]["description"])
        self.assertLess(len(json.dumps(tools)), 60_000)  # the manual is paid for on every turn

    def test_prompt_and_docs_name_real_tools(self):
        prompt = (ROOT / "animator" / "director_prompt.md").read_text()
        named = set(re.findall(r"`([a-z0-9_]+)`", prompt))
        self.assertEqual({t for t in named if "_" in t and t not in mcp.TOOLS}, {"you_may_approve"})
        docs = (ROOT / "docs" / "agents.md").read_text()
        for name in mcp.TOOLS:
            self.assertIn(f"`{name}`", docs, name)
        self.assertIn(f"{len(mcp.TOOLS)} tools", docs)

    def test_guide_and_overview(self):
        guide = self.mcp.call("studio_guide")["content"][0]["text"]
        self.assertIn("Cheap motion before drawn motion", guide)
        o = self.mcp.data("studio_overview")
        self.assertEqual(o["you"], "claude-test")
        self.assertIn("review_policy", o["settings"])

    def test_render_result_clips_huge_text(self):
        out = mcp.render_result("x" * 100_000)["content"][0]["text"]
        self.assertLess(len(out), mcp.MAX_TEXT + 200)
        self.assertIn("truncated", out)


class StudioToolsTest(StudioCase):
    def test_build_a_shot_from_a_character(self):
        c = self.mcp
        bob = c.data("library_create", kind="character", name="Bob", description="Tall, thirties, short brown hair",
                     body={"height_m": 1.8}, tags=["hero"])
        self.assertEqual((bob["kind"], bob["body"]["height_m"]), ("character", 1.8))
        digest = c.data("library_list", kind="character")
        self.assertEqual([(a["name"], a["ready"], a["views"]["front"]) for a in digest], [("Bob", False, None)])
        self.assertNotIn("history", json.dumps(digest))
        self.assertEqual(c.data("library_get", asset_id=bob["id"])["tags"], ["hero"])
        self.assertEqual(c.data("library_list", q="brown")[0]["id"], bob["id"])

        project = c.data("project_create", name="Pilot", description="late 90s TV anime", fps=24)
        shot = c.data("shot_create", project_id=project["id"], name="Opening", action="Bob waves", seconds=3)
        self.assertEqual((shot["duration"], shot["layers"][0]["kind"]), (72, "background"))
        cast = c.data("cast_add", shot_id=shot["id"], asset_id=bob["id"], pos=[0, 0, 0])
        sid, cid = shot["id"], cast["id"]

        key = c.data("pose_preset", shot_id=sid, cast_id=cid, frame="12", preset="wave_right")  # "12": numbers as text work
        self.assertEqual((key["f"], key["joints"]["r_shoulder"]), (12, [10.0, 0.0, 140.0]))
        key = c.data("pose_set", shot_id=sid, cast_id=cid, frame=24, joints='{"r_elbow": [60, 0, 0]}', expression="smiling",
                     ease="ease_out", root={"pos": [0.5, 0, 0], "yaw": 20})
        self.assertEqual((key["joints"]["r_elbow"], key["expression"], key["root"]["yaw"]), ([60.0, 0.0, 0.0], "smiling", 20.0))
        pose = c.data("pose_get", shot_id=sid, cast_id=cid, frame=12)
        hand = pose["screen"]["r_wrist"]
        self.assertTrue(0 < hand[0] < 1 and 0 < hand[1] < 0.5, hand)  # a raised hand is in the upper half of the guide
        walked = c.data("pose_walk", shot_id=sid, cast_id=cid, start=30, end=60, to=[1.5, 0])["keys"]
        self.assertGreater(walked, 6)          # footsteps planned frame by frame (keys on twos where nothing contacts)
        self.assertEqual(c.data("pose_delete", shot_id=sid, cast_id=cid, frame=24), {"removed": 24})
        summary = c.data("shot_get", shot_id=sid)
        self.assertEqual(summary["cast"][0]["pose_keys"][:2], [0, 12])
        self.assertIn("layers", c.data("shot_get", shot_id=sid, full=True))

        self.assertEqual(c.data("camera3d_key", shot_id=sid, frame=36, pos=[1, 1.4, 5])["pos"], [1.0, 1.4, 5.0])
        self.assertEqual(c.data("camera_key", shot_id=sid, frame=48, zoom=1.2, pan_x=40)["zoom"], 1.2)
        self.assertEqual(c.data("camera_key_delete", shot_id=sid, frame=48), {"removed": 48})
        self.assertEqual(c.data("camera_key_delete", shot_id=sid, frame=36, which="3d"), {"removed": 36})
        block = c.data("object_add", shot_id=sid, name="Table", pos=[1, 0, -1], size=[1, 0.8, 0.6])
        self.assertEqual(c.data("object_update", shot_id=sid, object_id=block["id"], color="#aa8855")["color"], "#aa8855")
        self.assertEqual(c.data("object_delete", shot_id=sid, object_id=block["id"]), {"removed": block["id"]})
        fx = c.data("layer_add", shot_id=sid, kind="vector", name="Speed lines", opacity=0.8,
                    shapes=[{"type": "speedlines", "cx": 960, "cy": 540, "count": 40, "inner": 300, "outer": 900}])
        c.data("layer_update", shot_id=sid, layer_id=fx["id"], parallax=0.5)
        keys = c.data("layer_key", shot_id=sid, layer_id=fx["id"], prop="opacity", frame=10, value="0.9")
        self.assertEqual(keys["keys"], [{"f": 10, "v": 0.9, "ease": "ease_in_out"}])
        self.assertEqual(c.data("layer_key_delete", shot_id=sid, layer_id=fx["id"], prop="opacity", frame=10)["keys"], [])
        self.assertEqual(c.data("layer_delete", shot_id=sid, layer_id=fx["id"]), {"removed": fx["id"]})
        self.assertEqual(c.data("shot_update", shot_id=sid, action="Bob waves hello", duration=80)["duration"], 80)

        note = c.data("note_add", shot_id=sid, text="Wave arm too high", frame=12, verdict="fix", x=0.4, y=0.2)
        self.assertEqual(c.data("notes_list", shot_id=sid, status="open")[0]["id"], note["id"])
        self.assertEqual(len(c.data("note_reply", note_id=note["id"], text="Lowered")["replies"]), 1)
        self.assertEqual(c.data("note_resolve", note_id=note["id"])["status"], "resolved")
        self.assertEqual(c.data("notes_list", status="open"), [])

        # everything above was attributed to the calling agent
        agents = {e["agent"] for e in self.studio.bus.since(0, 10000) if e["type"].startswith(("shot.", "asset.", "note."))}
        self.assertEqual(agents, {"claude-test"})

    def test_say_and_status_reach_the_interface(self):
        self.assertEqual(self.mcp.call("say", message="Posing Bob at frame 12", frame=12)["content"][0]["text"], "ok")
        said = [e for e in self.studio.bus.since(0, 10000) if e["type"] == "agent.said"][-1]
        self.assertEqual((said["agent"], said["message"], said["data"]["frame"]), ("claude-test", "Posing Bob at frame 12", 12))
        self.mcp.call("set_status", state="working", task="Posing the walk")
        agent = self.studio.agents["claude-test"]
        self.assertEqual((agent["state"], agent["task"], agent["kind"]), ("working", "Posing the walk", "claude"))

    def test_failures_come_back_as_error_results(self):
        c = self.mcp
        res = c.call("library_get", asset_id="ast_nope")
        self.assertTrue(res["isError"])
        self.assertEqual(res["content"][0]["text"], "no asset with id ast_nope")
        self.assertIn("missing required", c.call("pose_set", shot_id="x", cast_id="y")["content"][0]["text"])
        self.assertIn("unknown argument(s): bogus", c.call("settings_get", bogus=1)["content"][0]["text"])
        self.assertIn("kind", c.call("library_create", kind="spaceship", name="X")["content"][0]["text"])
        self.assertIn("64-character", c.call("view_image", blob="../../etc/passwd")["content"][0]["text"])
        self.assertTrue(c.call("view_image", blob="0" * 64)["isError"])

    def test_review_policy_is_respected_and_images_are_shown(self):
        c, st = self.mcp, self.studio
        art = Image.new("RGBA", (2000, 1000), (0, 0, 0, 0))
        art.paste((200, 30, 30, 255), (500, 100, 1500, 900))
        blob = st.store.put_blob_image(art)
        ast = c.data("library_create", kind="prop", name="Lamp", description="brass desk lamp")["id"]
        job = c.data("request_sheet", asset_id=ast, views=["front"])[0]
        self.assertEqual((job["status"], job["review_class"]), ("waiting", "reference"))
        st.set_job(st.store.get("jobs", job["id"]), "review", "codex-1", "ready", result={"blob": blob})

        queue_ = c.data("review_queue")
        self.assertEqual(queue_["policy"]["reference"], "human")
        self.assertEqual([(i["id"], i["blob"], i["you_may_approve"]) for i in queue_["items"]], [(job["id"], blob, False)])
        refused = c.call("job_approve", job_id=job["id"], note="looks right")
        self.assertTrue(refused["isError"])
        self.assertIn("review policy", refused["content"][0]["text"])
        self.assertEqual(c.data("jobs_list", status="review")[0]["id"], job["id"])
        self.assertIn("frozen", c.data("job_get", job_id=job["id"]))

        pic = c.call("view_image", blob=blob)
        image, caption = pic["content"]
        self.assertEqual((image["type"], image["mimeType"]), ("image", "image/png"))
        shown = Image.open(io.BytesIO(base64.b64decode(image["data"])))
        self.assertEqual(shown.size, (1024, 512))  # downscaled to the token-friendly width
        self.assertEqual(shown.getpixel((2, 2)), (221, 221, 221))  # transparency shown on light gray
        self.assertIn("Transparent areas", caption["text"])
        small = Image.open(io.BytesIO(base64.b64decode(c.call("view_image", blob=blob, width=300)["content"][0]["data"])))
        self.assertEqual(small.size, (300, 150))

        st.update_settings({"review_policy": {**st.settings()["review_policy"], "reference": "agent"}}, "user")
        self.assertTrue(c.data("review_queue")["items"][0]["you_may_approve"])
        self.assertEqual(c.data("job_approve", job_id=job["id"], note="matches the brief")["status"], "approved")
        self.assertEqual(c.data("library_get", asset_id=ast)["views"]["front"]["approved"]["blob"], blob)
        self.assertEqual(c.data("library_list", kind="prop")[0]["views"]["front"], 1)

    def test_rendering_the_pose_guide(self):
        if not (ROOT / "animator" / "guide.py").exists():
            self.skipTest("animator/guide.py not written yet")
        c = self.mcp
        bob = c.data("library_create", kind="character", name="Guide Bob", description="x")["id"]
        sid = c.data("shot_create", project_id=c.data("project_create", name="G")["id"], name="S", seconds=1)["id"]
        c.data("cast_add", shot_id=sid, asset_id=bob)
        res = c.call("render_guide", shot_id=sid, frame=0)
        self.assertFalse(res.get("isError"), res)
        image, caption = res["content"]
        shown = Image.open(io.BytesIO(base64.b64decode(image["data"])))
        self.assertLessEqual(shown.width, 1024)
        self.assertEqual(shown.size, (1024, 683))
        self.assertIn("Pose guide, frame 0", caption["text"])
        layout = c.call("render_guide", shot_id=sid, frame=0, layout=True, width=400)
        self.assertEqual(Image.open(io.BytesIO(base64.b64decode(layout["content"][0]["data"]))).width, 400)
        self.assertIn("Layout guide", layout["content"][1]["text"])


    def test_render_frame_and_export(self):
        if not (ROOT / "animator" / "compose.py").exists():
            self.skipTest("animator/compose.py not written yet")
        c = self.mcp
        sid = c.data("shot_create", project_id=c.data("project_create", name="E")["id"], name="Short", seconds=0.5)["id"]
        frame = c.call("render_frame", shot_id=sid, frame=3, width=640)
        self.assertFalse(frame.get("isError"), frame)
        self.assertEqual(Image.open(io.BytesIO(base64.b64decode(frame["content"][0]["data"]))).width, 640)
        done = c.data("export_shot", shot_id=sid, format="png", mode="animatic", wait_s=60)
        self.assertEqual(done["status"], "done", done)
        self.assertTrue(done["url"].startswith(self.url + "/exports/"))
        self.assertTrue(Path(done["path"]).is_file())
        self.assertEqual(c.data("export_shot", export_id=done["id"])["status"], "done")
        self.assertIn("shot_id", c.call("export_shot")["content"][0]["text"])


class TitleToolsTest(StudioCase):
    """The director puts words on the picture: opening titles, a lower third, captions and the end credits."""

    def test_titles_and_credits_through_the_tools(self):
        c = self.mcp
        self.studio.update_settings({"credits_name": ""}, "user")
        project = c.data("project_create", name="Titled", width=960, height=540)
        sid = c.data("shot_create", project_id=project["id"], name="One", seconds=5)["id"]
        added = c.data("title_add", shot_id=sid, template="lower_third", text="Ada Lovelace\nMathematician", start=12, seconds=2,
                       anim={"in": "fade", "out": "fade"}, style='{"size": 5, "color": "#ffcc00"}')   # style as JSON text works too
        self.assertEqual((added["template"], added["start"], added["end"], added["seconds"]), ("lower_third", 12, 60, 2))
        self.assertEqual(set(added), {"layer_id", "name", "template", "start", "end", "seconds", "font"})   # a digest, not the shapes
        layers = c.data("shot_get", shot_id=sid)["layers"]
        self.assertEqual(layers[-1]["title"]["text"], "Ada Lovelace\nMathematician")
        full = c.data("shot_get", shot_id=sid, full=True)["layers"][-1]
        self.assertEqual((full["title"]["in"], full["title"]["style"]["color"], full["title"]["style"]["size"]), ("fade", "#ffcc00", 5))
        changed = c.data("title_update", shot_id=sid, layer_id=added["layer_id"], text="Ada", seconds=3, anim={"motion": "crawl"})
        self.assertEqual((changed["start"], changed["end"], changed["name"]), (12, 84, "Lower third: Ada"))
        self.assertTrue(c.call("title_update", shot_id=sid, layer_id=added["layer_id"], style={"anchor": "nowhere"})["isError"])
        refused = c.call("title_add", shot_id=sid, template="poster", text="x")
        self.assertIn("unknown template", refused["content"][0]["text"])
        self.assertIn("no words", c.call("title_add", shot_id=sid, template="caption", text=" ")["content"][0]["text"])
        self.assertIn("anim is an object", c.call("title_add", shot_id=sid, template="caption", text="Hi", anim="fade")["content"][0]["text"])
        res = c.call("render_frame", shot_id=sid, frame=30, mode="final", width=480)
        shown = Image.open(io.BytesIO(base64.b64decode(res["content"][0]["data"]))).convert("L")
        self.assertGreater(shown.getbbox()[1], 150)                           # words low on the picture (the lower left), the rest black

        done = c.data("credits_generate", project_id=project["id"], seconds=20)
        self.assertEqual((done["seconds"], done["notes"][0].startswith("Your name")), (20, True))   # no name set: it says so
        self.assertIn("# Made with Animator", done["text"])
        self.assertEqual(c.data("project_list")[-1]["shots"][-1], done["shot_id"])
        self.assertIn("replace", c.call("credits_generate", project_id=project["id"])["content"][0]["text"])
        self.assertEqual(c.data("credits_generate", project_id=project["id"], replace=True, seconds=10)["seconds"], 10)
        edited = c.data("title_update", shot_id=done["shot_id"], layer_id=done["layer_id"], text="# Thanks\nAll of you")
        self.assertEqual((edited["template"], edited["end"] - edited["start"]), ("end_credits", 240))
        self.assertEqual(c.data("layer_delete", shot_id=sid, layer_id=added["layer_id"]), {"removed": added["layer_id"]})
        agents = {e["agent"] for e in self.studio.bus.since(0, 10000) if e["type"] == "shot.updated" and "itle" in e["message"]}
        self.assertEqual(agents, {"claude-test"})                                  # attributed to the calling agent, as every tool is

    def test_the_credits_name_is_the_persons_alone(self):
        self.assertTrue(self.mcp.call("settings_get")["content"][0]["text"].find("credits_name") > 0)
        self.assertEqual(self.studio.update_settings({"credits_name": "Jarrod C"}, "user")["credits_name"], "Jarrod C")
        res = self.mcp.data("credits_generate", project_id=self.mcp.data("project_create", name="Named")["id"])
        self.assertTrue(res["text"].startswith("# Director\nJarrod C"))           # their name and the default role come from settings
        self.studio.update_settings({"credits_name": ""}, "user")


class ConnectionTest(unittest.TestCase):
    def test_unreachable_studio_is_reported_plainly(self):
        api = mcp.Api(f"http://127.0.0.1:{free_port()}", autostart=False)
        with self.assertRaisesRegex(mcp.ToolError, "not reachable"):
            api.get("/api/state")
        self.assertTrue(mcp.call_tool(api, "studio_overview", {})["isError"])

    def test_default_agent_name_and_studio_autostart(self):
        home = Path(tempfile.mkdtemp())
        port = free_port()
        url = f"http://127.0.0.1:{port}"
        client = McpClient(url, agent=None, env={"ANIMATOR_HOME": str(home)})  # no ANIMATOR_AGENT: defaults to "claude"
        pid = None
        try:
            client.rpc("initialize")
            res = client.call("say", message="hello")  # nothing is listening: the studio is started in the background
            self.assertFalse(res.get("isError"), res)
            self.assertIn("server.log", [p.name for p in home.iterdir()])
            pid = int((home / "server.pid").read_text())
            events = json.loads(subprocess.run([sys.executable, "-c", f"import urllib.request;print(urllib.request.urlopen('{url}/api/events/recent').read().decode())"],
                                               capture_output=True, text=True, timeout=30).stdout)
            self.assertEqual([e["agent"] for e in events if e["type"] == "agent.said"], ["claude"])
        finally:
            client.close()
            if pid:
                os.kill(pid, signal.SIGTERM)
                for _ in range(100):
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        break
                    time.sleep(0.1)
            shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
