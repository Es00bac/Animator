"""The Script (docs/design.md "Script"): the Fountain parser and its stable ids, what things made from a line remember and when
they go stale, the studio's script operations (storage, versions, the person's reasons), the director's breakdown desk, the
routes and the MCP tools. No model turn is ever started."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_mcp import StudioCase  # noqa: E402

from animator import mcp, model, script, server  # noqa: E402
from animator.errors import Conflict, Forbidden, NeedsReason, NotFound, StudioError  # noqa: E402

SCRIPT = """Title: Rooftop
Author: Jarrod

INT. KITCHEN - NIGHT

Mara sits at the table, a cold coffee in front of her. Rain on the window.

MARA
(whispering)
I never wanted this.

BOB (O.S.)
Neither did I.
Not really.

CUT TO:

EXT. ROOFTOP - DAWN

The city wakes up. Bob waits by the water tank.

BOB
Hey.
"""


def by_text(parsed, start):
    return next(e for e in parsed["elements"] if e["text"].startswith(start))


class ParserTest(unittest.TestCase):
    def test_elements_of_a_script(self):
        r = script.parse(SCRIPT)
        self.assertEqual(r["meta"], {"title": "Rooftop", "author": "Jarrod"})
        got = [(e["kind"], e["scene"], e["text"][:10]) for e in r["elements"]]
        self.assertEqual(got, [
            ("heading", "1", "INT. KITCH"), ("action", "1", "Mara sits "),
            ("character", "1", "MARA"), ("parenthetical", "1", "(whisperin"), ("dialogue", "1", "I never wa"),
            ("character", "1", "BOB (O.S.)"), ("dialogue", "1", "Neither di"), ("transition", "1", "CUT TO:"),
            ("heading", "2", "EXT. ROOFT"), ("action", "2", "The city w"),
            ("character", "2", "BOB"), ("dialogue", "2", "Hey.")])
        mara = by_text(r, "I never")
        self.assertEqual((mara["character"], mara["delivery"], mara["line"], mara["end_line"]), ("MARA", "whispering", 10, 10))
        bob = by_text(r, "Neither")
        self.assertEqual((bob["character"], bob["line"], bob["end_line"], bob["ext"]), ("BOB", 13, 14, "O.S."))   # off screen: the lines carry it too
        self.assertEqual(by_text(r, "BOB (O.S.)")["ext"], "O.S.")
        ids = [e["id"] for e in r["elements"]]
        self.assertEqual(len(set(ids)), len(ids))
        for e in r["elements"]:
            self.assertRegex(e["id"], script.ID_RE)
            self.assertTrue(e["id"].startswith(f"s{e['scene']}."))

    def test_summary_scenes_characters_places(self):
        r = script.parse(SCRIPT)
        s = r["summary"]
        self.assertEqual((s["title"], s["scenes"], s["dialogue_lines"]), ("Rooftop", 2, 3))
        self.assertEqual([(c["name"], c["lines"], c["scenes"]) for c in s["characters"]], [("BOB", 2, ["1", "2"]), ("MARA", 1, ["1"])])
        self.assertEqual([(p["name"], p["int_ext"], p["times"], p["scenes"]) for p in s["locations"]],
                         [("KITCHEN", ["INT"], ["NIGHT"], ["1"]), ("ROOFTOP", ["EXT"], ["DAWN"], ["2"])])
        one, two = r["scenes"]
        self.assertEqual((one["number"], one["heading"], one["lines"], one["characters"], one["time"]),
                         ("1", "INT. KITCHEN - NIGHT", 2, ["MARA", "BOB"], "NIGHT"))
        self.assertEqual((two["lines"], two["characters"], one["line"], one["end_line"], two["line"]), (1, ["BOB"], 4, 16, 18))
        self.assertEqual(script.split_heading("INT./EXT. CAR - MOVING - DAY"),
                         {"int_ext": "INT/EXT", "location": "CAR - MOVING", "time": "DAY"})
        self.assertEqual(script.split_heading("INT. HOUSE - KITCHEN")["location"], "HOUSE - KITCHEN")   # not a time of day
        self.assertEqual(script.split_heading(".SNOW MOUNTAIN")["location"], "SNOW MOUNTAIN")
        self.assertEqual(script.split_heading("Interior kitchen - night"), {"int_ext": "INT", "location": "kitchen", "time": "night"})
        dictated = script.parse("Interior kitchen - night\n\nMara waits.\n\nExterior. Roof - dawn\n\nWind.")
        self.assertEqual([(e["kind"], e["scene"]) for e in dictated["elements"]], [("heading", "1"), ("action", "1"), ("heading", "2"), ("action", "2")])

    def test_the_rest_of_fountain(self):
        r = script.parse("""FADE IN:

.SNOW MOUNTAIN #12A#

EXT. RIDGE - LATER #2#

@McCLANE ^
Yippee.

