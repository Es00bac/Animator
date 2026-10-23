"""What the model sees: the pictures and words a job gives the image model (Studio.job_inputs, GET /api/jobs/{id}/inputs,
animator/sees.py), as stored for a job that was queued and as a preview for one that was not. Offline: the queue is paused or
run on the fake Codex, so no model turn ever starts."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from PIL import Image

from animator import prompts, sees, server
from animator.store import Store
from animator.studio import NotFound

FAKE = str(Path(__file__).with_name("fake_codex.py"))
JS = Path(__file__).resolve().parent.parent / "web" / "js"
NODE = shutil.which("node")
VIEWS = ("front", "side", "back", "three_quarter_bust")


def png(color=(180, 120, 90), size=(64, 96)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", size, color + (255,)).save(buf, "PNG")
    return buf.getvalue()


def pairs(images):
    return [(i["blob"], i["label"]) for i in images]


class InputsCase(unittest.TestCase):
    """Mara (every view approved), a one-second shot with her cast and a pose at frame 12. The queue is paused."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = s = server.build(self.tmp.name, start_engine=False)
        s.update_settings({"codex_command": FAKE, "queue_paused": True, "require_previs": False})   # the previs gate: tests/test_previs.py
        self.mara = s.create_asset("character", "Mara", "courier with a green scarf")
        for v in VIEWS:
            s.import_view(self.mara["id"], v, png())
        self.project = s.create_project("Pilot")
        self.shot = s.create_shot(self.project["id"], "Leap", "Mara leaps over the lens", seconds=1)
        self.cast = s.add_cast(self.shot["id"], self.mara["id"])
        s.apply_preset(self.shot["id"], self.cast["id"], 12, "wave_right")
        self.layer = self.cast["layer_id"]

    def tearDown(self):
        self.s.engine.stop()
        self.tmp.cleanup()

    def stored(self, job):
        return json.dumps(self.s._get("jobs", job["id"]), sort_keys=True)

    def approved_drawing(self, layer_id, f):
        s = self.s
        shot = s.shot(self.shot["id"])
        d = s._new_drawing(shot, s._layer(shot, layer_id), f, "key")
        d.update({"blob": s.store.put_blob(png((90 + f, 90, 120))), "status": "approved"})
        s.store.put("drawings", d)
        return d


