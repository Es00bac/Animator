"""Job engine and Codex worker, end to end against the offline fake Codex server. No model quota is used."""

import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from PIL import Image

from animator import server
from animator.codex_worker import CodexError, CodexImageWorker
from animator.studio import Forbidden

FAKE = str(Path(__file__).with_name("fake_codex.py"))
HAVE_GUIDE = importlib.util.find_spec("animator.guide") is not None


def drain(engine, timeout=30):
    """Run the queue until nothing is waiting-ready, queued or running."""
    end = time.time() + timeout
    while time.time() < end:
        engine._tick()
        st = engine.store
        if not engine.running and not st.list("jobs", status="queued"):
            engine._tick()
            if not engine.running and not st.list("jobs", status="queued"):
                return
        time.sleep(0.05)
    raise AssertionError("queue did not drain")


class WorkerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ.pop("FAKE_CODEX_MODE", None)

    def tearDown(self):
        os.environ.pop("FAKE_CODEX_MODE", None)
        self.tmp.cleanup()

    def test_generate(self):
        w = CodexImageWorker(FAKE, model="gpt-6.1-sol", effort="max")
        st = w.connect()
        self.assertTrue(st["subscription"])
        self.assertTrue(st["image_generation"])
        self.assertIn("gpt-6.1-sol", st["models"])
        out = w.generate("draw", [], Path(self.tmp.name))
        self.assertTrue(Path(out["path"]).exists())
        self.assertEqual(out["revised_prompt"], "fake revised prompt")
        w.close()

    def test_failures(self):
        for mode, needle in (("fail", "fake failure"), ("noimage", "without an image"), ("apikey", "ChatGPT")):
            os.environ["FAKE_CODEX_MODE"] = mode
            w = CodexImageWorker(FAKE)
            with self.assertRaises(CodexError) as cm:
                w.generate("draw", [], Path(self.tmp.name))
            self.assertIn(needle, str(cm.exception))
            w.close()


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ.pop("FAKE_CODEX_MODE", None)
        self.studio = server.build(self.tmp.name, start_engine=False)
        self.studio.update_settings({"codex_command": FAKE, "require_previs": False})   # the previs gate: tests/test_previs.py
        self.engine = self.studio.engine

    def tearDown(self):
        self.engine.stop()
        self.tmp.cleanup()

    def test_reference_sheet_flow(self):
        s = self.studio
        bob = s.create_asset("character", "Bob", "stocky courier with short red hair")
        jobs = s.request_sheet(bob["id"])
        drain(self.engine)
        front = s._get("jobs", jobs[0]["id"])
        self.assertEqual(front["status"], "review")
        # Other views wait for the approved front view.
        self.assertEqual(s._get("jobs", jobs[1]["id"])["status"], "waiting")
        # The person reserves reference approval; an agent cannot approve.
        with self.assertRaises(Forbidden):
            s.approve(front["id"], by="claude")
        s.approve(front["id"], by="user")
        blob = s.asset(bob["id"])["views"]["front"]["approved"]["blob"]
        img = Image.open(s.store.blob_path(blob))
        self.assertEqual(img.mode, "RGBA")
        alpha = img.getchannel("A")
        self.assertLess(alpha.getpixel((5, 5)), 10, "flat key background should be removed")
        self.assertGreater(alpha.getpixel((770, 500)), 245, "the subject stays opaque")
        # With auto approval the remaining views finish on their own, each referencing the front view.
        s.update_settings({"review_policy": {**s.settings()["review_policy"], "reference": "auto"}})
        drain(self.engine)
        side = s._get("jobs", jobs[1]["id"])
        self.assertEqual(side["status"], "approved")
        self.assertIn("Image 1: Approved front view of Bob", side["frozen"]["prompt"])
        self.assertTrue(all(v["approved"] for v in s.asset(bob["id"])["views"].values()))

    def test_composite_waits_for_parts(self):
        s = self.studio
        s.update_settings({"review_policy": {"reference": "auto", "key": "auto", "inbetween": "auto",
                                             "background": "auto"}})
        bob = s.create_asset("character", "Bob", "courier")
        uni = s.create_asset("outfit", "Uniform A", "navy courier uniform")
        comp = s.create_composite("Bob in Uniform A", bob["id"], [uni["id"]])
        drain(self.engine)
        self.assertTrue(all(not v["approved"] for v in s.asset(comp["id"])["views"].values()))
        s.request_sheet(bob["id"])
        s.request_sheet(uni["id"])
        drain(self.engine)
        views = s.asset(comp["id"])["views"]
        self.assertTrue(all(v["approved"] for v in views.values()))
        job = s._get("jobs", views["front"]["approved"]["job"])
        prompt = job["frozen"]["prompt"]
        self.assertIn("Outfit reference “Uniform A”", prompt)
        self.assertIn("Character reference “Bob”", prompt)

    def test_failed_job_and_retry(self):
        s = self.studio
        os.environ["FAKE_CODEX_MODE"] = "fail"
        prop = s.create_asset("prop", "Lamp", "brass desk lamp")
        job = s.request_sheet(prop["id"], ["front"])[0]
        drain(self.engine)
        self.assertEqual(s._get("jobs", job["id"])["status"], "failed")
        os.environ["FAKE_CODEX_MODE"] = "ok"
        self.engine.stop()  # the next run spawns a fresh fake server with the new mode
        self.engine.workers.clear()
        self.engine._stop.clear()
        s.retry(job["id"])
        drain(self.engine)
        self.assertEqual(s._get("jobs", job["id"])["status"], "review")

    @unittest.skipUnless(HAVE_GUIDE, "animator.guide not available")
    def test_keys_then_midpoint_first_inbetweens(self):
        s = self.studio
        s.update_settings({"review_policy": {"reference": "auto", "key": "human", "inbetween": "auto",
                                             "background": "auto"}})
        bob = s.create_asset("character", "Bob", "courier", request_sheet=True)
        drain(self.engine)
        p = s.create_project("Pilot")
        shot = s.create_shot(p["id"], "Wave", "Bob waves", seconds=1)
        cast = s.add_cast(shot["id"], bob["id"])
        s.apply_preset(shot["id"], cast["id"], 12, "wave_right")
        k0 = s.request_key(shot["id"], cast["layer_id"], 0)
        k12 = s.request_key(shot["id"], cast["layer_id"], 12)
        plan = s.plan_inbetweens(shot["id"], cast["layer_id"], 0, 12, step=2)
        self.assertEqual(plan["order"][0], {"frame": 6, "between": [0, 12], "level": 0})
        drain(self.engine)
        # Keys need the person; in-betweens cannot start before both endpoints are approved.
        self.assertEqual(s._get("jobs", k0["id"])["status"], "review")
        self.assertTrue(all(s._get("jobs", j)["status"] == "waiting" for j in plan["jobs"]))
        s.approve(k0["id"])
        s.approve(k12["id"])
        drain(self.engine)
        statuses = {d["frame"]: d["status"] for d in s.drawings(shot["id"], cast["layer_id"])}
        self.assertEqual(statuses, {0: "approved", 2: "approved", 4: "approved", 6: "approved", 8: "approved",
                                    10: "approved", 12: "approved"})
        mid = s._get("jobs", plan["jobs"][0])
        # A standing figure is drawn as a tall cut-out around the mannequin, then placed back at that window.
        self.assertEqual(mid["frozen"]["size"], [1024, 1536])
        d6 = next(d for d in s.drawings(shot["id"], cast["layer_id"]) if d["frame"] == 6)
        self.assertEqual(d6["placement"], mid["frozen"]["placement"])
        # A deeper in-between (between key 0 and the in-between at 6) also carries the run's other original key as an
        # anchor for the design, so drift in its in-between neighbour cannot carry on; one between two keys needs none.
        jobs = {s._get("jobs", j)["frame"]: s._get("jobs", j) for j in plan["jobs"]}
        anchor = [i["label"] for i in jobs[4]["frozen"]["images"] if i["label"].startswith("ANCHOR")]
        self.assertTrue(any("frame 12" in a for a in anchor), anchor)
        self.assertFalse([i for i in mid["frozen"]["images"] if i["label"].startswith("ANCHOR")])
        # Each drawing is conformed to the rig: same height as the mannequin, standing where its feet are.
        reg = mid["result"]["registration"]
        self.assertIn("scale", reg)
        from animator import imaging
        out = Image.open(s.store.blob_path(mid["result"]["blob"]))
        width = max(9, round(0.015 * min(out.size)))  # registration measures both with thin features removed
        drawn = imaging.silhouette(imaging.solid(out.getchannel("A"), width))
        with Image.open(s.store.blob_path(mid["frozen"]["register"]["mask"])) as m:
            target = imaging.silhouette(imaging.solid(m.convert("L"), width))
        self.assertAlmostEqual(drawn["height"], target["height"], delta=target["height"] * 0.02)
        self.assertAlmostEqual(drawn["bottom"], target["bottom"], delta=3)
        self.assertTrue(s.store.has_blob(mid["result"]["raw_blob"]))
        labels = [i["label"] for i in mid["frozen"]["images"]]
        self.assertTrue(labels[0].startswith("START drawing (frame 0)"))
        self.assertTrue(labels[1].startswith("END drawing (frame 12)"))
        self.assertTrue(any(l.startswith("POSE GUIDE") for l in labels))
        # The motion around this frame (f-3 ... f+3) comes as one strip, and nothing past the cap is dropped silently.
        self.assertTrue(any(l.startswith("MOTION STRIP") and "frames 3-9" in l for l in labels))
        self.assertTrue(any(l.startswith("LABELED copy") for l in labels))
        self.assertTrue(any("three more angles" in l for l in labels))
        self.assertLessEqual(len(labels), 16)