DR. SMITH (CONT'D)
(to Bob, softly)
Hold on.
(beat)
Please. [[make her hoarse]]

> THE END <

> BURN TO WHITE

/* cut this
   whole thing */
Real action. [[a note]]

# Act one
= the setup

[[a loose note]]

===

~Willy Wonka! Willy Wonka!

SOMETHING LOUD HAPPENS
""")
        kinds = [(e["kind"], e["text"], e["scene"]) for e in r["elements"]]
        self.assertEqual(kinds[0], ("transition", "FADE IN:", "0"))
        self.assertEqual(kinds[1][:2], ("heading", "SNOW MOUNTAIN"))
        self.assertEqual([s["number"] for s in r["scenes"]], ["0", "12A", "2"])
        self.assertTrue(r["scenes"][0]["preamble"])
        self.assertEqual(r["summary"]["scenes"], 2)                 # the opening before the first heading is not a scene
        cue = next(e for e in r["elements"] if e["kind"] == "character" and e["text"] == "McCLANE")
        self.assertTrue(cue["dual"])
        smith = next(e for e in r["elements"] if e.get("character") == "DR. SMITH" and e["kind"] == "character")
        self.assertEqual(smith["ext"], "CONT'D")
        smith_lines = [(e["kind"], e["text"], e.get("delivery")) for e in r["elements"] if e.get("character") == "DR. SMITH"]
        self.assertEqual(smith_lines, [("character", "DR. SMITH (CONT'D)", None), ("parenthetical", "(to Bob, softly)", None),
                                       ("dialogue", "Hold on.", "to Bob, softly"), ("parenthetical", "(beat)", None),
                                       ("dialogue", "Please.", "beat")])
        self.assertEqual(next(e for e in r["elements"] if e["text"] == "Please.")["notes"], ["make her hoarse"])
        self.assertEqual(next(e for e in r["elements"] if e["kind"] == "centered")["text"], "THE END")
        self.assertEqual(next(e for e in r["elements"] if e["text"] == "BURN TO WHITE")["kind"], "transition")
        action = next(e for e in r["elements"] if e["text"] == "Real action.")
        self.assertEqual((action["kind"], action["notes"], action["line"]), ("action", ["a note"], 22))   # the boneyard kept the line count
        self.assertEqual([e["text"] for e in r["elements"] if e["kind"] in ("section", "synopsis", "note", "lyrics")],
                         ["Act one", "the setup", "a loose note", "Willy Wonka! Willy Wonka!"])
        self.assertEqual(next(e for e in r["elements"] if e["kind"] == "section")["depth"], 1)
        self.assertEqual(r["elements"][-1]["kind"], "action")        # capitals alone are action, not a character cue
        # a heading typed straight above its action still opens a scene
        again = script.parse("INT. HALL - DAY\nA clock ticks.\n")
        self.assertEqual([e["kind"] for e in again["elements"]], ["heading", "action"])
        self.assertEqual(script.parse("")["elements"], [])
        self.assertEqual(script.parse("  \n\n")["summary"]["scenes"], 0)

    def test_a_scene_number_typed_twice_stays_unique(self):
        r = script.parse("INT. A - DAY #3#\n\nx\n\nINT. B - DAY #3#\n\ny\n")
        self.assertEqual([s["number"] for s in r["scenes"]], ["3", "3-2"])

    def test_ids_stay_put_when_one_line_is_edited(self):
        a = script.parse(SCRIPT)
        b = script.parse(SCRIPT.replace("I never wanted this.", "I never wanted any of this."))
        ia, ib = [e["id"] for e in a["elements"]], [e["id"] for e in b["elements"]]
        changed = [i for i, (x, y) in enumerate(zip(ia, ib)) if x != y]
        self.assertEqual(changed, [4])                              # only the edited line has a new id
        self.assertEqual(script.changes(a["elements"], b["elements"]), {"changed": 1, "added": 0, "removed": 0})

    def test_ids_stay_put_when_lines_or_scenes_come_and_go(self):
        a = script.parse(SCRIPT)
        more = SCRIPT.replace("CUT TO:", "Bob lights a cigarette.\n\nCUT TO:")
        b = script.parse(more)
        for e in a["elements"]:
            self.assertIn(e["id"], {x["id"] for x in b["elements"]}, e["text"])           # nothing else moved
        self.assertEqual(script.changes(a["elements"], b["elements"]), {"changed": 0, "added": 1, "removed": 0})
        ahead = script.parse("INT. HALL - DAY\n\nA clock ticks.\n\n" + SCRIPT)             # a scene inserted before the others
        old = by_text(a, "BOB (O.S.)")
        now = by_text(ahead, "BOB (O.S.)")
        self.assertNotEqual(old["id"], now["id"])                                          # renumbered: s1 -> s2 ...
        self.assertEqual(old["id"].split(".", 1)[1], now["id"].split(".", 1)[1])           # ... but the same kind and words
        # the same words twice in a scene are told apart, in order
        twice = script.parse("INT. A - DAY\n\nMARA\nNo.\n\nBOB\nWhy?\n\nMARA\nNo.\n")
        ids = [e["id"] for e in twice["elements"] if e["kind"] in ("character", "dialogue")]
        self.assertEqual(len(set(ids)), 6)
        self.assertTrue(ids[0].startswith("s1.c.") and not ids[0].endswith(".2") and ids[4].endswith(".2") and ids[5].endswith(".2"), ids)
        self.assertEqual(ids[4].rsplit(".", 1)[0], ids[0])                  # MARA again: the same id, numbered

    def test_a_source_says_whether_its_line_is_still_there(self):
        a = script.parse(SCRIPT)
        line = by_text(a, "I never")
        src = script.make_source("prj_1", line)
        self.assertEqual(list(src), ["project_id", "element_id", "text"])
        self.assertEqual(script.source_needle("prj_1"), '"source":{"project_id":"prj_1"')
        self.assertIn(script.source_needle("prj_1"), json.dumps({"x": {"source": src}}, separators=(",", ":")))

        def state(text):
            idx = script.Index(script.parse(text)["elements"])
            s, el, now = script.resolve(idx, src)
            return s, el and el["text"], now and now["text"]

        self.assertEqual(state(SCRIPT)[0], "ok")
        self.assertEqual(state(SCRIPT.replace("Hey.", "Hello."))[0], "ok")                      # other lines do not matter
        self.assertEqual(state(SCRIPT.replace("I never wanted this.", "  I never   wanted this.  "))[0], "ok")   # nor spacing
        self.assertEqual(state("INT. HALL - DAY\n\nA clock ticks.\n\n" + SCRIPT)[:2], ("moved", "I never wanted this."))
        self.assertEqual(state(SCRIPT.replace("I never wanted this.", "I never wanted any of this.")),
                         ("changed", None, "I never wanted any of this."))
        self.assertEqual(state(SCRIPT.replace("I never wanted this.", "Go away."))[0], "removed")
        self.assertEqual(state(SCRIPT.replace("I never wanted this.", "").replace("(whispering)\n", ""))[0], "removed")
        # a changed line of another kind is never offered in its place
        heading = script.make_source("prj_1", by_text(a, "INT. KITCHEN"))
        idx = script.Index(script.parse(SCRIPT.replace("INT. KITCHEN - NIGHT", "INT. KITCHEN - DAWN"))["elements"])
        self.assertEqual(script.resolve(idx, heading)[0::2], ("changed", next(e for e in idx.elements if e["kind"] == "heading")))


class StudioScriptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = server.build(Path(self.tmp.name) / "data", start_engine=False)
        self.p = self.s.create_project("Pilot", width=320, height=180)
        self.pid = self.p["id"]

    def tearDown(self):
        self.s.engine.stop()
        self.tmp.cleanup()

    def put(self, text, **kw):
        return self.s.update_script(self.pid, text=text, **kw)

    def line(self, view, start):
        return next(e for e in view["elements"] if e["text"].startswith(start))

    # storage ------------------------------------------------------------------------------------------------------------
    def test_a_project_has_no_script_until_one_is_written(self):
        v = self.s.script_view(self.pid)
        self.assertEqual((v["version"], v["text"], v["elements"], v["scenes"], v["stale"]), (0, "", [], [], []))
        self.assertEqual(self.s.overview()["projects"][0].get("script"), None)
        self.assertEqual(self.s.update_script(self.pid, text="")["version"], 0)       # nothing to save
        v = self.put(SCRIPT)
        self.assertEqual((v["version"], v["by"], v["summary"]["scenes"], v["project"]), (1, "user", 2, "Pilot"))
        self.assertEqual(self.s.overview()["projects"][0]["script"], {"version": 1, "scenes": 2, "lines": 3, "characters": 2})
        self.assertEqual(self.s.update_script(self.pid, text=SCRIPT)["version"], 1)  # the same words: no new version
        store = self.s.store
        self.assertEqual(store.peek("scripts", self.pid, "version", "summary", "by"), (1, {"scenes": 2, "lines": 3, "characters": 2}, "user"))
        self.assertIsNone(store.peek("scripts", "prj_nope", "version"))
        self.put("[[a note, not an object]]\n")                                        # a text that looks like JSON stays a string
        self.assertEqual(store.peek("scripts", self.pid, "text", "version"), ("[[a note, not an object]]\n", 2))
        with self.assertRaises(ValueError):
            store.peek("scripts", self.pid, "text'); DROP TABLE docs; --")
        self.put(SCRIPT)
        self.assertEqual([s["status"] for s in v["scenes"]], ["none", "none"])
        with self.assertRaises(NotFound):
            self.s.script_view("prj_nope")

    def test_text_append_and_find_replace(self):
        self.put(SCRIPT)
        v = self.s.update_script(self.pid, append="INT. HALL - DAY\n\nA clock ticks.", by="claude-1")
        self.assertEqual((v["version"], v["summary"]["scenes"], v["by"], v["changes"]), (2, 3, "claude-1", {"changed": 0, "added": 2, "removed": 0}))
        self.assertTrue(v["text"].endswith("BOB\nHey.\n\nINT. HALL - DAY\n\nA clock ticks.\n"))
        v = self.s.update_script(self.pid, find="A clock ticks.", replace="A clock stops.", by="claude-1")
        self.assertIn("A clock stops.", v["text"])
        with self.assertRaisesRegex(StudioError, "not in the script"):
            self.s.update_script(self.pid, find="nothing like this", replace="x")
        with self.assertRaisesRegex(StudioError, "2 times"):
            self.s.update_script(self.pid, find="BOB", replace="ROB")
        with self.assertRaisesRegex(StudioError, "exactly one"):
            self.s.update_script(self.pid, text="x", append="y")
        with self.assertRaisesRegex(StudioError, "exactly one"):
            self.s.update_script(self.pid)
        with self.assertRaisesRegex(StudioError, "nothing to append"):
            self.s.update_script(self.pid, append="  \n")
        fresh = self.s.create_project("Second")
        self.assertEqual(self.s.update_script(fresh["id"], append="INT. A - DAY\n\nx")["text"], "INT. A - DAY\n\nx\n")
        with self.assertRaisesRegex(StudioError, "at most"):
            self.put("x" * (script.MAX_CHARS + 1))
        self.assertEqual(self.put("a\r\nb\r\n")["text"], "a\nb\n")                   # one kind of line end

    def test_versions_are_kept_and_a_stale_editor_is_refused(self):
        v1 = self.put(SCRIPT)
        v2 = self.put(SCRIPT + "\nEXT. PARK - DAY\n", base_version=1)
        self.assertEqual(v2["version"], 2)
        with self.assertRaises(Conflict) as c:
            self.put("mine", base_version=1)                                           # someone saved in between
        self.assertEqual(c.exception.status, 409)
        old = self.s.script_view(self.pid, version=1)
        self.assertEqual((old["text"], old["current_version"], old["by"]), (v1["text"], 2, "user"))
        with self.assertRaisesRegex(NotFound, "no version 9"):
            self.s.script_view(self.pid, version=9)
        for n in range(3, script_history() + 3):
            self.put(f"INT. A - DAY\n\nversion {n}\n")
        with self.assertRaises(NotFound):
            self.s.script_view(self.pid, version=1)                                    # only the last ones are kept
        self.assertEqual(self.s.script_view(self.pid, version=script_history() + 2)["version"], script_history() + 2)

    def test_which_project_a_call_means(self):
        self.assertEqual(self.s.script_project(None), self.pid)                       # the only project
        other = self.s.create_project("Other")
        with self.assertRaisesRegex(StudioError, "which project"):
            self.s.script_project(None)
        self.s.update_script(other["id"], text="INT. A - DAY\n\nx\n")
        self.assertEqual(self.s.script_project(None), other["id"])                    # the only one with a script
        d = self.s.directors.create(workspace="script", project_id=self.pid)
        self.assertEqual(self.s.directors.project_of(d["agent"]), self.pid)
        self.assertEqual(self.s.script_project(None, d["agent"]), self.pid)            # the conversation's project wins
        self.s.directors.shutdown()

    # links ----------------------------------------------------------------------------------------------------------------
    def breakdown(self):
        """Scene 1 broken down by a director: a character with a voice, the scene, a cast member, a line, a motion."""
        v = self.put(SCRIPT)
        head, action, cue_line = self.line(v, "INT. KITCHEN"), self.line(v, "Mara sits"), self.line(v, "I never")
        mara = self.s.create_asset("character", "Mara Voss", "a tired detective", source=head["id"])
        sc = self.s.create_scene(self.pid, "Kitchen", 96, source=head["id"])
        shot = next(x for x in self.s.store.list("shots") if x["project_id"] == self.pid)
        cast = self.s.add_cast(shot["id"], mara["id"], source=action["id"])
        cue = self.s.add_cue(shot["id"], "dialog", "I never wanted this.", 6, direction="whispering", source=cue_line["id"])
        return v, mara, sc, shot, cast, cue

    def test_things_remember_the_line_they_were_made_from(self):
        v, mara, sc, shot, cast, cue = self.breakdown()
        head = self.line(v, "INT. KITCHEN")
        for doc in (mara, sc):
            self.assertEqual(doc["source"], {"project_id": self.pid, "element_id": head["id"], "text": "INT. KITCHEN - NIGHT"})
        self.assertEqual(cast["source"]["element_id"], self.line(v, "Mara sits")["id"])
        self.assertEqual(cue["source"]["text"], "I never wanted this.")
        # the cast member and the cue live in the scene the shot is cut from, and kept their source there
        stored = self.s.store.get("scenes", sc["id"])
        self.assertEqual(stored["cast"][0]["source"], cast["source"])
        self.assertEqual(stored["audio"][0]["source"], cue["source"])
        # shots made by hand and by cuts can be linked afterwards
        loose = self.s.create_shot(self.pid, "Insert", source=head["id"])
        self.assertEqual(loose["source"]["element_id"], head["id"])
        view = self.s.script_view(self.pid)
        self.assertEqual(view["linked"], 5)
        kinds = lambda e: sorted((li["type"], li.get("kind")) for li in e.get("links", []))   # noqa: E731
        self.assertEqual(kinds(self.line(view, "INT. KITCHEN")), [("asset", "character"), ("scene", None), ("shot", None)])
        self.assertEqual(kinds(self.line(view, "Mara sits")), [("cast", None)])
        self.assertEqual(kinds(self.line(view, "I never")), [("cue", "dialog")])
        scene_link = next(li for li in self.line(view, "INT. KITCHEN")["links"] if li["type"] == "scene")
        self.assertEqual((scene_link["name"], scene_link["shot_id"], scene_link["shots"]), ("Kitchen", shot["id"], 1))
        cue_link = self.line(view, "I never")["links"][0]
        self.assertEqual((cue_link["take"], cue_link["shot_id"], cue_link["frame"], cue_link["state"]), ("none", shot["id"], 6, "ok"))
        asset_link = next(li for li in self.line(view, "INT. KITCHEN")["links"] if li["type"] == "asset")
        self.assertEqual((asset_link["voice"], asset_link["workspace"], asset_link["ready"]), (False, "character", False))
        # a source must name a line that exists
        with self.assertRaisesRegex(StudioError, "no line s9.x.12345678"):
            self.s.create_asset("prop", "Cup", "a cup", source="s9.x.12345678")
        with self.assertRaisesRegex(StudioError, "no line"):
            self.s.add_cue(shot["id"], "sfx", "a cup clinks", 3, source=f"{self.pid}/s1.a.00000000")
        self.assertEqual(self.s.create_asset("prop", "Cup", "a cup", source=f"{self.pid}/{head['id']}")["source"]["element_id"], head["id"])

    def test_the_view_has_what_the_page_reads(self):
        """web/js/script.js reads these fields; a renamed one would blank part of the page without any error."""
        v, mara, sc, shot, cast, cue = self.breakdown()
        self.s.set_why("a change")
        view = self.put(SCRIPT.replace("I never wanted this.", "I never wanted this at all."))
        self.assertTrue({"project_id", "project", "version", "text", "meta", "elements", "scenes", "summary", "stale", "linked"} <= set(view))
        for e in view["elements"]:
            self.assertTrue({"id", "kind", "text", "scene", "line", "end_line"} <= set(e), e)
        scene = view["scenes"][0]
        self.assertTrue({"number", "heading", "line", "lines", "characters", "status", "counts", "preamble", "id"} <= set(scene))
        role = view["summary"]["characters"][0]
        self.assertTrue({"name", "lines", "scenes", "asset_id", "voice"} <= set(role))
        self.assertTrue({"name", "scenes", "asset_id"} <= set(view["summary"]["locations"][0]))
        self.assertTrue({"was", "now", "items"} <= set(view["stale"][0]))
        self.assertTrue({"element_id", "text", "scene", "line"} <= set(view["stale"][0]["now"]))
        links = [li for e in view["elements"] for li in e.get("links", [])]
        self.assertEqual({li["type"] for li in links}, {"asset", "scene", "cast"})           # the cue's line changed: it is stale now
        cue_link = view["stale"][0]["items"][0]
        for li in [*links, cue_link]:
            self.assertTrue({"type", "id", "name", "state"} <= set(li), li)
        self.assertEqual((cue_link["type"], cue_link["state"]), ("cue", "stale"))
        self.assertTrue({"kind", "take", "shot_id", "frame"} <= set(cue_link))
        self.assertTrue({"kind", "asset_id", "ready", "workspace", "voice"} <= set(next(li for li in links if li["type"] == "asset")))
        self.assertEqual(next(e for e in view["elements"] if e.get("stale"))["stale"][0]["items"][0]["state"], "stale")

    def test_motions_are_ranges_of_a_cast_members_keys(self):
        v, mara, sc, shot, cast, cue = self.breakdown()
        action = self.line(v, "Mara sits")
        out = self.s.link_script(self.pid, action["id"], [{"cast_id": cast["id"], "shot_id": shot["id"], "start": 12, "end": 36, "what": "sits down"}])
        self.assertEqual((out["items"][0]["type"], out["items"][0]["start"], out["items"][0]["end"]), ("motion", 12, 36))
        stored = self.s.store.get("scenes", sc["id"])
        self.assertEqual([(m["start"], m["end"], m["what"], m["source"]["element_id"]) for m in stored["cast"][0]["motions"]],
                         [(12, 36, "sits down", action["id"])])
        view = self.s.script_view(self.pid)
        motion = next(li for li in self.line(view, "Mara sits")["links"] if li["type"] == "motion")
        self.assertEqual((motion["name"], motion["cast"], motion["start"], motion["end"], motion["shot_id"], motion["frame"]),
                         ("sits down", "Mara Voss", 12, 36, shot["id"], 12))
        # the same range linked again moves to the new line instead of making a second record
        other = self.line(view, "The city")
        self.s.link_script(self.pid, other["id"], [{"scene_id": sc["id"], "cast_id": cast["id"], "start": 12, "end": 36}])
        stored = self.s.store.get("scenes", sc["id"])
        self.assertEqual([(m["source"]["element_id"], m["what"]) for m in stored["cast"][0]["motions"]], [(other["id"], "sits down")])
        self.s.link_script(self.pid, other["id"], [{"cast_id": cast["id"], "shot_id": shot["id"], "start": 12, "end": 36}], remove=True)
        self.assertEqual(self.s.store.get("scenes", sc["id"])["cast"][0]["motions"], [])
        with self.assertRaisesRegex(StudioError, "starts before it ends"):
            self.s.link_script(self.pid, other["id"], [{"cast_id": cast["id"], "scene_id": sc["id"], "start": 9, "end": 3}])
        with self.assertRaisesRegex(StudioError, "which shot"):
            self.s.link_script(self.pid, other["id"], [{"cast_id": cast["id"]}])
        with self.assertRaisesRegex(StudioError, "not both"):
            self.s.link_script(self.pid, other["id"], [{"cast_id": cast["id"], "scene_id": sc["id"], "shot_id": shot["id"]}])
        with self.assertRaisesRegex(StudioError, "unknown item field"):
            self.s.link_script(self.pid, other["id"], [{"prop_id": "x"}])
        with self.assertRaisesRegex(StudioError, "an item is one of"):
            self.s.link_script(self.pid, other["id"], [{"start": 1}])
        with self.assertRaisesRegex(StudioError, "no line"):
            self.s.link_script(self.pid, "s1.a.nope", [{"asset_id": mara["id"]}])
        with self.assertRaisesRegex(StudioError, "items is a list"):
            self.s.link_script(self.pid, other["id"], [])

    def test_a_shot_that_stands_alone_keeps_its_own_cast_and_sound(self):
        v = self.put(SCRIPT)
        shot = self.s.create_shot(self.pid, "Solo", seconds=3)
        bob = self.s.create_asset("character", "Bob", "a courier")
        member = self.s.add_cast(shot["id"], bob["id"])
        cue = self.s.add_cue(shot["id"], "sfx", "a door slams", 10, length=12)
        hey = self.line(v, "Hey.")
        self.s.link_script(self.pid, hey["id"], [{"cue_id": cue["id"], "shot_id": shot["id"]}, {"cast_id": member["id"], "shot_id": shot["id"]},
                                                 {"cast_id": member["id"], "shot_id": shot["id"], "start": 0, "end": 20},
                                                 {"shot_id": shot["id"]}, {"asset_id": bob["id"]}])
        self.assertEqual(self.s.store.get("shots", shot["id"])["audio"][0]["source"]["element_id"], hey["id"])
        links = self.line(self.s.script_view(self.pid), "Hey.")["links"]
        self.assertEqual(sorted(li["type"] for li in links), ["asset", "cast", "cue", "motion", "shot"])
        self.assertEqual({li["shot_id"] for li in links if li["type"] != "asset"}, {shot["id"]})
        # taking the links away
        self.s.link_script(self.pid, hey["id"], [{"cue_id": cue["id"], "shot_id": shot["id"]}, {"asset_id": bob["id"]}], remove=True)
        self.assertNotIn("source", self.s.store.get("shots", shot["id"])["audio"][0])
        self.assertNotIn("source", self.s.asset(bob["id"]))

    def test_scene_status_follows_the_breakdown(self):
        v, mara, sc, shot, cast, cue = self.breakdown()
        view = self.s.script_view(self.pid)
        one, two = view["scenes"]
        self.assertEqual((one["status"], two["status"]), ("partly", "none"))             # only one of two spoken lines has a cue
        self.assertEqual(one["counts"], {"made": 4, "stale": 0, "dialogue": 2, "cues": 1})
        bob = self.line(view, "Neither")
        self.s.add_cue(shot["id"], "dialog", "Neither did I. Not really.", 40, cast_id=cast["id"], source=bob["id"])
        self.assertEqual(self.s.script_view(self.pid)["scenes"][0]["status"], "done")    # the scene is set up and every line has a cue
        # the director rewrote nothing, the person rewrites a line
        self.s.set_why("she is angrier now")
        self.put(SCRIPT.replace("I never wanted this.", "I never wanted any of this."))
        view = self.s.script_view(self.pid)
        self.assertEqual([s["status"] for s in view["scenes"]], ["stale", "none"])
        self.assertEqual(view["scenes"][0]["counts"]["stale"], 1)
        (stale,) = view["stale"]
        self.assertEqual((stale["was"], stale["now"]["text"], stale["now"]["scene"]), ("I never wanted this.", "I never wanted any of this.", "1"))
        self.assertEqual([(i["type"], i["state"]) for i in stale["items"]], [("cue", "stale")])
        now = self.line(view, "I never wanted any")
        self.assertEqual(now["stale"][0]["was"], "I never wanted this.")                  # the new line carries the old one's mark
        self.assertNotIn("links", now)
        # the director brings the cue up to date and links it to the new line: nothing is stale any more
        self.s.update_cue(shot["id"], cue["id"], {"text": "I never wanted any of this."})
        self.s.link_script(self.pid, now["id"], [{"cue_id": cue["id"], "shot_id": shot["id"]}])
        view = self.s.script_view(self.pid)
        self.assertEqual((view["stale"], [s["status"] for s in view["scenes"]]), ([], ["done", "none"]))
        # a line that is simply gone is stale with nothing in its place, in the scene it was in
        self.s.set_why("cut it")
        self.put(SCRIPT.replace("I never wanted this.", "I never wanted any of this.").replace("Neither did I.\nNot really.", "Go away."))
        view = self.s.script_view(self.pid)
        self.assertEqual([(x["was"], x["now"]) for x in view["stale"]], [("Neither did I. Not really.", None)])
        self.assertEqual(view["scenes"][0]["status"], "stale")

    def test_deleting_or_renumbering_leaves_no_false_alarm(self):
        v, mara, sc, shot, cast, cue = self.breakdown()
        self.s.set_why("a new scene first")
        view = self.put("INT. HALL - DAY\n\nA clock ticks.\n\n" + SCRIPT)                # scene numbers shift by one
        self.assertEqual(view["stale"], [])
        linked = self.line(view, "INT. KITCHEN")
        self.assertEqual(sorted(li["type"] for li in linked["links"]), ["asset", "scene"])
        self.assertTrue(all(li.get("moved") for li in linked["links"]))
        self.assertEqual([s["status"] for s in view["scenes"]], ["none", "partly", "none"])

    def test_summary_finds_the_library_items_the_script_names(self):
        self.put(SCRIPT)
        bob = self.s.create_asset("character", "Bob", "a courier")
        self.s.create_asset("environment", "Mara's kitchen", "a small kitchen")
        roles = {r["name"]: r for r in self.s.script_view(self.pid)["summary"]["characters"]}
        self.assertEqual((roles["BOB"]["asset_id"], roles["BOB"]["voice"], roles["MARA"]["asset_id"]), (bob["id"], False, None))
        self.s.create_asset("character", "Mara Voss", "a tired detective")
        view = self.s.script_view(self.pid)
        self.assertIsNotNone({r["name"]: r for r in view["summary"]["characters"]}["MARA"]["asset_id"])   # MARA is Mara Voss
        places = {p["name"]: p for p in view["summary"]["locations"]}
        self.assertIsNotNone(places["KITCHEN"]["asset_id"])
        self.assertIsNone(places["ROOFTOP"]["asset_id"])

    # the person's reasons ---------------------------------------------------------------------------------------------------------
    def test_the_person_gives_a_reason_only_for_lines_things_were_made_from(self):
        self.put(SCRIPT)
        text = SCRIPT.replace("The city wakes up.", "The city stirs.")
        self.put(text)                                                                         # a plain save: nothing was made from it
        head = self.line(self.s.script_view(self.pid), "INT. KITCHEN")
        self.s.create_asset("character", "Mara", "a detective", source=head["id"])
        text = text.replace("Hey.", "Hi.")
        self.put(text)                                                                         # other lines are still free
        with self.assertRaises(NeedsReason) as e:
            self.put(text.replace("INT. KITCHEN - NIGHT", "INT. KITCHEN - DAY"))
        self.assertEqual(e.exception.status, 428)
        self.assertIn("INT. KITCHEN - NIGHT", str(e.exception))
        self.assertEqual(self.s.script_view(self.pid)["version"], 3)                           # nothing was saved
        self.s.set_why("it is morning now")
        v = self.put(text.replace("INT. KITCHEN - NIGHT", "INT. KITCHEN - DAY"))
        self.assertEqual(v["version"], 4)
        # the reason and the change go to the director with its next message
        acts = [a for a in self.s.recent_actions(0, self.pid) if a.get("where") == "the script"]
        self.assertEqual(len(acts), 1)
        self.assertEqual(acts[0]["why"], "it is morning now")
        self.assertIn("1 line(s) edited", acts[0]["message"])
        d = self.s.directors.create(workspace="script", project_id=self.pid)
        self.assertIn("the script: Changed the script", self.s.directors.awareness(d, {"project_id": self.pid}))
        self.assertIn("why: it is morning now", self.s.directors.awareness(d, {"project_id": self.pid}))
        events = [e for e in self.s.bus.since(0, 1000) if e["type"] == "script.updated"]
        self.assertEqual([bool(e["data"].get("quiet")) for e in events], [True, True, True, False])    # drafting saves are quiet
        self.assertEqual(events[-1]["data"]["why"], "it is morning now")
        # the director needs no reason, even for the same lines
        v = self.s.update_script(self.pid, find="INT. KITCHEN - DAY", replace="INT. KITCHEN - EVENING", by=d["agent"])
        self.assertEqual(v["version"], 5)
        self.assertFalse([e for e in self.s.bus.since(0, 1000) if e["type"] == "script.updated"][-1]["data"].get("quiet"))
        self.s.directors.shutdown()


def script_history():
    from animator.studio_script import HISTORY
    return HISTORY


class DirectorDeskTest(unittest.TestCase):
    """The Script workspace's conversation is the breakdown desk: it may create every kind, and is told how."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = server.build(Path(self.tmp.name) / "data", start_engine=False)
        self.mgr = self.s.directors

    def tearDown(self):
        self.mgr.shutdown()
        self.s.engine.stop()
        self.tmp.cleanup()

    def test_the_desk_may_create_every_kind_and_each_item_belongs_to_its_own_workspace(self):
        d = self.mgr.create(workspace="script", title="Breakdown")
        self.assertEqual(self.mgr.list()[0]["workspace"], "script")
        self.assertEqual(model.WORKSPACES["script"], tuple(model.KINDS))
        self.assertEqual(model.DESKS, ("script",))
        for kind in model.KINDS:
            if kind == "composite":
                continue
            item = self.s.create_asset(kind, f"A {kind}", "made at the desk", by=d["agent"])
            self.assertEqual(item["workspace"], next(w for w, ks in model.WORKSPACES.items() if kind in ks and w != "script"), kind)
        with self.assertRaisesRegex(StudioError, "workspace is one of"):
            self.s.create_asset("prop", "Cup", "a cup", workspace="script")
        # a design workspace still refuses what is not its own
        char = self.mgr.create(workspace="character")
        with self.assertRaises(Forbidden):
            self.s.create_asset("prop", "Lamp", "a lamp", by=char["agent"])

    def test_the_prompt_says_how_to_break_a_scene_down(self):
        prompt = self.mgr.system_prompt("claude-x", self.mgr.get(self.mgr.create(workspace="script")["id"]))
        self.assertIn("Script workspace", prompt)
        steps = ["Characters and voices first", "The location", "The scene and its cameras", "Staging from the action lines",
                 "Dialogue", "Sound around it", "Always record the source", "Update what changed"]
        desk = prompt.split("Script workspace", 1)[1]
        positions = [desk.index(s) for s in steps]
        self.assertEqual(positions, sorted(positions))
        for word in ("floor plan", "coverage", "pose_walk", "pose_sit", "parenthetical", "sfx", "music", "script_link", "source"):
            self.assertIn(word, prompt)
        tools = set(mcp.TOOLS)
        import re
        for name in re.findall(r"`([a-z0-9_]+)`", prompt):
            if "_" in name:
                self.assertIn(name, tools | {"you_may_approve"}, name)

    def test_the_open_scene_is_part_of_the_context(self):
        p = self.s.create_project("Pilot")
        d = self.mgr.create(workspace="script", project_id=p["id"])
        line = self.mgr.context_line(d, {"project_id": p["id"], "script_scene": "7A", "selection": {}})
        self.assertEqual(line, f'[Studio context: project "Pilot" ({p["id"]}); script scene 7A]')


class ScriptRoutesTest(StudioCase):
    """The script over HTTP (what the interface does) and through the MCP server (what a director does)."""

    def call(self, method, path, body=None, agent="user", why=None):
        headers = {"X-Animator-Agent": agent, "Content-Type": "application/json"}
        if why:
            headers["X-Animator-Why"] = quote(why)
        req = Request(self.url + path, None if body is None else json.dumps(body).encode(), headers, method=method)
        try:
            with urlopen(req) as r:
                return r.status, json.loads(r.read())
        except HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def test_the_interfaces_view_and_save(self):
        pid = self.mcp.data("project_create", name="Routes")["id"]
        code, v = self.call("GET", f"/api/script?project_id={pid}")
        self.assertEqual((code, v["version"], v["elements"]), (200, 0, []))
        code, v = self.call("PUT", "/api/script", {"project_id": pid, "text": SCRIPT, "base_version": 0})
        self.assertEqual((code, v["version"], len(v["scenes"])), (200, 1, 2))
        code, err = self.call("PUT", "/api/script", {"project_id": pid, "text": "INT. A - DAY\n", "base_version": 0})
        self.assertEqual(code, 409)
        self.assertIn("changed by someone else", err["error"])
        head = v["elements"][0]
        code, err = self.call("POST", "/api/assets", {"kind": "environment", "name": "Kitchen", "description": "a kitchen", "source": "s9.h.00000000"},
                              agent="claude-x")
        self.assertEqual(code, 400)
        code, asset = self.call("POST", "/api/assets", {"kind": "environment", "name": "Kitchen", "description": "a kitchen",
                                                         "source": f"{pid}/{head['id']}"}, agent="claude-x")
        self.assertEqual((code, asset["source"]["element_id"]), (200, head["id"]))
        code, err = self.call("PUT", "/api/script", {"project_id": pid, "text": SCRIPT.replace("INT. KITCHEN - NIGHT", "INT. KITCHEN - DAY")})
        self.assertEqual(code, 428)                                                  # the person must say why
        self.assertIn("INT. KITCHEN - NIGHT", err["error"])
        code, v = self.call("PUT", "/api/script", {"project_id": pid, "text": SCRIPT.replace("INT. KITCHEN - NIGHT", "INT. KITCHEN - DAY")},
                            why="it is daytime")
        self.assertEqual((code, v["version"], [x["was"] for x in v["stale"]]), (200, 2, ["INT. KITCHEN - NIGHT"]))
        code, out = self.call("POST", "/api/script/link", {"project_id": pid, "element_id": v["elements"][0]["id"],
                                                           "items": [{"asset_id": asset["id"]}]})
        self.assertEqual((code, out["items"]), (200, [{"type": "asset", "id": asset["id"]}]))
        code, v = self.call("GET", f"/api/script?project_id={pid}")
        self.assertEqual(v["stale"], [])
        code, old = self.call("GET", f"/api/script?project_id={pid}&version=1")
        self.assertEqual((code, old["version"], old["current_version"]), (200, 1, 2))
        self.assertEqual(self.call("POST", "/api/script/link", {"project_id": pid, "element_id": "s1.h.00000000", "items": [{"asset_id": asset["id"]}]})[0], 400)

    def test_a_director_reads_and_writes_the_script_with_the_tools(self):
        c = self.mcp
        tools = {t["name"]: t for t in c.rpc("tools/list")["result"]["tools"]}
        for name in ("script_get", "script_update", "script_link"):
            self.assertLess(len(tools[name]["description"]), 400, name)                  # the manual is paid for on every turn
        self.assertTrue(tools["script_get"]["annotations"]["readOnlyHint"])
        self.assertEqual(tools["script_link"]["inputSchema"]["required"], ["element_id", "items"])
        for name in ("library_create", "scene_create", "shot_create", "cast_add", "audio_cue_add"):
            self.assertEqual(tools[name]["inputSchema"]["properties"]["source"]["type"], "string", name)
        pid = c.data("project_create", name="Tools")["id"]
        done = c.data("script_update", project_id=pid, text=SCRIPT)
        self.assertEqual((done["version"], done["scenes"], done["stale_lines"]), (1, 2, 0))
        got = c.data("script_get", project_id=pid)
        self.assertEqual([(s["number"], s["heading"], s["status"], s["lines"]) for s in got["scenes"]],
                         [("1", "INT. KITCHEN - NIGHT", "none", 2), ("2", "EXT. ROOFTOP - DAWN", "none", 1)])
        self.assertNotIn("lines", got)
        self.assertEqual(got["summary"]["characters"][1]["name"], "MARA")
        scene = c.data("script_get", project_id=pid, scene="1", text=True)
        self.assertTrue(scene["text"].startswith("Title: Rooftop"))
        mara = next(x for x in scene["lines"] if x["text"] == "I never wanted this.")
        self.assertEqual((mara["kind"], mara["who"], mara["how"]), ("dialogue", "MARA", "whispering"))
        self.assertEqual(c.call("script_get", project_id=pid, scene="9")["content"][0]["text"], "no scene 9 (scenes: 1, 2)")
        # it creates things from the lines and records where they came from, the way the desk is told to
        head = scene["lines"][0]
        bob = c.data("library_create", kind="character", name="Bob", description="a courier", source=f"{pid}/{head['id']}")
        sc = c.data("scene_create", project_id=pid, name="Kitchen", duration=96, source=head["id"])
        sid = next(x for x in self.studio.store.list("shots") if x["project_id"] == pid)["id"]
        c.data("cast_add", shot_id=sid, asset_id=bob["id"], source=f"{pid}/{head['id']}")
        line = c.data("audio_cue_add", shot_id=sid, kind="dialog", text="I never wanted this.", start=4, source=f"{pid}/{mara['id']}")
        self.assertEqual(line["source"]["element_id"], mara["id"])
        linked = c.data("script_link", project_id=pid, element_id=head["id"], items=[{"shot_id": sid}])
        self.assertEqual(linked["items"], [{"type": "shot", "id": sid}])
        made = c.data("script_get", project_id=pid, scene="1")
        self.assertTrue(any(m.startswith("scene ") for m in made["lines"][0]["made"]))
        self.assertTrue(any(m.startswith("shot ") for m in made["lines"][0]["made"]))
        self.assertTrue(any("take=none" in m for x in made["lines"] for m in x.get("made", [])))
        # a changed line is reported with what it made
        c.data("script_update", project_id=pid, find="I never wanted this.", replace="I never wanted any of this.")
        stale = c.data("script_get", project_id=pid)["stale"]
        self.assertEqual((stale[0]["was"], stale[0]["now"]["text"], len(stale[0]["items"])), ("I never wanted this.", "I never wanted any of this.", 1))
        self.assertTrue(stale[0]["items"][0].endswith("STALE"))
        bad = c.call("script_update", project_id=pid, find="nowhere", replace="x")
        self.assertTrue(bad["isError"])
        self.assertIn("not in the script", bad["content"][0]["text"])
        self.assertEqual(c.data("script_get", project_id=pid, version=1)["text"], SCRIPT)


NODE = shutil.which("node")


@unittest.skipUnless(NODE, "node is not installed")
class ScriptModelTest(unittest.TestCase):
    """web/js/script-model.js (what the Script page shows of what the studio says), run in node."""

    def run_js(self, body: str, **env):
        code = f"const M = await import(process.env.MODEL); process.stdout.write(JSON.stringify({body}));"
        done = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", code], capture_output=True, text=True, timeout=60,
                              env=dict(os.environ, MODEL=(ROOT / "web" / "js" / "script-model.js").resolve().as_uri(), **env))
        self.assertEqual(done.returncode, 0, done.stderr[:600])
        return json.loads(done.stdout)

    def test_every_thing_a_line_made_has_a_tag(self):
        got = self.run_js("""(() => {
  const L = [
    { type: 'asset', kind: 'character', name: 'Mara Voss', voice: true, ready: true, state: 'ok' },
    { type: 'asset', kind: 'environment', name: 'Kitchen', ready: false, state: 'ok' },
    { type: 'asset', kind: 'prop', name: 'A chipped white coffee mug with a faded blue stripe', state: 'ok' },
    { type: 'scene', name: 'Kitchen', shots: 2, state: 'ok' }, { type: 'shot', name: 'Kitchen 1', state: 'ok' },
    { type: 'cast', name: 'Mara', state: 'ok' }, { type: 'motion', name: 'sits down', cast: 'Mara', start: 12, end: 36, state: 'ok' },
    { type: 'cue', kind: 'dialog', name: 'Mara: “Hi”', take: 'approved', state: 'ok' },
    { type: 'cue', kind: 'sfx', name: 'Effect: a door slams', take: 'none', state: 'ok' },
    { type: 'cue', kind: 'music', name: 'Music: strings', take: 'review', state: 'ok' },
    { type: 'cue', kind: 'ambience', name: 'Ambience: rain', take: 'making', state: 'ok' },
    { type: 'cue', kind: 'dialog', name: 'Mara: “Hi”', take: 'stale', state: 'stale' }];
  return M.badgesOf(L).map((b) => [b.cls, b.label, b.state || null, b.stale, b.title]);
})()""")
        self.assertEqual([b[:4] for b in got], [
            ["character", "Mara Voss", None, False], ["voice", "voice", None, False], ["place", "Kitchen", None, False],
            ["prop", "A chipped white c…", None, False], ["scene", "scene", None, False], ["shot", "shot", None, False],
            ["cast", "cast Mara", None, False], ["motion", "sits down", None, False], ["take", "take", "approved", False],
            ["effect", "effect", "none", False], ["music", "music", "review", False], ["music", "ambience", "making", False],
            ["take", "take", "stale", True]])
        titles = {b[1] + str(i): b[4] for i, b in enumerate(got)}
        self.assertIn("reference sheet is not approved", got[2][4])
        self.assertIn("2 shots", got[4][4])
        self.assertIn("frames 12 to 36", got[7][4])
        self.assertIn("approved", got[8][4])
        self.assertTrue(got[-1][4].startswith("Out of date: the line changed after this was made."))
        self.assertTrue(all("Click to open" in t or "voice" in t for t in titles.values()))

    def test_scene_status_wording_matches_the_studios_statuses(self):
        got = self.run_js("M.STATUS")
        self.assertEqual(set(got), {"none", "partly", "done", "stale"})
        self.assertEqual(got["stale"][0], "Needs update")
        view = {"summary": {"scenes": 2, "characters": [1, 2, 3], "dialogue_lines": 1}, "stale": [{"items": [1, 2], "now": {}}, {"items": [3], "now": None}]}
        out = self.run_js("[M.summaryLine(JSON.parse(process.env.V)), M.summaryLine({ summary: { scenes: 0 } }), M.staleCounts(JSON.parse(process.env.V))]",
                          V=json.dumps(view))
        self.assertEqual(out, ["2 scenes · 3 speaking roles · 1 spoken line", "No scenes yet.", {"lines": 2, "items": 3, "gone": 1}])

    def test_lines_and_positions_in_the_text(self):
        text = "INT. A - DAY\n\nMARA\nHi.\n"
        out = self.run_js("""(() => {
  const t = process.env.T, els = JSON.parse(process.env.E);
  return [M.lineStarts(t), [1, 2, 3, 5, 9].map((n) => M.offsetOfLine(t, n)), [0, 12, 13, 14, 19, 24].map((o) => M.lineAtOffset(t, o)),
    [1, 2, 3, 4, 7].map((n) => (M.elementAtLine(els, n) || {}).id || null)];
})()""", T=text, E=json.dumps([{"id": "h", "line": 1}, {"id": "c", "line": 3}, {"id": "d", "line": 4}]))
        self.assertEqual(out[0], [0, 13, 14, 19, 23])
        self.assertEqual(out[1], [0, 13, 14, 23, 23])               # a line that does not exist is the end of the text
        self.assertEqual(out[2], [1, 1, 2, 3, 4, 5])
        self.assertEqual(out[3], ["h", "h", "c", "d", "d"])          # a blank line belongs to the element above it
        self.assertEqual(self.run_js("M.saveNote('error', 'offline')"), ["Not saved: offline", "bad"])
        self.assertEqual(self.run_js("M.saveNote('reason')[0]"), "Waiting for your reason")

    def test_the_interface_asks_for_what_the_studio_answers(self):
        """script.js talks to routes and fields that exist: the paths it fetches and the statuses it handles."""
        src = (ROOT / "web" / "js" / "script.js").read_text("utf-8")
        for route in ("/api/script?project_id=", "'/api/script'"):
            self.assertIn(route, src)
        self.assertIn("e.status === 428", src)                      # a reason is needed: the studio's answer to an edit of used lines
        self.assertIn("e.status === 409", src)                      # saved by someone else meanwhile
        self.assertIn("{ inline: true }", src)
        for field in ("base_version", "script_scene", "workspace: 'script'"):
            self.assertIn(field, src)
        api = (ROOT / "web" / "js" / "api.js").read_text("utf-8")
        self.assertIn("err.status = res.status", api)


if __name__ == "__main__":
    unittest.main()