class PreviewTest(InputsCase):
    def test_a_waiting_job_gets_a_preview_that_changes_nothing(self):
        s = self.s
        job = s.request_key(self.shot["id"], self.layer, 12)
        self.assertEqual((job["status"], job["frozen"]), ("waiting", None))
        before, seq = self.stored(job), s.bus.seq
        got = s.job_inputs(job["id"])
        # a preview, plainly marked, and the job is exactly as it was: not frozen, not promoted, nothing announced
        self.assertTrue(got["preview"])
        self.assertTrue(got["ready"])
        self.assertEqual(got["waiting_on"], [])
        self.assertIn("has not started", got["note"])
        self.assertIsNone(got["frozen_at"])
        self.assertEqual(self.stored(job), before)
        self.assertEqual(s.bus.seq, seq)
        # numbered pictures, each with its label, true size, and an explanation in plain words
        images = got["images"]
        self.assertEqual([i["n"] for i in images], list(range(1, len(images) + 1)))
        self.assertEqual([i["kind"] for i in images[:4]], ["sheet"] * 4)
        self.assertIn("pose_guide", [i["kind"] for i in images])
        for im in images:
            with Image.open(s.store.blob_path(im["blob"])) as pic:
                self.assertEqual((im["width"], im["height"]), pic.size)
            self.assertEqual(im["url"], f"/blobs/{im['blob']}.png")
            self.assertTrue(im["name"] and im["why"])
            self.assertFalse(im["missing"])
        self.assertEqual(got["about"], {"verb": "draw", "what": "frame 12 of Mara", "shot": "Leap", "kind": "Key drawing"})
        self.assertEqual(got["size"], [1024, 1536])
        # the words number the same pictures the same way, and their paragraphs join back into the prompt
        lines = [l for l in got["prompt"].splitlines() if l.startswith("Image ")]
        self.assertEqual(lines, [f"Image {i['n']}: {i['label']}" for i in images])
        self.assertEqual("\n\n".join(p["text"] for p in got["parts"]), got["prompt"])
        titles = [p["title"] for p in got["parts"]]
        for wanted in ("The job", "How to read the pose guide", "The pictures, numbered", "Canvas", "Output"):
            self.assertIn(wanted, titles)
        # and it is what the queue then freezes for the job, picture for picture
        s.engine._tick()
        queued = s._get("jobs", job["id"])
        self.assertEqual(queued["status"], "queued")
        again = s.job_inputs(job["id"])
        self.assertFalse(again["preview"])
        self.assertEqual(again["prompt"], got["prompt"])
        self.assertEqual(pairs(again["images"]), pairs(images))

    def test_a_frozen_job_is_returned_exactly_as_stored(self):
        s = self.s
        job = s.request_key(self.shot["id"], self.layer, 12)
        s.engine._tick()
        frozen = s._get("jobs", job["id"])["frozen"]
        s.update_shot(self.shot["id"], {"action": "Mara walks away instead"})  # a new preview would now read differently
        with mock.patch.object(s, "freeze", side_effect=AssertionError("a frozen job is not worked out again")):
            got = s.job_inputs(job["id"])
        self.assertFalse(got["preview"])
        self.assertEqual(got["prompt"], frozen["prompt"])
        self.assertIn("leaps over the lens", got["prompt"])
        self.assertEqual(pairs(got["images"]), pairs(frozen["images"]))
        self.assertEqual(got["size"], frozen["size"])
        self.assertIn("exactly what the image model gets", got["note"])
        self.assertIsNotNone(got["frozen_at"])

    def test_dependencies_that_are_not_approved_are_listed_not_fatal(self):
        s = self.s
        sam = s.create_asset("character", "Sam", "tall, quiet")
        s.import_view(sam["id"], "front", png())  # the other three views are not drawn
        member = s.add_cast(self.shot["id"], sam["id"])
        job = s.request_key(self.shot["id"], member["layer_id"], 0)
        got = s.job_inputs(job["id"])
        self.assertTrue(got["preview"])
        self.assertFalse(got["ready"])
        self.assertEqual([w["what"] for w in got["waiting_on"]],
                         ["Sam · side view", "Sam · back view", "Sam · three quarter bust view"])
        self.assertEqual({w["status"] for w in got["waiting_on"]}, {"missing"})
        self.assertEqual(got["waiting_on"][0]["text"], "Sam · side view has not been requested yet")
        self.assertIn("waiting for what is listed below", got["note"])
        self.assertTrue(got["images"], "what can be shown now is shown")  # Sam's front view and the pose guide
        self.assertIn("pose_guide", [i["kind"] for i in got["images"]])
        s.request_sheet(sam["id"], ["side"])  # once asked for, it says where the view is in the queue
        side = next(w for w in s._waiting_on(s._get("jobs", job["id"])) if w["what"] == "Sam · side view")
        self.assertEqual((side["status"], side["text"]), ("waiting", "Sam · side view is waiting too"))

    def test_an_in_between_waits_for_both_ends_and_a_background_plate(self):
        s = self.s
        k0 = s.request_key(self.shot["id"], self.layer, 0)
        k12 = s.request_key(self.shot["id"], self.layer, 12)
        mid = s._get("jobs", s.plan_inbetweens(self.shot["id"], self.layer, 0, 12, step=6)["jobs"][0])
        got = s.job_inputs(mid["id"])
        self.assertFalse(got["ready"])
        self.assertEqual([w["what"] for w in got["waiting_on"]], [k0["title"], k12["title"]])
        self.assertEqual({w["status"] for w in got["waiting_on"]}, {"waiting"})
        # the start and end drawings are not approved yet, so they are not in the preview, and the preview says so
        self.assertFalse({"start", "end"} & {i["kind"] for i in got["images"]})
        self.assertEqual(got["about"]["kind"], "In-between")
        # a key drawn while its background is still being painted waits for that plate too
        bg = s.request_background(self.shot["id"])
        late = s.request_key(self.shot["id"], self.layer, 6)
        plate = [w for w in s._waiting_on(s._get("jobs", late["id"])) if "background" in w["what"]]
        self.assertEqual([(w["what"], w["status"]) for w in plate], [("the background “Background”", "waiting")])
        s.cancel(bg["id"])
        self.assertEqual(s._waiting_on(s._get("jobs", late["id"])), [])  # the plate is no longer on its way: nothing to wait for

    def test_a_preview_that_cannot_be_made_says_why(self):
        s = self.s
        job = s.request_key(self.shot["id"], self.layer, 12)
        shot = s._get("shots", self.shot["id"])
        shot["layers"] = [l for l in shot["layers"] if l["id"] != self.layer]  # the layer was deleted meanwhile
        s.store.put("shots", shot)
        got = s.job_inputs(job["id"])
        self.assertTrue(got["preview"])
        self.assertTrue(got["error"])
        self.assertEqual(got["error"], "This drawing is made from a layer that no longer exists, so there is nothing to preview.")
        self.assertEqual(got["note"], got["error"])
        self.assertEqual((got["images"], got["prompt"], got["parts"]), ([], "", []))
        self.assertEqual(got["about"]["what"], job["title"])  # the names it would use are gone: the title stands in
        with self.assertRaises(NotFound):
            s.job_inputs("job_nothere")

    def test_what_the_cap_leaves_out_is_reported(self):
        s = self.s
        job = s.request_key(self.shot["id"], self.layer, 12)
        with mock.patch("animator.studio.MAX_IMAGES", 3):
            got = s.job_inputs(job["id"])
        self.assertEqual(len(got["images"]), 3)
        self.assertEqual(got["max_images"], 3)
        self.assertTrue(got["dropped"])
        self.assertTrue(all(isinstance(label, str) for label in got["dropped"]))
        self.assertTrue(any(l.startswith("POSE GUIDE") for l in got["dropped"]))  # the model sheets took the places


