"""The quality reel (animator/reel.py, reel_shots.py, reel_report.py) and the context strategies it compares (animator/context.py).

The strategies are measured on what the studio freezes for a drawing job: each one changes the pictures a drawing is given exactly as it
says and `full`, the default, changes nothing. The reel is built twice and must make the same documents; its bundle (the approved
library, the dialogue take and the backgrounds) goes out and comes back; a run draws a shot against the offline fake Codex and the
fake ElevenLabs; the report and the comparison are made from synthetic drawings (renders of the mannequin itself, with a fault put in
on purpose). No model turn is started and no credit spent."""

import contextlib
import copy
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from fake_elevenlabs import FakeElevenLabs  # noqa: E402

from animator import audio, cli, context, guide, lipsync, reel, reel_report, reel_shots as RS, server, shotplan  # noqa: E402
from animator.errors import Forbidden, StudioError  # noqa: E402
from animator.store import new_id  # noqa: E402

FAKE = str(Path(__file__).with_name("fake_codex.py"))
VIEWS = ("front", "side", "back", "three_quarter_bust")
DETAILS = ("expressions", "mouths", "hands")
QUIET = lambda *a, **k: None   # noqa: E731


def png(color=(180, 120, 90), size=(64, 96)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", size, color + (255,)).save(buf, "PNG")
    return buf.getvalue()


# The strategies ---------------------------------------------------------------------------------------------------------------------
class StrategyTableTest(unittest.TestCase):
    def test_the_table_names_full_lean_and_one_ablation_per_input(self):
        names = context.names()
        self.assertEqual(names[:2], ["full", "lean"])
        self.assertEqual(set(names[2:]), {"no_motion_strip", "no_turnaround", "no_anchors", "one_view", "no_detail_sheets"})
        self.assertEqual(context.DEFAULT, "full")
        full = context.get("full")
        self.assertTrue(all(full.uses(k) for k in context.INPUTS), "full gives everything: today's behaviour")
        self.assertEqual(full.views(["front", "side", "back"]), ["front", "side", "back"])
        for name, off in (("no_motion_strip", {"motion_strip"}), ("no_turnaround", {"turnaround"}), ("no_anchors", {"anchors"}),
                          ("no_detail_sheets", {"detail_sheets"}), ("one_view", set())):
            self.assertEqual(set(context.get(name).off), off, name)
        one = context.get("one_view")
        self.assertEqual(one.views(["side", "front"]), ["side"], "the first of the ranked views: the hero view always leads")
        lean = context.get("lean")
        self.assertEqual(set(lean.off), set(context.INPUTS), "lean gives the hero view, the pose guide and the endpoints, nothing optional")
        self.assertEqual(lean.views(["front", "side", "back"]), ["front"])
        for s in context.STRATEGIES.values():
            self.assertTrue(s.summary and s.describe()["name"] == s.name)

    def test_an_unknown_name_is_refused_in_words_and_an_unnamed_project_gets_everything(self):
        with self.assertRaisesRegex(StudioError, r"context is one of full, lean, .*not 'bogus'"):
            context.get("bogus")
        self.assertEqual(context.of(None).name, "full")
        self.assertEqual(context.of({}).name, "full")
        self.assertEqual(context.of({"context": "lean"}).name, "lean")
        self.assertEqual(context.of({"context": "renamed_long_ago"}).name, "full", "a drawing never fails over a setting it cannot read")

    def test_the_person_chooses_it_for_a_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(Path(tmp) / "d", start_engine=False)
            p = s.create_project("P")
            self.assertNotIn("context", p, "nothing is written until somebody chooses")
            self.assertEqual(s.update_project(p["id"], {"context": "lean"}, by="user")["context"], "lean")
            with self.assertRaises(Forbidden):
                s.update_project(p["id"], {"context": "full"}, by="claude")
            with self.assertRaisesRegex(StudioError, "context is one of"):
                s.update_project(p["id"], {"context": "nope"})
            self.assertEqual(s.project(p["id"])["context"], "lean")
            self.assertEqual(s.create_project("Q", context="one_view")["context"], "one_view")
            with self.assertRaises(Forbidden):
                s.create_project("R", "", "codex", context="lean")
            reel.close_studio(s)


# What a drawing job is given under each strategy -------------------------------------------------------------------------------------
KINDS = {
    "ends": lambda l: l.startswith(("START drawing", "END drawing")),
    "neighbour": lambda l: l.startswith("Approved drawing of this character at frame"),
    "anchor": lambda l: l.startswith("ANCHOR"),
    "sheet": lambda l: l.startswith("Model sheet of"),
    "expressions": lambda l: l.startswith("EXPRESSION SHEET"),
    "mouths": lambda l: l.startswith("MOUTH SHAPES"),
    "guide": lambda l: l.startswith("POSE GUIDE"),
    "held": lambda l: l.startswith("Design of the held"),
    "strip": lambda l: l.startswith("MOTION STRIP"),
    "overlay": lambda l: " with ITS mannequin drawn over it" in l,
    "labeled": lambda l: l.startswith("LABELED copy"),
    "turnaround": lambda l: l.startswith("The SAME POSE from three more angles"),
    "backdrop": lambda l: l.startswith("The background behind the character"),
    "head": lambda l: l.startswith("The character's head drawing"),
    "crop": lambda l: l.startswith("EDIT CROP of"),
    "mask": lambda l: l.startswith("MASK of the edit"),
}


def seen(frozen: dict) -> dict:
    """{kind: how many pictures of that kind} of a frozen job, from the labels it wrote."""
    labels = [im["label"] for im in frozen["images"]]
    return {k: n for k, n in ((k, sum(1 for l in labels if f(l))) for k, f in KINDS.items()) if n}


class FreezeCase(unittest.TestCase):
    """Mara with every sheet, a one-second shot in which she holds a mug, smiles and speaks, key drawings at 0 and 16 and an
    in-between at 8: the in-between at 12 is drawn between a drawing that is itself an in-between and a key, the case that gets
    the most pictures. The queue is paused: nothing is ever drawn."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.s = s = server.build(Path(cls.tmp.name) / "d", start_engine=False)
        s.update_settings({"codex_command": FAKE, "queue_paused": True, "require_previs": False})
        mara = s.create_asset("character", "Mara", "courier with a green scarf")
        for v in VIEWS + DETAILS:
            s.import_view(mara["id"], v, png())
        mug = s.create_asset("prop", "Mug", "a red mug")
        s.import_view(mug["id"], "front", png((200, 40, 30)))
        cls.project = s.create_project("Pilot", width=320, height=180)
        shot = s.create_shot(cls.project["id"], "Talk", "Mara lifts a mug and talks", seconds=1)
        cls.shot_id = shot["id"]
        cast = s.add_cast(shot["id"], mara["id"])
        cls.layer = cast["layer_id"]
        s.apply_preset(shot["id"], cast["id"], 16, "wave_right", expression="smiling")
        block = s.add_object(shot["id"], "Mug", "cylinder", pos=[0.3, 1.0, 0.1], size=[0.09, 0.1, 0.09], asset_id=mug["id"])
        s.update_object(shot["id"], block["id"], {"holds": [{"cast_id": cast["id"], "joint": "r_wrist", "from": 0, "to": None}]})
        bg = next(l for l in s.shot(shot["id"])["layers"] if l["kind"] == "background")
        s.update_layer(shot["id"], bg["id"], {"blob": s.store.put_blob(png((120, 160, 200), (64, 36)))})
        s.add_cue(shot["id"], "dialog", "Hello there", start=0, cast_id=cast["id"])
        doc = s.store.get("shots", shot["id"])
        doc["audio"][0]["take"] = {"job": None, "blob": "0" * 64, "ext": "mp3", "seconds": 1.0, "text": "Hello there", "direction": ""}
        doc["audio"][0]["lipsync"] = {"fps": 24, "frames": ["wide"] * 24, "estimated": False}
        s.store.put("shots", doc)
        cls.draw(0, "key")
        cls.draw(16, "key")
        cls.draw(8, "inbetween")
        cls.jobs = {j["frame"]: j["id"] for j in (s._get("jobs", i) for i in s.plan_inbetweens(shot["id"], cls.layer, 0, 16)["jobs"])}
        cls.mara = mara

    @classmethod
    def draw(cls, f, origin, layer=None, shot_id=None):
        s = cls.s
        shot = s.shot(shot_id or cls.shot_id)
        d = s._new_drawing(shot, s._layer(shot, layer or cls.layer), f, origin)
        d.update({"blob": s.store.put_blob(png((90 + f, 90, 120))), "status": "approved"})
        s.store.put("drawings", d)
        return d

    @classmethod
    def tearDownClass(cls):
        reel.close_studio(cls.s)
        cls.tmp.cleanup()

    def choose(self, name):
        if name is None:
            doc = self.s.store.get("projects", self.project["id"])
            doc.pop("context", None)
            self.s.store.put("projects", doc)
        else:
            self.s.update_project(self.project["id"], {"context": name}, by="user")

    memo = {}

    def freeze(self, name, frame=12):
        """What the in-between at `frame` is frozen with under a strategy (worked out once: a freeze renders a dozen pictures)."""
        if (name, frame) not in self.memo:
            self.choose(name)
            self.memo[(name, frame)] = self.s.freeze(copy.deepcopy(self.s._get("jobs", self.jobs[frame])))
        return copy.deepcopy(self.memo[(name, frame)])

    def test_full_is_what_there_always_was(self):
        plain = self.freeze(None)
        full = self.freeze("full")
        self.assertEqual(plain["context"], "full", "a project that names nothing is drawn with everything, and the job says so")
        self.assertEqual(full["context"], "full")
        self.assertEqual([(i["blob"], i["label"]) for i in plain["images"]], [(i["blob"], i["label"]) for i in full["images"]])
        self.assertEqual(plain["prompt"], full["prompt"])
        got = seen(full)
        for kind in ("ends", "anchor", "sheet", "expressions", "mouths", "guide", "held", "strip", "overlay", "labeled", "turnaround",
                     "backdrop"):
            self.assertIn(kind, got, f"the in-between at frame 12 is given a {kind} picture")
        self.assertEqual(got["sheet"], 3, "a drawing with anchors has one sheet view fewer: the anchors took its place")
        self.assertEqual(got["ends"], 2)
        self.assertEqual(got["overlay"], 2)

    def test_each_ablation_takes_away_what_it_names_and_nothing_else(self):
        full = self.freeze("full")
        pictures = [(i["blob"], i["label"]) for i in full["images"]]
        base = seen(full)
        for name, gone in (("no_motion_strip", {"strip"}), ("no_turnaround", {"turnaround"}), ("no_anchors", {"anchor"}),
                           ("no_detail_sheets", {"expressions", "mouths"})):
            with self.subTest(name):
                got = self.freeze(name)
                self.assertEqual(got["context"], name, "the strategy is recorded in the frozen job")
                want = {k: n for k, n in base.items() if k not in gone}
                if name == "no_anchors":
                    want["sheet"] = 4   # the sheet view the anchors made room for comes back
                self.assertEqual(seen(got), want)
                kept = [p for p in ((i["blob"], i["label"]) for i in got["images"]) if p not in pictures]
                self.assertEqual([k for k in kept if not KINDS["sheet"](k[1])], [], "no picture that full does not give")
        one = self.freeze("one_view")
        self.assertEqual(seen(one), {**base, "sheet": 1})
        front = next(i for i in one["images"] if KINDS["sheet"](i["label"]))
        self.assertIn("front view", front["label"], "the hero view stays")

    def test_lean_is_the_hero_view_the_pose_guide_and_the_endpoints(self):
        lean = self.freeze("lean")
        self.assertEqual(lean["context"], "lean")
        self.assertEqual(seen(lean), {"ends": 2, "sheet": 1, "guide": 1})
        self.assertLess(len(lean["images"]), len(self.freeze("full")["images"]) // 2)
        self.assertIn("front view", [i["label"] for i in lean["images"] if KINDS["sheet"](i["label"])][0])

    def test_a_key_keeps_its_neighbours_under_lean(self):
        s = self.s
        job = s.request_key(self.shot_id, self.layer, 4)
        self.choose("lean")
        got = seen(s.freeze(copy.deepcopy(job)))
        self.assertEqual(got, {"neighbour": 2, "sheet": 1, "guide": 1})
        self.choose("full")
        self.assertGreater(len(seen(s.freeze(copy.deepcopy(job)))), 4)

    def test_a_mouth_drawing_is_cut_from_its_head_drawing_and_follows_the_strategy(self):
        s = self.s
        shot = s.create_shot(self.project["id"], "Close", "Mara talks in close-up", seconds=1)
        cast = s.add_cast(shot["id"], self.mara["id"])
        head = s.add_part_layer(shot["id"], cast["id"], "head")
        mouth = s.add_part_layer(shot["id"], cast["id"], "mouth")
        s.add_cue(shot["id"], "dialog", "Hello there", start=0, cast_id=cast["id"])
        doc = s.store.get("shots", shot["id"])
        doc["audio"][0]["take"] = {"job": None, "blob": "0" * 64, "ext": "mp3", "seconds": 1.0, "text": "Hello there", "direction": ""}
        doc["audio"][0]["lipsync"] = {"fps": 24, "frames": ["wide"] * 24, "estimated": False}
        s.store.put("shots", doc)
        window, size = s.cel_window(s.shot(shot["id"]), s.shot(shot["id"])["cast"][0], 0, part="head")   # the head drawing, as large as a real one
        d = self.draw(0, "key", head["id"], shot["id"])
        d.update({"blob": s.store.put_blob(png((90, 90, 120), tuple(size))), "placement": list(window)})
        s.store.put("drawings", d)
        job = s.request_key(shot["id"], mouth["id"], 4)
        results = {}
        for name in ("full", "no_detail_sheets", "one_view", "lean"):
            self.choose(name)
            frozen = s.freeze(copy.deepcopy(job))
            self.assertEqual(frozen["context"], name)
            results[name] = seen(frozen)
        self.assertEqual(results["full"], {"crop": 1, "mask": 1, "mouths": 1})
        self.assertEqual(results["no_detail_sheets"], {"crop": 1, "mask": 1})
        self.assertEqual(results["one_view"], {"crop": 1, "mask": 1, "mouths": 1}, "(the model sheet is not given to a mouth: the drawing's own features are the truth)")
        self.assertEqual(results["lean"], {"crop": 1, "mask": 1},
                         "the head drawing's own picture and the mark its words name are not optional")
        self.choose("full")


# Building the reel -------------------------------------------------------------------------------------------------------------------
class BuildTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.s = server.build(Path(cls.tmp.name) / "a", start_engine=False)
        cls.project = reel.build(cls.s)

    @classmethod
    def tearDownClass(cls):
        reel.close_studio(cls.s)
        cls.tmp.cleanup()

    def shot(self, key):
        return self.s.shot(self.project["reel"]["shots"][key])

    def test_it_is_two_characters_a_place_a_mug_and_six_shots_of_four_seconds(self):
        s, p = self.s, self.project
        self.assertEqual((p["width"], p["height"], p["fps"]), (1280, 720, 24))
        self.assertEqual([x["name"] for x in s.list_assets("character")], ["Mara", "Otis"])
        self.assertEqual([x["name"] for x in s.list_assets("environment")], ["Courtyard"])
        self.assertEqual([x["name"] for x in s.list_assets("prop")], ["Mug"])
        self.assertEqual(list(p["reel"]["shots"]), ["dialogue", "walk", "turn", "mug", "jump", "pillar"])
        self.assertEqual([s.shot(i)["name"] for i in p["shots"]], [x["name"] for x in RS.SHOTS], "in the order of the reel")
        for key, sid in p["reel"]["shots"].items():
            shot = s.shot(sid)
            self.assertEqual((shot["duration"], shot["fps"]), (96, 24), key)
            self.assertEqual(shot["environment_id"], p["reel"]["roles"]["courtyard"])
            plan = shot["plan"]
            self.assertTrue(plan["purpose"] and plan["beats"] and plan["key_poses"] and len(plan["acceptance"]) >= 5, key)
            kinds = {c["kind"] for c in plan["acceptance"]}
            self.assertEqual(kinds, {"measured", "judged"}, "the studio measures some of it and the person ticks the rest")
            self.assertIn("sequence", {c["check"]["type"] for c in plan["acceptance"] if c["kind"] == "measured"})
            self.assertEqual(shot["reel"]["key"], key)
        self.assertEqual(sum(1 for _ in s.list_assets()), 5)

    def test_the_characters_are_drawn_in_their_clothes_not_as_a_neutral_base_body(self):
        from animator import prompts
        for a in self.s.list_assets("character"):
            self.assertEqual(a["base"], "dressed", a["name"])
            text = prompts.reference_view(a, "front", [], [])
            self.assertIn("complete costume", text, a["name"])
            self.assertNotIn("plain, neutral gray base layer", text, a["name"])
        self.assertNotIn("base", self.s.list_assets("prop")[0], "only a character has one")

    def test_the_timing_leaves_no_drawing_held_past_what_the_sequence_review_flags(self):
        """A complete run must not be flagged for its own timing: with the keys and the planner's in-betweens (the reel's fill), no held
        drawing is further from the rig than the review's own limit for a hold."""
        from animator import qa, sequence
        self.assertLess(RS.FILL["bound"], sequence.HOLD_POSE)
        s, seen = self.s, 0
        for key, sid in self.project["reel"]["shots"].items():
            shot = s.shot(sid)
            meta = s.store.get("shots", sid)["reel"]
            for role, parts in meta["keys"].items():
                for part, frames in parts.items():
                    layer = s._layer(shot, meta["layers"][role][part])
                    member = s._cast(shot, layer["cast_id"])
                    own = {**RS.FILL, **((meta.get("fill") or {}).get(part) or {})}
                    drawn = sorted(set(frames) | set(qa.needed_frames(s.store, shot, layer, member, own["bound"], extra=frames, every=own["every"])))
                    rig, worst = qa._Rig(shot, member), 0.0
                    for f in range(int(shot["duration"])):
                        shown = [d for d in drawn if d <= f]
                        if shown and shown[-1] != f:
                            worst = max(worst, qa.pose_error(rig, shot, layer, member, shown[-1], f) or 0.0)
                    self.assertLess(worst, sequence.HOLD_POSE, (key, part, round(worst, 3)))
                    seen += 1
        self.assertGreaterEqual(seen, 7, "every figure layer of every shot was looked at")

    def test_the_shots_are_the_hard_cases(self):
        d = self.shot("dialogue")
        member = d["cast"][0]
        self.assertEqual(sorted(l["part"] for l in d["layers"] if l.get("cast_id") == member["id"]), ["body", "eyes", "head", "mouth"])
        self.assertEqual(member["blinks"], [22, 70])
        cue = d["audio"][0]
        self.assertEqual((cue["kind"], cue["text"], cue["cast_id"]), ("dialog", RS.LINE, member["id"]))
        walk = self.shot("walk")
        self.assertGreaterEqual(len(walk["plan"]["contacts"]), 6, "every planted stretch of both feet is a contact")
        self.assertEqual(walk["plan"]["contacts"], sorted(walk["plan"]["contacts"], key=lambda c: (c["start"], c["part"])))
        turn = self.shot("turn")
        yaws = [round(k["joints"]["head"][1] + k["joints"]["neck"][1]) for k in turn["cast"][0]["keys"]]
        self.assertEqual((yaws[0], yaws[-1]), (-42, 42), "three-quarters to the viewer's left, then to the right")
        mug = self.shot("mug")
        block = next(o for o in mug["objects"] if o["name"] == "Mug")
        self.assertEqual(block["asset_id"], self.project["reel"]["roles"]["mug"])
        self.assertEqual((block["holds"][0]["from"], block["holds"][0]["to"]), (36, None), "taken in a hand at frame 36")
        layer = next(l for l in mug["layers"] if l.get("object_id") == block["id"])
        self.assertEqual(layer["transform"]["keys"]["opacity"][-1]["f"], 36, "the counter's mug goes when it is taken")
        jump = self.shot("jump")
        heights = [k["root"]["pos"][1] for k in jump["cast"][0]["keys"]]
        self.assertLess(min(heights), -0.2, "a crouch before and after")
        self.assertGreater(max(heights), 0.7, "and an arc between")
        pillar = self.shot("pillar")
        self.assertTrue(pillar["depth_sort"])
        self.assertEqual([k["f"] for k in pillar["camera3d"]["keys"]], [0, 95], "the camera moves across the whole shot")
        block = next(o for o in pillar["objects"] if o["name"] == "Pillar")
        self.assertTrue(any(l.get("object_id") == block["id"] for l in pillar["layers"]), "the pillar has a layer of its own")
        self.assertEqual(self.project["reel"]["roles"]["pillar"], block["asset_id"])

    def test_what_the_studio_can_measure_before_a_picture_exists_already_holds(self):
        """The staging is right by its own plan: direction, planted feet, framing and length pass; what needs drawings does not yet."""
        for key, sid in self.project["reel"]["shots"].items():
            answer = self.s.acceptance(sid)
            for c, item in zip(answer["criteria"], self.s.shot(sid)["plan"]["acceptance"]):
                kind = (item.get("check") or {}).get("type")
                if kind in ("direction", "contacts", "framing", "duration"):
                    self.assertEqual(c["status"], "pass", f"{key}: {c['text']}: {c['why']}")
                elif kind == "coverage":
                    self.assertEqual(c["status"], "fail", f"{key}: nothing is drawn")
                elif kind == "sequence":
                    self.assertEqual(c["status"], "unknown", "a plain studio cannot measure it; the reel's own process can")
                else:
                    self.assertEqual(c["status"], "open", "judged: the person's")
            self.assertFalse(answer["done"])

    def test_building_twice_makes_the_same_documents(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = server.build(Path(tmp) / "b", start_engine=False)
            other = reel.build(b)
            self.assertEqual(reel.snapshot(self.s.store), reel.snapshot(b.store))
            self.assertEqual(other["reel"]["fingerprint"], self.project["reel"]["fingerprint"])
            self.assertEqual(other["id"], self.project["id"])
            self.assertEqual(self.project["reel"]["fingerprint"], reel.fingerprint(self.s.store))
            reel.close_studio(b)

    def test_a_shot_built_alone_is_the_shot_built_in_the_reel(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = server.build(Path(tmp) / "c", start_engine=False)
            alone = reel.build(b, shots="walk")
            self.assertEqual(list(alone["reel"]["shots"]), ["walk"])
            self.assertEqual(sorted(a["name"] for a in b.list_assets()), ["Courtyard", "Otis"], "only what the shot uses")
            mine = {k: v for k, v in b.store.get("shots", alone["reel"]["shots"]["walk"]).items() if k not in ("created", "updated")}
            full = {k: v for k, v in self.s.store.get("shots", self.project["reel"]["shots"]["walk"]).items() if k not in ("created", "updated")}
            self.assertEqual(mine, full, "ids are made per shot, so a subset leaves them alone")
            reel.close_studio(b)

    def test_a_directory_holds_one_reel(self):
        with self.assertRaisesRegex(reel.ReelError, "already holds a reel"):
            reel.build(self.s)

    def test_shots_are_named_by_number_or_key(self):
        self.assertEqual([s["key"] for s in reel.pick_shots("walk,5")], ["walk", "jump"])
        self.assertEqual([s["key"] for s in reel.pick_shots("6;1")], ["dialogue", "pillar"], "always in the reel's order")
        self.assertEqual(len(reel.pick_shots(None)), 6)
        for bad in ("7", "swim", " , "):
            with self.assertRaises(reel.ReelError):
                reel.pick_shots(bad)


# Offline services a run is pointed at ----------------------------------------------------------------------------------------------------------
class Fakes:
    """The fake ElevenLabs (through the real proxy, run on this machine) and the settings that point a run at it and at the fake Codex."""

    def __init__(self, tmp: Path):
        self.eleven = FakeElevenLabs().start()
        keys = Path(tmp) / "keys.env"
        keys.write_text(f"export ELEVENLABS_API_KEY={self.eleven.key}\n")
        self.settings = {"codex_command": FAKE, "elevenlabs_host": "local", "elevenlabs_keyfile": str(keys),
                         "elevenlabs_url": self.eleven.url, "min_free_memory_mb": 0}

    def stop(self):
        self.eleven.stop()


def frames_of(path) -> int:
    out = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries", "stream=nb_read_frames",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True).stdout.strip()
    return int(out)


# The first bundle, and what a bundle does ---------------------------------------------------------------------------------------------------------
class BundleTest(unittest.TestCase):
    """The way to the first bundle (draw the library once, save it) and what the bundle then fixes: the designs, the voice, the line
    and the sets of every later build and run. The pictures come from the fake Codex, the voice from the fake ElevenLabs."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        free = mock.patch.object(reel, "free_gb", return_value=100.0)   # the disk guard has its own tests: these runs are tiny
        free.start()
        cls.addClassCleanup(free.stop)
        cls.fakes = Fakes(cls.tmp)
        cls.got = reel.run(cls.tmp / "first", "full", workers=2, shots="dialogue,walk", sheets_only=True, settings=cls.fakes.settings,
                           allow_tmpfs=True, poll=0.2, log=QUIET)
        cls.first = reel.open_studio(cls.tmp / "first")
        cls.project = reel.find(cls.first)
        walk = cls.first.store.get("shots", cls.project["reel"]["shots"]["walk"])
        bg = next(l for l in walk["layers"] if l["kind"] == "background")
        bg.update({"blob": cls.first.store.put_blob(png((120, 160, 200), (64, 36))), "placement": [0, 0, 1280, 720]})   # a background the run did not draw
        cls.first.store.put("shots", walk)
        cls.dir = cls.tmp / "bundle"
        cls.saved = reel.save_bundle(cls.first, cls.dir, QUIET)
        cls.bundle = reel.load_bundle(cls.dir)

    @classmethod
    def tearDownClass(cls):
        reel.close_studio(cls.first)
        cls.fakes.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_the_library_is_drawn_once_with_a_voice_and_a_take(self):
        self.assertEqual(self.got["sheets"], {"mara": {"name": "Mara", "approved": 7, "of": 7}, "otis": {"name": "Otis", "approved": 4, "of": 4},
                                              "courtyard": {"name": "Courtyard", "approved": 2, "of": 2}})
        self.assertEqual(self.first.store.list("drawings"), [], "a run that stops at the library plans no drawing")
        mara = self.first.asset(self.project["reel"]["roles"]["mara"])
        self.assertEqual(mara["voice"]["voice_id"], "voiceBella0000000001", "the first female voice of the account")
        shot = self.first.store.get("shots", self.project["reel"]["shots"]["dialogue"])
        cue = shot["audio"][0]
        self.assertTrue(cue["take"] and cue["lipsync"]["frames"], "the take is approved and its lips synced")
        self.assertEqual(self.first.engine.running, {})

    def test_the_bundle_holds_the_approved_library_the_take_and_the_sets(self):
        b, saved = self.bundle, self.saved
        self.assertEqual(sorted(b.assets), ["courtyard", "mara", "otis"])
        self.assertEqual(saved["missing"], {})
        self.assertTrue(saved["dialogue"] and saved["plates"] == ["walk"])
        mara = b.assets["mara"]
        self.assertEqual(sorted(mara["views"]), sorted(VIEWS + DETAILS))
        for name, view in mara["views"].items():
            self.assertTrue(view["approved"]["blob"] and view["history"] == [], name)
            self.assertEqual(len(b.picture(view["approved"]["blob"])) > 100, True)
        self.assertEqual(b.dialogue["text"], RS.LINE)
        self.assertTrue(b.sound(b.dialogue["audio"], b.dialogue["ext"]))
        self.assertEqual(b.fingerprint, saved["fingerprint"])
        self.assertEqual(len(b.plates["walk"]["layers"]), 1)

    def test_a_build_from_it_has_the_same_designs_voice_line_and_sets_every_time(self):
        snaps = []
        for name in ("one", "two"):
            s = reel.open_studio(self.tmp / name)
            project = reel.build(s, self.bundle, shots="dialogue,walk")
            snaps.append(reel.snapshot(s.store))
            self.assertEqual(project["reel"]["bundle"], self.bundle.fingerprint)
            mara = s.asset(project["reel"]["roles"]["mara"])
            self.assertEqual(mara["id"], self.bundle.assets["mara"]["id"], "the designs keep their ids")
            self.assertEqual({v: x["approved"]["blob"] for v, x in mara["views"].items()},
                             {v: x["approved"]["blob"] for v, x in self.bundle.assets["mara"]["views"].items()})
            self.assertTrue(all(s.store.has_blob(x["approved"]["blob"]) for x in mara["views"].values()))
            self.assertEqual(mara["voice"], self.bundle.assets["mara"]["voice"])
            cue = s.shot(project["reel"]["shots"]["dialogue"])["audio"][0]
            d = self.bundle.dialogue
            self.assertEqual((cue["take"]["blob"], cue["take"]["seconds"], cue["lipsync"]), (d["audio"], d["take"]["seconds"], d["lipsync"]))
            self.assertTrue(s.store.has_blob(cue["take"]["blob"], cue["take"]["ext"]))
            self.assertFalse(audio.is_stale(cue))
            self.assertEqual(audio.mouth_at(s.shot(project["reel"]["shots"]["dialogue"]), cue["cast_id"], 30) in lipsync.SHAPES, True)
            walk = s.shot(project["reel"]["shots"]["walk"])
            bgs = [l for l in walk["layers"] if l["kind"] == "background"]
            self.assertEqual([(l["blob"], l["placement"]) for l in bgs], [(self.bundle.plates["walk"]["layers"][0]["blob"], [0, 0, 1280, 720])])
            reel.close_studio(s)
        self.assertEqual(snaps[0], snaps[1])

    def test_a_bundle_is_never_overwritten_and_a_damaged_or_foreign_one_is_refused(self):
        with self.assertRaisesRegex(reel.ReelError, "never overwritten"):
            reel.save_bundle(self.first, self.dir, QUIET)
        with self.assertRaisesRegex(reel.ReelError, "not a reel bundle"):
            reel.load_bundle(self.tmp)
        copy_dir = self.tmp / "damaged"
        shutil.copytree(self.dir, copy_dir)
        victim = next((copy_dir / "blobs").rglob("*.png"))
        victim.write_bytes(victim.read_bytes()[:-8] + b"tampered")
        s = reel.open_studio(self.tmp / "dmg")
        with self.assertRaisesRegex(reel.ReelError, "damaged"):
            reel.build(s, reel.load_bundle(copy_dir), shots="dialogue,walk")
        reel.close_studio(s)
        odd = self.tmp / "odd"
        shutil.copytree(self.dir, odd)
        doc = json.loads((odd / "bundle.json").read_text())
        doc["bundle"] = 2
        (odd / "bundle.json").write_text(json.dumps(doc))
        with self.assertRaisesRegex(reel.ReelError, "another version"):
            reel.load_bundle(odd)

    def test_another_line_or_another_staging_does_not_slip_through(self):
        s = reel.open_studio(self.tmp / "line")
        with mock.patch.object(RS, "LINE", "Another line entirely."):
            with self.assertRaisesRegex(reel.ReelError, "make a new bundle"):
                reel.build(s, self.bundle, shots="dialogue")
        reel.close_studio(s)
        moved = self.tmp / "moved"
        shutil.copytree(self.dir, moved)
        doc = json.loads((moved / "bundle.json").read_text())
        doc["plates"]["walk"]["staging"]["cameras"] = "somewhere else"
        (moved / "bundle.json").write_text(json.dumps(doc))
        t = reel.open_studio(self.tmp / "moved_data")
        said = []
        project = reel.build(t, reel.load_bundle(moved), shots="walk", log=said.append)
        walk = t.shot(project["reel"]["shots"]["walk"])
        self.assertFalse(any(l.get("blob") for l in walk["layers"] if l["kind"] == "background"), "a background of another camera is not used")
        self.assertTrue(any("painted again" in line for line in said), said)
        reel.close_studio(t)

    def test_a_run_from_the_bundle_draws_no_sheets_and_gives_every_drawing_the_same_designs(self):
        out = self.tmp / "lean"
        r = reel.run(out, "lean", bundle=self.dir, workers=2, shots="walk", fill={"bound": 0.5, "every": 40}, settings=self.fakes.settings,
                     allow_tmpfs=True, poll=0.2, log=QUIET)
        s = reel.open_studio(out)
        jobs = s.store.list("jobs")
        self.assertEqual({j["type"] for j in jobs}, {"key", "inbetween"}, "no sheet and no background: the bundle gave both")
        self.assertTrue(jobs and all(j["status"] == "approved" for j in jobs))
        front = self.bundle.assets["otis"]["views"]["front"]["approved"]["blob"]
        for j in jobs:
            self.assertEqual(j["frozen"]["context"], "lean")
            blobs = [im["blob"] for im in j["frozen"]["images"]]
            self.assertIn(front, blobs, "the same hero view in every drawing, in every run")
            self.assertLessEqual(len(blobs), 4)
        self.assertEqual((r["strategy"]["name"], r["build"]["bundle"], r["run"]["video"], r["run"]["why"]), ("lean", self.bundle.fingerprint, "reel.mp4", "finished"))
        self.assertEqual(frames_of(out / "reel.mp4"), 96)
        self.assertEqual(reel_report.load(out)["totals"]["drawings"]["approved"], r["totals"]["drawings"]["approved"])
        self.assertEqual(r["totals"]["failed"], 0)
        self.assertEqual(s.project(reel.find(s)["id"])["context"], "lean")
        with self.assertRaisesRegex(reel.ReelError, "one strategy's run"):
            reel.run(out, "full", shots="walk", settings=self.fakes.settings, allow_tmpfs=True, log=QUIET)
        reel.close_studio(s)


# The report and the comparison, on synthetic results ------------------------------------------------------------------------------------------------
def swap_rb(rgb):
    return rgb[..., [2, 1, 0]]


class ReportTest(unittest.TestCase):
    """A reel of one shot (the planted walk) whose drawings are renders of the mannequin itself, so that a clean run follows the rig
    to the pixel; then a fault is put in on purpose. The report must find it, count it by kind and severity, fail the plan's sequence
    criterion and say in plain words that the numbers cannot judge acting; the comparison must put two runs side by side."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.s = s = server.build(cls.tmp / "run", start_engine=False)
        cls.project = reel.build(s, shots="walk")
        cls.shot_id = cls.project["reel"]["shots"]["walk"]
        meta = s.store.get("shots", cls.shot_id)["reel"]
        cls.cast_id, cls.layer_id = meta["cast"]["otis"], meta["layers"]["otis"]["whole"]
        cls.drawings = {}
        for f in range(96):
            image, window = cls.mannequin(f)
            cls.drawings[f] = cls.draw(f, image, window)
        front, _window = cls.mannequin(0)
        buf = io.BytesIO()
        front.save(buf, "PNG")
        for v in VIEWS:   # the sheets are the figure drawn the way it is drawn, so the drawings agree with them in colour
            s.import_view(cls.project["reel"]["roles"]["otis"], v, buf.getvalue())
        T = 1_000_000.0
        for i, f in enumerate(range(0, 96, 8)):   # twelve approved key drawings, each the work of one worker for 30 seconds
            s.store.put("jobs", {"id": new_id("job"), "type": "key", "status": "approved", "shot_id": cls.shot_id, "layer_id": cls.layer_id,
                                 "drawing_id": cls.drawings[f]["id"], "frame": f, "title": f"Otis key f{f}", "created": T + i * 10, "attempt": 1,
                                 "frozen": {"images": [{"blob": "0" * 64, "label": "x"}] * 5, "context": "lean"}, "request": {},
                                 "events": [{"ts": T + i * 10, "status": "waiting"}, {"ts": T + i * 10 + 1, "status": "running"},
                                            {"ts": T + i * 10 + 31, "status": "review"}, {"ts": T + i * 10 + 32, "status": "approved"}]})
        cls.info = {"started": T, "finished": T + 600, "workers": 2, "remote": None, "why": "finished", "retries": 0, "video": None, "shots": ["walk"]}
        cls.good = cls.tmp / "good"
        cls.good.mkdir()
        cls.report = reel_report.write(s, cls.good, cls.info, QUIET)

    @classmethod
    def tearDownClass(cls):
        reel.close_studio(cls.s)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def mannequin(cls, f, recolor=None):
        """(RGBA picture, window [x, y, w, h] in frame pixels) of the mannequin at frame f, as a drawing of it cut to the figure."""
        shot = cls.s.shot(cls.shot_id)
        W, H = shot["width"], shot["height"]
        img = guide.render_mannequins(shot, f, (W, H), [cls.cast_id])
        bb = img.getchannel("A").getbbox()
        if recolor:
            a = np.asarray(img).copy()
            a[..., :3] = recolor(a[..., :3])
            img = Image.fromarray(a, "RGBA")
        box = (max(0, bb[0] - 4), max(0, bb[1] - 4), min(W, bb[2] + 4), min(H, bb[3] + 4))
        return img.crop(box), [box[0], box[1], box[2] - box[0], box[3] - box[1]]

    @classmethod
    def draw(cls, f, image, window):
        doc = {"id": new_id("drw"), "shot_id": cls.shot_id, "layer_id": cls.layer_id, "frame": f, "status": "approved", "origin": "key",
               "level": 0, "blob": cls.s.store.put_blob_image(image), "job_id": None, "approved_job": None, "history": [], "placement": window}
        cls.s.store.put("drawings", doc)
        return doc

    def test_a_clean_run_reports_what_was_drawn_and_what_passes(self):
        r, shot = self.report, self.report["shots"][0]
        self.assertEqual((r["strategy"]["name"], r["run"]["wall_s"], r["run"]["workers"], r["run"]["why"]), ("full", 600.0, 2, "finished"))
        self.assertEqual(shot["drawings"], {"approved": 96, "reused": 0, "planned": 96, "undrawn": 0})
        self.assertEqual((shot["jobs"]["approved"], shot["jobs"]["failed"], shot["jobs"]["context"], shot["jobs"]["images"]["mean"]), (12, 0, ["lean"], 5.0))
        self.assertEqual(shot["jobs"]["machine_s"], 30.0)
        self.assertEqual(shot["jobs"]["wall_s"], 141.0)
        self.assertEqual(shot["sequence"]["flags"]["high"] + shot["sequence"]["flags"]["medium"], 0, shot["sequence"]["items"])
        statuses = [c["status"] for c in shot["acceptance"]["criteria"]]
        self.assertEqual(statuses, ["pass"] * 6 + ["open"], [c["why"] for c in shot["acceptance"]["criteria"]])
        self.assertFalse(shot["acceptance"]["done"], "the person's judgement is still to come")
        self.assertGreater(shot["pose"]["median"], 0.7, "the drawings are renders of the guide's own mannequin")
        self.assertLess(shot["design"]["mean"], 5.0, "and its own colours")
        self.assertEqual(r["totals"]["criteria"], {"pass": 6, "fail": 0, "unknown": 0, "open": 1})
        self.assertIs(shotplan.CHECKS["sequence"], shotplan.check_sequence, "the reel measures it only while it measures: nothing leaks out")
        self.assertEqual(r["library"]["otis"], {"name": "Otis", "approved": 4, "of": 4})
        stored = json.loads((self.good / "report.json").read_text())
        self.assertEqual(stored["totals"], json.loads(json.dumps(r["totals"])))
        text = (self.good / "report.md").read_text()
        self.assertIn(reel_report.LIMITS, text)
        self.assertIn("cannot judge acting", text)
        self.assertIn("The person's eyes decide", text)
        self.assertIn("Planted walk", text)
        self.assertIn("**pass**", text)

    def test_a_fault_is_found_counted_by_kind_and_fails_the_sequence_criterion(self):
        s = self.s
        doc = dict(self.drawings[40])
        image, window = self.mannequin(40, swap_rb)
        s.store.put("drawings", {**doc, "blob": s.store.put_blob_image(image)})   # frame 40 is drawn in the wrong colours
        try:
            s.update_project(self.project["id"], {"context": "no_turnaround"}, by="user")
            bad = self.tmp / "bad"
            bad.mkdir()
            r = reel_report.write(s, bad, self.info, QUIET)
        finally:
            s.store.put("drawings", doc)
            s.update_project(self.project["id"], {"context": "full"}, by="user")
        shot = r["shots"][0]
        self.assertEqual(r["strategy"]["name"], "no_turnaround")
        self.assertEqual(shot["sequence"]["flags"]["high"], 2, "one cause, found twice: a colour flicker and colours the sheet does not have")
        self.assertEqual({k: v["high"] for k, v in r["totals"]["by_kind"].items()}, {"design": 1, "palette": 1})
        self.assertEqual({(i["kind"], i["severity"]) for i in shot["sequence"]["items"]}, {("palette", "high"), ("design", "high")})
        self.assertTrue(all(i["frames"][0] <= 40 <= i["frames"][1] for i in shot["sequence"]["items"]))
        self.assertEqual(shot["design"]["flagged"], 1)
        self.assertGreater(shot["design"]["max"], 20, "the blue legs are far from every colour of the sheet")
        sequence = next(c for c in shot["acceptance"]["criteria"] if c["text"].startswith("The drawn feet stay planted"))
        self.assertEqual(sequence["status"], "fail")
        self.assertIn("high", sequence["why"])
        self.assertEqual(r["totals"]["criteria"]["fail"], 1)
        text = (bad / "report.md").read_text()
        self.assertIn("colour flicker", text)
        self.assertIn("FAIL", text)

    def test_a_shot_with_nothing_drawn_says_so_and_a_failed_run_counts_its_failures(self):
        s = reel.open_studio(self.tmp / "empty")
        project = reel.build(s, shots="walk")
        sid = project["reel"]["shots"]["walk"]
        layer = s.store.get("shots", sid)["reel"]["layers"]["otis"]["whole"]
        s.request_key(sid, layer, 10)
        job = s.store.list("jobs")[0]
        s.set_job(job, "failed", "codex-1", "Failed: it", error="fake failure")
        out = self.tmp / "empty_report"
        out.mkdir()
        r = reel_report.write(s, out, {"why": "interrupted"}, QUIET)
        self.assertEqual((r["totals"]["failed"], r["totals"]["drawings"]["approved"], r["totals"]["drawings"]["undrawn"]), (1, 0, 1))
        self.assertEqual(r["totals"]["jobs"], {"key": {"failed": 1}})
        statuses = {c["text"][:20]: c["status"] for c in r["shots"][0]["acceptance"]["criteria"]}
        self.assertEqual(statuses["Every frame shows an"], "fail")
        self.assertIn("never drawn", (out / "report.md").read_text())
        reel.close_studio(s)

    def clips(self, *dirs):
        for d in dirs:
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=duration=4:size=320x180:rate=24", "-f", "lavfi", "-i",
                            "sine=frequency=440:duration=4", "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                            str(Path(d) / "reel.mp4")], check=True)

    def test_runs_are_put_side_by_side_in_a_table_and_a_video(self):
        a, b = self.tmp / "side_a", self.tmp / "side_b"
        for d, name, flags in ((a, "full", {"high": 0, "medium": 1, "low": 4}), (b, "lean", {"high": 2, "medium": 3, "low": 1})):
            shutil.copytree(self.good, d)
            r = json.loads((d / "report.json").read_text())
            r["strategy"] = context.get(name).describe()
            r["totals"]["flags"] = flags
            r["shots"][0]["sequence"]["flags"] = flags
            (d / "report.json").write_text(json.dumps(r))
        self.clips(a, b)
        said = []
        got = reel_report.compare([a, b], self.tmp / "side_out", said.append)
        out = Path(got["out"])
        self.assertTrue(got["video"] and (out / "compare.mp4").exists())
        probe = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,duration", "-of", "json",
                                           str(out / "compare.mp4")], capture_output=True, text=True, check=True).stdout)
        video = next(x for x in probe["streams"] if x["codec_type"] == "video")
        self.assertEqual((video["width"], video["height"]), (1280, 428), "two tiles side by side with a label bar each and a caption under")
        self.assertAlmostEqual(float(video["duration"]), 4.0, delta=0.2)
        self.assertIn("audio", [x["codec_type"] for x in probe["streams"]], "the first run's sound is kept")
        table = json.loads((out / "compare.json").read_text())
        self.assertEqual([r["strategy"] for r in table["rows"]], ["full", "lean"])
        self.assertEqual(table["rows"][1]["flags"], {"high": 2, "medium": 3, "low": 1})
        self.assertEqual(table["warnings"], [])
        md = (out / "compare.md").read_text()
        for needle in ("| full |", "| lean |", "0 / 1 / 4", "2 / 3 / 1", "cannot judge acting", "The person's eyes decide"):
            self.assertIn(needle, md)
        # runs that did not start alike say so; a run with no video is left out of the picture, not of the table
        r = json.loads((b / "report.json").read_text())
        r["build"]["fingerprint"] = "another"
        (b / "report.json").write_text(json.dumps(r))
        (a / "reel.mp4").unlink()
        said.clear()
        got = reel_report.compare([a, b], self.tmp / "side_out2", said.append)
        self.assertTrue(any("did not start from the same build" in w for w in got["table"]["warnings"]))
        self.assertTrue(any("no video for full" in line for line in said))
        self.assertTrue(got["video"])
        self.assertEqual(len(got["table"]["rows"]), 2)

    def test_what_cannot_be_compared_is_refused_in_a_sentence(self):
        with self.assertRaisesRegex(reel_report.ReportError, "has no report.json"):
            reel_report.compare([self.tmp / "nowhere"], self.tmp / "o")
        with self.assertRaisesRegex(reel_report.ReportError, "at least one"):
            reel_report.compare([], self.tmp / "o")
        s = reel.open_studio(self.tmp / "unbuilt")
        with self.assertRaisesRegex(reel_report.ReportError, "holds no reel"):
            reel_report.measure(s)
        reel.close_studio(s)