class BackgroundFreezeTest(unittest.TestCase):
    def test_linked_furniture_is_painted_from_the_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(tmp, start_engine=False)
            bench = s.create_asset("furniture", "Depot bench", "weathered wooden bench")
            import io
            buf = io.BytesIO()
            Image.new("RGB", (64, 64), (120, 80, 40)).save(buf, "PNG")
            s.import_view(bench["id"], "front", buf.getvalue())
            s.import_view(bench["id"], "three_quarter", buf.getvalue())
            shot = s.create_shot(s.create_project("P")["id"], "S", "Bob sits", seconds=1)
            s.add_object(shot["id"], "Bench", "box", [1, 0, 0], [1.4, 0.45, 0.5], asset_id=bench["id"])
            job = s.request_background(shot["id"], extend=[0, 0, 0.5, 0])
            frozen = s.freeze(s._get("jobs", job["id"]))
            self.assertIn("Design of the box block “Bench”: Depot bench", frozen["prompt"])
            self.assertIn("These layout blocks stand for specific library designs", frozen["prompt"])
            # The bench can also be drawn as its own cut-out layer, in front of the characters.
            prop = s.request_prop(shot["id"], s.shot(shot["id"])["objects"][0]["id"])
            pf = s.freeze(s._get("jobs", prop["id"]))
            self.assertIn("Depot bench", pf["prompt"])
            self.assertTrue(pf["cutout"])
            self.assertGreater(pf["placement"][0], 960)  # the bench stands right of center
            # A plate extended for a pan to the right reaches past the frame's right edge.
            x, y, w, h = frozen["placement"]
            self.assertGreater(x + w, 1920 * 1.45)
            s.engine.stop()