class ResultTest(InputsCase):
    def test_the_result_and_the_models_own_rewrite_come_with_the_pictures(self):
        s = self.s
        s.update_settings({"queue_paused": False})
        job = s.request_key(self.shot["id"], self.layer, 12, direction="a little more tired")
        end = time.time() + 60
        while time.time() < end and s._get("jobs", job["id"])["status"] != "review":
            s.engine._tick()
            time.sleep(0.1)
        self.assertEqual(s._get("jobs", job["id"])["status"], "review")
        got = s.job_inputs(job["id"])
        stored = s._get("jobs", job["id"])
        self.assertFalse(got["preview"])
        self.assertEqual(got["result"]["blob"], stored["result"]["blob"])
        self.assertEqual(got["result"]["revised_prompt"], "fake revised prompt")
        self.assertGreater(got["result"]["width"], 0)
        self.assertEqual(got["request"]["direction"], "a little more tired")
        self.assertIn("a little more tired", got["prompt"])
        self.assertEqual(got["job"]["status"], "review")
        s.approve(job["id"])
        self.assertEqual(s.job_inputs(job["id"])["job"]["status"], "approved")


class RouteTest(InputsCase):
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

    def get(self, path):
        try:
            with urllib.request.urlopen(self.url + path) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def test_the_route_answers_for_any_job_and_is_read_only(self):
        job = self.s.request_key(self.shot["id"], self.layer, 12)
        before, seq = self.stored(job), self.s.bus.seq
        status, got = self.get(f"/api/jobs/{job['id']}/inputs")
        self.assertEqual(status, 200)
        self.assertTrue(got["preview"])
        self.assertEqual(got["job"]["id"], job["id"])
        self.assertTrue(got["images"][0]["url"].startswith("/blobs/"))
        with urllib.request.urlopen(self.url + got["images"][0]["url"]) as r:  # the thumbnails are the existing blob URLs
            self.assertTrue(r.read().startswith(b"\x89PNG"))
        self.assertEqual((self.stored(job), self.s.bus.seq), (before, seq))
        status, err = self.get("/api/jobs/job_nothere/inputs")
        self.assertEqual(status, 404)
        self.assertIn("error", err)