# The command line -------------------------------------------------------------------------------------------------------------------------------
class CliTest(unittest.TestCase):
    """`python3 -m animator reel ...`: what a mistake in the arguments says, and the guards that keep a reel out of the person's studio
    and a run that draws pictures off a tmpfs."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def reel(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(["reel", *argv])
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_a_mistake_in_the_arguments_is_said_in_words_and_exits_2(self):
        d = str(self.tmp / "d")
        for argv, needle in (
                ((), "required"),
                (("run",), "--data"),
                (("run", "--data", d), "--strategy"),
                (("run", "--data", d, "--strategy", "bogus"), "context is one of full, lean"),
                (("run", "--data", d, "--strategy", "full", "--workers", "11"), "workers is 0 to 10"),
                (("run", "--data", d, "--strategy", "full", "--workers", "many"), "not a whole number"),
                (("run", "--data", d, "--strategy", "full", "--remote", "qinda"), "host:N"),
                (("run", "--data", d, "--strategy", "full", "--remote", "qinda:0"), "host:N"),
                (("run", "--data", d, "--strategy", "full", "--remote", ":4"), "host:N"),
                (("run", "--data", d, "--strategy", "full", "--shots", "9"), "no shot '9'"),
                (("run", "--data", d, "--strategy", "full", "--fill-bound", "-1"), "bound"),
                (("run", "--data", d, "--strategy", "full", "--fill-every", "0"), "every"),
                (("run", "--data", d, "--strategy", "full", "--retries", "9"), "retries is 0 to 5"),
                (("run", "--data", d, "--strategy", "full", "--max-minutes", "0"), "max-minutes"),
                (("build",), "--data"),
                (("build", "--data", d, "--shots", "walk,swim"), "no shot 'swim'"),
                (("bundle", "--data", d), "--out"),
                (("compare",), "DIR"),
                (("report",), "--data")):
            with self.subTest(argv):
                code, out, err = self.reel(*argv)
                self.assertEqual(code, 2, (out, err))
                self.assertIn(needle, err)

    def test_a_reel_that_cannot_be_made_says_why_and_exits_1(self):
        d = str(self.tmp / "d")
        for argv, needle in (
                (("report", "--data", d), "holds no reel"),
                (("bundle", "--data", d, "--out", str(self.tmp / "b")), "holds no reel"),
                (("compare", d), "has no report.json"),
                (("build", "--data", d, "--bundle", str(self.tmp)), "not a reel bundle")):
            with self.subTest(argv):
                code, out, err = self.reel(*argv)
                self.assertEqual(code, 1, (out, err))
                self.assertIn(needle, err)
                self.assertTrue(err.startswith("error: "))

    def test_build_makes_the_reel_once_in_a_directory(self):
        d = str(self.tmp / "d")
        code, out, err = self.reel("build", "--data", d, "--shots", "turn")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Built the reel", out)
        self.assertIn("fingerprint", out)
        code, out, err = self.reel("build", "--data", d)
        self.assertEqual(code, 1)
        self.assertIn("already holds a reel", err)

    def test_a_run_never_starts_in_the_persons_studio_or_on_a_tmpfs(self):
        mine = self.tmp / "mine"
        with mock.patch.dict(os.environ, {"ANIMATOR_HOME": str(mine)}):
            for where in (mine, mine / "reel", self.tmp):   # the studio's own data, inside it, and the folder that holds it
                code, out, err = self.reel("run", "--data", str(where), "--strategy", "lean")
                self.assertEqual(code, 1, where)
                self.assertIn("person's own studio", err)
            code, out, err = self.reel("build", "--data", str(mine / "reel"))
            self.assertEqual(code, 1, "not even a build")
            self.assertFalse((mine / "reel").exists())
        with mock.patch.object(reel, "_on_tmpfs", return_value=True):
            code, out, err = self.reel("run", "--data", str(self.tmp / "sandbox"), "--strategy", "lean")
            self.assertEqual(code, 1)
            self.assertIn("tmpfs", err)
            self.assertIn(".local/share/animator-reel", err, "and where real runs go")
            code, out, err = self.reel("build", "--data", str(self.tmp / "sandbox"), "--shots", "turn")
            self.assertEqual(code, 0, "a build writes documents, not pictures")
        with mock.patch.object(reel, "free_gb", return_value=0.5):
            with self.assertRaisesRegex(reel.ReelError, "free some space"):
                reel.run(self.tmp / "full_disk", "lean", allow_tmpfs=True, log=QUIET)

    def test_workers_and_remote_hosts_are_read_the_way_the_studio_reads_them(self):
        self.assertEqual(reel.parse_remote("qinda:4"), [{"host": "qinda", "count": 4}])
        self.assertEqual(reel.parse_remote("me@desktop.tail0000.ts.net:2"), [{"host": "me@desktop.tail0000.ts.net", "count": 2}])
        s = reel.open_studio(self.tmp / "d")
        project = reel.build(s, shots="turn")
        strat = context.get("lean")
        reel.prepare(s, project, strat, reel.pick_shots("turn"), 3, "qinda:2", None, True, {"codex_command": FAKE}, QUIET)
        settings = s.settings()
        self.assertEqual((settings["image_workers"], settings["remote_workers"], settings["queue_paused"]), (3, [{"host": "qinda", "count": 2}], False))
        self.assertEqual(settings["review_policy"], {"reference": "auto", "key": "auto", "inbetween": "auto", "background": "auto", "audio": "auto"})
        self.assertEqual(s.project(project["id"])["context"], "lean")
        reel.close_studio(s)


class RunFailureTest(unittest.TestCase):
    """A run in which every picture fails still ends, asks again once, and reports its failures instead of waiting for ever; one on a
    disk that is nearly full stops with its report before the disk is full."""

    def test_a_disk_that_is_nearly_full_stops_the_run_but_not_its_report(self):
        tmp = Path(tempfile.mkdtemp())
        looks = iter([50.0])   # the look before the start is fine; every later one finds the disk nearly full
        try:
            with mock.patch.object(reel, "free_gb", side_effect=lambda p: next(looks, 0.2)):
                r = reel.run(tmp / "d", "lean", shots="turn", workers=1, fill={"bound": 0.5, "every": 40}, export=False,
                             settings={"codex_command": FAKE, "min_free_memory_mb": 0}, allow_tmpfs=True, poll=0.05, log=QUIET)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertTrue(r["run"]["why"].startswith("stopped: only 0.2 GB is left on the disk"), r["run"]["why"])
        self.assertIn("carry on", r["run"]["why"])
        self.assertEqual(r["strategy"]["name"], "lean", "and the report is there")

    def test_the_image_models_raw_files_are_removed_at_the_end_and_nothing_else(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            (work / "job_aa").mkdir(parents=True)
            (work / "job_aa" / "fake.png").write_bytes(b"x" * 3000)
            (work / "director-1").mkdir()
            (work / "director-1" / "mcp.json").write_text("{}")
            self.assertEqual(reel.prune_work(tmp), 3000)
            self.assertFalse((work / "job_aa").exists())
            self.assertTrue((work / "director-1" / "mcp.json").exists())
            self.assertEqual(reel.prune_work(Path(tmp) / "nothing"), 0)

    def test_a_stop_is_not_a_picture_asked_for_again(self):
        """Closing the image model's connections at the stop looks to the engine like a dropped connection, and it counts a retry: the report
        must not, and the picture keeps all its retries for the run that carries on."""
        dropped = lambda ts: [{"ts": ts, "status": "queued", "message": "Retrying after a transient Codex error: The Codex connection "   # noqa: E731
                               "closed", "by": "codex-1"}]
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(Path(tmp) / "d", start_engine=False)
            try:
                project = reel.build(s, None, reel.pick_shots("turn"))
                otis = project["reel"]["roles"]["otis"]
                t = time.time()
                ids = {}
                for name, asset, events in (("stop", otis, dropped(t + 2)), ("earlier", otis, dropped(t - 90)), ("elsewhere", "ast_other", dropped(t + 2))):
                    ids[name] = new_id("job")
                    s.store.put("jobs", {"id": ids[name], "type": "reference_view", "status": "queued", "asset_id": asset, "title": name,
                                         "auto_retries": 1, "events": events})
                self.assertEqual(reel.put_back(s, project, t), 1)
                get = lambda name: s.store.get("jobs", ids[name])   # noqa: E731
                self.assertEqual(get("stop")["auto_retries"], 0)
                self.assertIn("run was stopped", get("stop")["events"][-1]["message"])
                self.assertEqual(get("earlier")["auto_retries"], 1, "a real dropped connection from before the stop still counts")
                self.assertEqual(get("elsewhere")["auto_retries"], 1, "and a job that is not the reel's is not touched")
                self.assertEqual(reel.put_back(s, project, t), 0)
                from animator import reel_report
                self.assertEqual(reel_report._all_jobs(s, project)["retried"], 1)
            finally:
                reel.close_studio(s)

    def test_nothing_drawn_ends_and_says_so(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            os.environ["FAKE_CODEX_MODE"] = "fail"
            with mock.patch.object(reel, "free_gb", return_value=100.0):   # (the disk guard is tested on its own)
                r = reel.run(tmp / "d", "lean", shots="turn", workers=2, fill={"bound": 0.5, "every": 40}, retries=1, export=False,
                             settings={"codex_command": FAKE, "min_free_memory_mb": 0}, allow_tmpfs=True, poll=0.1, log=QUIET)
        finally:
            os.environ.pop("FAKE_CODEX_MODE", None)
            shutil.rmtree(tmp, ignore_errors=True)
        t = r["totals"]
        self.assertEqual(r["run"]["why"], "finished")
        self.assertEqual(t["drawings"]["approved"], 0)
        self.assertGreater(t["drawings"]["undrawn"], 0)
        self.assertEqual(t["jobs"]["reference_view"]["failed"], 2, "the hero views of Otis and of the courtyard; the rest of the library waited")
        self.assertGreater(t["jobs"]["reference_view"]["waiting"], 0)
        self.assertEqual(t["failed"], 2)
        self.assertGreater(r["run"]["retries"], 0, "each failed picture was asked for once more")
        self.assertGreater(t["criteria"]["pass"], 0, "what the rig alone decides still passes")
        self.assertEqual(r["run"]["video"], None)


if __name__ == "__main__":
    unittest.main()