if __name__ == "__main__":
    unittest.main()


class MemoryGuardTest(unittest.TestCase):
    def test_no_new_worker_without_memory_and_idle_workers_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(tmp, start_engine=False)
            s.update_settings({"codex_command": FAKE, "image_workers": 3, "min_free_memory_mb": 1000,
                               "review_policy": {"reference": "auto", "key": "auto", "inbetween": "auto",
                                                 "background": "auto"}})
            eng = s.engine
            eng.memory = lambda: 400   # a machine short of memory
            for i in range(3):
                s.request_sheet(s.create_asset("prop", f"Lamp {i}", "brass desk lamp")["id"], ["front"])
            eng._tick()
            self.assertEqual(len(eng.running), 1)  # one worker may always run; no more start
            self.assertTrue(any(e["type"] == "engine.memory" for e in s.bus.since(0)))
            drain(eng)
            eng.memory = lambda: 50000
            self.assertGreaterEqual(len(eng.workers), 1)
            eng.workers["codex-3"] = eng.worker_factory("codex-3")  # an idle worker above a lowered limit
            s.update_settings({"image_workers": 1})
            eng._tick()
            self.assertNotIn("codex-3", eng.workers)
            eng.stop()


class RecycleTest(unittest.TestCase):
    def test_worker_is_replaced_after_n_turns(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(tmp, start_engine=False)
            s.update_settings({"codex_command": FAKE, "image_workers": 1, "worker_recycle_after": 2})
            eng = s.engine
            seen = []
            make = eng.worker_factory

            def factory(slot):
                w = make(slot)
                seen.append(w)
                return w
            eng.worker_factory = factory
            for i in range(4):
                s.request_sheet(s.create_asset("prop", f"Lamp {i}", "brass desk lamp")["id"], ["front"])
            drain(eng)
            self.assertEqual(len(seen), 2)  # 4 turns, a fresh worker every 2
            eng.stop()


class RemoteWorkerTest(unittest.TestCase):
    def test_a_remote_slot_uploads_inputs_and_returns_the_image(self):
        ssh = str(Path(__file__).with_name("fake_ssh.py"))
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(tmp, start_engine=False)
            s.update_settings({"codex_command": FAKE, "image_workers": 0, "ssh_command": ssh,
                               "remote_workers": [{"host": "otherbox", "count": 2, "codex_command": FAKE}],
                               "review_policy": {"reference": "auto", "key": "auto", "inbetween": "auto",
                                                 "background": "auto"}})
            eng = s.engine
            eng.remote_memory = lambda host: 50000
            bob = s.create_asset("character", "Bob", "courier", request_sheet=True)
            drain(eng)
            jobs = [j for j in s.store.list("jobs") if j.get("asset_id") == bob["id"]]
            self.assertTrue(jobs and all(j["status"] == "approved" for j in jobs), [j["status"] for j in jobs])
            self.assertTrue(all(j["worker"].startswith("otherbox-") for j in jobs))
            # The side view was drawn from the approved front view, which the remote worker had to receive.
            side = next(j for j in jobs if j["view"] == "side")
            self.assertIn("Image 1: Approved front view", side["frozen"]["prompt"])
            self.assertTrue(all(w.host == "otherbox" for w in eng.workers.values()))
            eng.stop()

    def test_workers_are_locked_down_to_image_generation(self):
        """Plugins, apps, browser and computer use, hooks and web search are off, and so is every MCP server in the
        host's Codex config (local and remote): a worker may only generate images."""
        ssh = str(Path(__file__).with_name("fake_ssh.py"))
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "codexhome"
            home.mkdir()
            (home / "config.toml").write_text('[mcp_servers.node_repl]\ncommand = "x"\n'
                                              '[mcp_servers.some-browser]\nurl = "http://127.0.0.1:1"\n')
            argv = Path(tmp) / "argv.json"
            env = {"CODEX_HOME": str(home), "FAKE_CODEX_ARGV": str(argv)}
            old = {k: os.environ.get(k) for k in env}
            os.environ.update(env)
            try:
                for host in (None, "otherbox"):
                    w = CodexImageWorker(command=FAKE, name="t-1", host=host, ssh_command=ssh)
                    w.connect()
                    w.close()
                    args = json.loads(argv.read_text())
                    for flag in ("features.plugins=false", "features.computer_use=false", "features.shell_tool=false",
                                 "features.multi_agent=false", 'web_search="disabled"',
                                 "mcp_servers.node_repl.enabled=false", "mcp_servers.some-browser.enabled=false"):
                        self.assertIn(flag, args, host)
            finally:
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_slot_hosts(self):
        from animator.jobs import slot_host
        self.assertIsNone(slot_host("codex-3"))
        self.assertEqual(slot_host("qinda-12"), "qinda")