class WordsTest(InputsCase):
    """Every label and paragraph a real job produces is one the plain-words tables recognise (sees.py), for every kind of job."""

    def look(self, job, about, kinds=()):
        job_id = job if isinstance(job, str) else job["id"]
        got = self.s.job_inputs(job_id)
        self.assertIsNone(got["error"])
        self.assertEqual((got["about"]["verb"], got["about"]["what"]), about)
        found = [i["kind"] for i in got["images"]]
        self.assertNotIn("other", found, [i["label"] for i in got["images"] if i["kind"] == "other"])
        self.assertLessEqual(set(kinds), set(found))
        self.assertEqual([p["text"][:60] for p in got["parts"] if not p["title"]], [])   # every paragraph is titled
        self.assertTrue(set(found) <= set(sees.kind_names()))
        return got

    def test_a_shots_own_style_is_the_one_its_drawings_are_made_in(self):
        """An opening drawn unlike its episode: the shot's style_id wins over the project's, and only a library style is taken."""
        s = self.s
        shot_id = self.shot["id"]
        episode = s.create_asset("style", "TV anime", "flat cel colours")
        opening = s.create_asset("style", "Gold Relay", "black and gold engraving")
        s.import_view(episode["id"], "sample", png((40, 160, 60)))
        s.import_view(opening["id"], "sample", png((220, 180, 40)))
        s.update_project(self.project["id"], {"style_id": episode["id"]})
        for f in (0, 12):
            self.approved_drawing(self.layer, f)

        def style_blob(st):
            return s.asset(st["id"])["views"]["sample"]["approved"]["blob"]

        def given():
            return {i["blob"] for i in s.job_inputs(s.request_key(shot_id, self.layer, 4)["id"])["images"]}

        self.assertIn(style_blob(episode), given())
        s.update_shot(shot_id, {"style_id": opening["id"]})
        self.assertEqual(s.shot(shot_id)["style_id"], opening["id"])
        self.assertIn(style_blob(opening), given())
        self.assertNotIn(style_blob(episode), given())
        with self.assertRaisesRegex(Exception, "style of the library"):
            s.update_shot(shot_id, {"style_id": self.mara["id"]})
        s.update_shot(shot_id, {"style_id": ""})
        self.assertNotIn("style_id", s.shot(shot_id))
        self.assertIn(style_blob(episode), given())

    def test_every_kind_of_job(self):
        s = self.s
        shot_id, member = self.shot["id"], self.cast
        style = s.create_asset("style", "Soft anime", "soft shading, warm light")
        s.import_view(style["id"], "sample", png())
        s.update_project(self.project["id"], {"style_id": style["id"]})
        s.update_shot(shot_id, {"lights": [
            {"name": "Sun", "role": "key", "color": "#ffd696", "intensity": 1.2, "dir": [0.5, 0.8, 0.6]},
            {"name": "Sky", "role": "ambient", "color": "#283c8c", "intensity": 0.5}]})
        bg = next(l for l in s.shot(shot_id)["layers"] if l["kind"] == "background")
        s.update_layer(shot_id, bg["id"], {"blob": s.store.put_blob(png((90, 140, 200), (128, 96)))})
        for f in (0, 12):
            self.approved_drawing(self.layer, f)
        # a key between two approved drawings: the drawings around it, their mannequins, the lights, the set and the style
        self.look(s.request_key(shot_id, self.layer, 4), ("draw", "frame 4 of Mara"),
                  {"neighbour", "sheet", "pose_guide", "motion", "overlay", "labeled", "light", "turnaround", "backdrop", "style"})
        # an in-between: its start and end drawings
        mid = s.plan_inbetweens(shot_id, self.layer, 0, 12, step=6)["jobs"][0]
        self.look(mid, ("draw", "frame 6 of Mara"), {"start", "end", "overlay", "pose_guide"})
        # a head drawn over a body that has its own layer
        head = s.add_part_layer(shot_id, member["id"], "head")
        self.look(s.request_key(shot_id, head["id"], 12), ("draw", "frame 12 of Mara (head layer)"), {"part", "pose_guide"})
        # reference sheets: a design, and a composite made of other designs
        uniform = s.create_asset("outfit", "Uniform A", "navy courier uniform")
        for v in ("front", "back"):
            s.import_view(uniform["id"], v, png())
        comp = s.create_composite("Mara in Uniform A", self.mara["id"], [uniform["id"]], request_sheet=False)
        front, side = s.request_sheet(comp["id"], ["front", "side"])
        self.look(front, ("draw", "the front view of Mara in Uniform A"), {"parent"})
        s.import_view(comp["id"], "front", png())
        self.look(side, ("draw", "the side view of Mara in Uniform A"), {"hero", "parent"})
        self.look(s.request_sheet(self.mara["id"], ["side"])[0], ("draw", "the side view of Mara"), {"hero", "sibling"})
        # a background painted with a library design standing in the set, and that design drawn as its own layer
        bench = s.create_asset("furniture", "Depot bench", "weathered wooden bench")
        for v in ("front", "three_quarter"):
            s.import_view(bench["id"], v, png())
        depot = s.create_asset("environment", "Depot", "a railway depot")
        for v in ("establishing", "reverse"):
            s.import_view(depot["id"], v, png((120, 120, 140), (128, 96)))
        obj = s.add_object(shot_id, "Bench", "box", [1, 0, 0], [1.4, 0.45, 0.5], asset_id=bench["id"])
        plate = s.request_background(shot_id, environment_id=depot["id"], extend=[0, 0, 0.5, 0])
        self.look(plate, ("paint", "the background “Background”"), {"layout", "location", "block_design", "style"})
        self.look(s.request_prop(shot_id, obj["id"]), ("draw", "“Bench” as its own layer"), {"prop_design", "placement", "style"})


class ExplainTest(unittest.TestCase):
    def test_labels_become_plain_words(self):
        d = sees.describe_image("POSE GUIDE for this exact frame, camera and canvas (faint ghosts show the start and end poses)")
        self.assertEqual((d["kind"], d["name"]), ("pose_guide", "Pose guide"))
        self.assertIn("Faint ghosts", d["why"])
        d = sees.describe_image("Model sheet of Mara, Jr., three quarter bust view — exact design to follow")
        self.assertEqual((d["kind"], d["name"]), ("sheet", "Model sheet, three quarter bust view"))
        self.assertIn("Mara, Jr.", d["why"])
        d = sees.describe_image("MOTION STRIP, for reading only (never copy its panels): the mannequin over frames 3-9 through the camera")
        self.assertEqual((d["kind"], d["name"], d["reading_only"]), ("motion", "Motion strip, frames 3 to 9", True))
        d = sees.describe_image("The start drawing (frame 0) with ITS mannequin drawn over it: the same mannequin parts on the same body parts")
        self.assertEqual((d["kind"], d["name"]), ("overlay", "Start drawing (frame 0) with its mannequin"))
        d = sees.describe_image("Something the studio may add one day")
        self.assertEqual((d["kind"], d["name"]), ("other", "Something the studio may add one day"))
        self.assertTrue(sees.describe_image("")["name"])

    def test_the_prompt_is_split_without_losing_a_character(self):
        prompt = "Draw the key animation drawing of Mara.\n\nAttached images, in order:\nImage 1: A\nImage 2: B\n\nA stray paragraph."
        parts = sees.prompt_parts(prompt)
        self.assertEqual([p["title"] for p in parts], ["The job", "The pictures, numbered", None])
        self.assertEqual("\n\n".join(p["text"] for p in parts), prompt)
        self.assertEqual(sees.prompt_parts(""), [])


class StoredTwiceTest(unittest.TestCase):
    """A preview and the queue can render the same picture at the same moment: storing it from two threads is safe."""

    def test_the_same_picture_from_several_threads_at_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp)
            for _ in range(20):
                noise = io.BytesIO()   # noise does not compress: a big file, so the writes overlap
                Image.frombytes("RGB", (300, 300), os.urandom(300 * 300 * 3)).save(noise, "PNG")
                data, barrier, out = noise.getvalue(), threading.Barrier(8), []

                def put():
                    barrier.wait()
                    try:
                        out.append(store.put_blob(data))
                    except Exception as e:  # noqa: BLE001
                        out.append(e)

                threads = [threading.Thread(target=put) for _ in range(8)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
                self.assertEqual(len(set(map(str, out))), 1, out)   # one digest from every thread, no error
                self.assertTrue(store.has_blob(out[0]))


@unittest.skipUnless(NODE, "node is not installed")
class PanelCodeTest(unittest.TestCase):
    """web/js/model-sees.js reads the numbering the prompt writes (prompts.image_list) and words its own heading."""

    SCRIPT = """
const M = await import(process.env.PANEL);
const spec = JSON.parse(await new Promise((ok) => { let s = ''; process.stdin.on('data', (c) => (s += c)); process.stdin.on('end', () => ok(s)); }));
process.stdout.write(JSON.stringify({ lines: M.linesOf(spec.words, spec.count), heads: spec.heads.map((d) => M.headline(d)) }));
"""

    def run_panel(self, spec):
        env = dict(os.environ, PANEL=(JS / "model-sees.js").resolve().as_uri())
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", self.SCRIPT], input=json.dumps(spec),
                             capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr[:600])
        return json.loads(run.stdout)

    def test_image_lines_point_at_their_pictures(self):
        images = [{"label": "START drawing (frame 0) — same character, earlier"}, {"label": "POSE GUIDE for this exact frame"}]
        words = prompts.image_list(images) + "\nImage 7: no such picture\nImage 1x: not a number"
        got = self.run_panel({"words": words, "count": 2, "heads": []})["lines"]
        self.assertEqual([l["n"] for l in got], [None, 1, 2, None, None])   # the header line, two pictures, two lines that point at nothing
        self.assertEqual([l["text"] for l in got[1:3]], [i["label"] for i in images])

    def test_the_heading_says_in_plain_words_what_this_is(self):
        about = {"verb": "draw", "what": "frame 12 of Mara"}
        heads = self.run_panel({"words": "", "count": 0, "heads": [
            {"preview": True, "job": {"status": "waiting"}, "about": about},
            {"preview": False, "job": {"status": "queued"}, "about": about},
            {"preview": False, "job": {"status": "approved"}, "about": about},
            {"preview": False, "job": {"status": "review"}, "about": {"verb": "paint", "what": "the background “Sky”"}}]})["heads"]
        self.assertEqual(heads, ["Everything the image model would be given to draw frame 12 of Mara",
                                 "Everything the image model will be given to draw frame 12 of Mara",
                                 "Everything the image model was given to draw frame 12 of Mara",
                                 "Everything the image model was given to paint the background “Sky”"])


if __name__ == "__main__":
    unittest.main()
