"""The sound tools of the MCP server, driven the way a director agent drives them: a real `animator mcp` process talking to
a studio whose ElevenLabs is the fake one. No test spends a credit."""

import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_mcp import StudioCase  # noqa: E402

from animator import mcp  # noqa: E402
from fake_elevenlabs import FakeElevenLabs  # noqa: E402

SOUND_TOOLS = ("voices_list", "voice_design", "voice_save", "audio_cue_add", "audio_cue_update", "audio_cue_delete", "audio_take",
               "audio_list", "audio_quota")


class SoundToolsTest(StudioCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.fake = FakeElevenLabs().start()
        keys = cls.tmp / "keys.env"
        keys.write_text(f"export ELEVENLABS_API_KEY={cls.fake.key}\n")
        cls.studio.update_settings({"elevenlabs_host": "local", "elevenlabs_keyfile": str(keys), "elevenlabs_url": cls.fake.url})
        cls.studio.engine.audio_retry_delay = 0.0

    @classmethod
    def tearDownClass(cls):
        cls.fake.stop()
        super().tearDownClass()

    def drain(self):
        end = time.time() + 60
        engine = self.studio.engine
        while time.time() < end:
            engine._tick()
            if not engine.running and not [j for j in self.studio.store.list("jobs", type="audio")
                                          if j["status"] in ("waiting", "queued", "running")]:
                return
            time.sleep(0.05)
        raise AssertionError("the audio queue did not drain")

    def test_the_sound_tools_are_listed_with_short_descriptions(self):
        tools = {t["name"]: t for t in self.mcp.rpc("tools/list")["result"]["tools"]}
        for name in SOUND_TOOLS:
            self.assertIn(name, tools)
            self.assertLess(len(tools[name]["description"]), 520, name)  # the manual is paid for on every turn
        self.assertTrue(tools["audio_list"]["annotations"]["readOnlyHint"])
        self.assertTrue(tools["voices_list"]["annotations"]["readOnlyHint"])
        listed = tools["voices_list"]["inputSchema"]["properties"]   # the library through the tools that were there, not new ones
        self.assertLessEqual({"library", "search", "gender", "age", "accent", "language", "use_case", "category"}, set(listed))
        self.assertIn("public_owner_id", tools["voice_save"]["inputSchema"]["properties"])
        self.assertEqual(set(tools["audio_cue_add"]["inputSchema"]["required"]), {"shot_id", "kind", "text"})
        self.assertEqual(tools["audio_cue_add"]["inputSchema"]["properties"]["kind"]["enum"], ["dialog", "sfx", "music", "ambience"])

    def test_a_director_casts_voices_writes_cues_and_asks_for_takes(self):
        c = self.mcp
        voices = c.data("voices_list", search="harry")
        self.assertEqual([v["name"].split()[0] for v in voices["voices"]], ["Harry"])
        bob = c.data("library_create", kind="character", name="Bob", description="a fierce courier")["id"]
        project = c.data("project_create", name="Sound", width=320, height=180)["id"]
        sid = c.data("shot_create", project_id=project, name="Doorway", seconds=3)["id"]
        c.data("cast_add", shot_id=sid, asset_id=bob)
        # a line needs a voice first, and the refusal says so
        line = c.data("audio_cue_add", shot_id=sid, kind="dialog", text="Who is there?", start=12, direction="whispering")
        no_voice = c.call("audio_take", shot_id=sid, cue_id=line["id"])
        self.assertTrue(no_voice["isError"])
        self.assertIn("Bob has no voice yet", no_voice["content"][0]["text"])
        voice = c.data("voice_save", asset_id=bob, voice_id=voices["voices"][0]["voice_id"], settings={"stability": 1.0})
        self.assertEqual((voice["name"].split()[0], voice["settings"]["stability"]), ("Harry", 1.0))
        door = c.data("audio_cue_add", shot_id=sid, kind="sfx", text="a door creaks open", start=0, length=24)
        music = c.data("audio_cue_add", shot_id=sid, kind="music", text="slow tense strings", start=0, volume_db=-18)
        jobs = c.data("audio_take", shot_id=sid, cue_id=line["id"], count=2, note="")
        self.assertEqual([(j["type"], j["status"], j["cue_id"]) for j in jobs], [("audio", "waiting", line["id"])] * 2)
        c.data("audio_take", shot_id=sid, cue_id=door["id"])
        self.drain()
        waiting = c.data("review_queue", shot_id=sid)
        self.assertEqual(waiting["policy"]["audio"], "human")
        self.assertEqual(len(waiting["items"]), 3)
        self.assertTrue(all(not i["you_may_approve"] and i["audio"]["seconds"] > 0 for i in waiting["items"]))
        refused = c.call("job_approve", job_id=jobs[0]["id"])
        self.assertTrue(refused["isError"])  # the person listens; the director cannot
        self.assertIn("review policy", refused["content"][0]["text"])
        self.studio.approve(jobs[0]["id"])  # the person approves the first take of the line, and the door
        self.studio.approve(next(i["id"] for i in waiting["items"] if i["cue_id"] == door["id"]))
        listing = c.data("audio_list", shot_id=sid)
        by = {x["kind"]: x for x in listing["cues"]}
        self.assertEqual((by["dialog"]["speaker"], by["dialog"]["voice"].split()[0], by["dialog"]["take"]["job"]),
                         ("Bob", "Harry", jobs[0]["id"]))
        self.assertEqual([t["status"] for t in by["dialog"]["takes"]], ["approved", "review"])
        self.assertTrue(by["sfx"]["take"]["seconds"] > 0 and by["music"]["take"] is None)
        self.assertEqual(by["music"]["length"], 72)
        self.assertEqual(listing["cast_voices"], {"Bob": voice["name"]})
        self.assertNotIn("alignment", str(listing))  # a digest, not the whole cue
        self.assertEqual(c.data("shot_get", shot_id=sid)["audio"][0]["kind"] in ("dialog", "sfx", "music"), True)
        # changing the words makes the take stale; the cue can be moved and removed
        changed = c.data("audio_cue_update", shot_id=sid, cue_id=line["id"], text="Who goes there?", start=10)
        self.assertEqual((changed["start"], changed["text"]), (10, "Who goes there?"))
        self.assertTrue(any(x["stale"] for x in c.data("audio_list", shot_id=sid)["cues"] if x["id"] == line["id"]))
        self.assertEqual(c.data("audio_cue_delete", shot_id=sid, cue_id=music["id"]), {"removed": music["id"]})
        quota = c.data("audio_quota")
        self.assertEqual((quota["elevenlabs"]["tier"], quota["usage"]["takes"]), ("creator", 3))
        # everything above was done as the calling agent
        agents = {e["agent"] for e in self.studio.bus.since(0, 10000) if e["type"] in ("job.created", "voice.assigned")}
        self.assertEqual(agents, {"claude-test"})

    def test_a_director_casts_from_the_voice_library(self):
        c = self.mcp
        held = list(self.fake.voices)
        self.addCleanup(lambda: setattr(self.fake, "voices", held))   # (the account the other tests share)
        # the account's list is what it was; the library's filters belong to the library
        refused = c.call("voices_list", gender="female")
        self.assertTrue(refused["isError"])
        self.assertIn("gender: these filters are for the Voice Library, set library=true", refused["content"][0]["text"])
        self.assertEqual([v["name"].split()[0] for v in c.data("voices_list", search="harry")["voices"]], ["Harry"])
        # search the library by role: young woman, for a cartoon, a voice actor's
        found = c.data("voices_list", library=True, use_case="characters_animation", age="young", gender="female",
                       category="professional", language="en", limit=2)
        self.assertEqual([v["name"].split()[0] for v in found["voices"]], ["Lyra", "Ruby"])
        self.assertEqual((found["total"], found["has_more"], found["next_page_token"]), (3, True, "1"))
        pick = found["voices"][0]
        self.assertEqual(set(pick), {"voice_id", "public_owner_id", "name", "description", "gender", "age", "accent", "language",
                                      "use_case", "category", "preview_url", "cloned_by_count", "descriptive", "in_account"})
        more = c.data("voices_list", library=True, use_case="characters_animation", age="young", gender="female",
                      category="professional", language="en", limit=2, page_token=found["next_page_token"])
        self.assertEqual(([v["name"].split()[0] for v in more["voices"]], more["has_more"]), (["Mina"], False))
        # words in the director's own way, and a word the library does not have, explained
        said = c.data("voices_list", library=True, gender="man", age="older", use_case="characters", language="English")
        self.assertEqual([v["name"].split()[0] for v in said["voices"]], ["Gerald"])
        wrong = c.call("voices_list", library=True, age="ancient")
        self.assertTrue(wrong["isError"])
        self.assertIn("age is young, middle_aged or old", wrong["content"][0]["text"])
        # cast it: the voice joins the account and becomes the character's, in one call
        bob = c.data("library_create", kind="character", name="Bella Rose", description="a young cartoon heroine")["id"]
        voice = c.data("voice_save", asset_id=bob, voice_id=pick["voice_id"], public_owner_id=pick["public_owner_id"], name=pick["name"])
        self.assertEqual((voice["voice_id"], voice["name"]), (pick["voice_id"], "Lyra - Character"))
        self.assertEqual(c.data("library_get", asset_id=bob)["voice"]["voice_id"], pick["voice_id"])
        self.assertEqual([v["voice_id"] for v in c.data("voices_list", search="Lyra")["voices"]], [pick["voice_id"]])
        self.assertTrue(c.data("voices_list", library=True, search="Lyra")["voices"][0]["in_account"])
        # a library voice without its owner is not guessed at
        lost = c.call("voice_save", asset_id=bob, voice_id=found["voices"][1]["voice_id"])
        self.assertTrue(lost["isError"])
        self.assertIn("public_owner_id", lost["content"][0]["text"])

    def test_voice_design_gives_previews_for_the_person_to_audition(self):
        c = self.mcp
        bob = c.data("library_create", kind="character", name="Old Sailor", description="weathered")["id"]
        short = c.call("voice_design", description="too short")
        self.assertTrue(short["isError"])
        design = c.data("voice_design", description="A gruff old sailor with a west country accent, slow and warm", asset_id=bob)
        self.assertEqual(len(design["previews"]), 3)
        self.assertEqual(set(design["previews"][0]), {"index", "seconds"})
        self.assertTrue(design["design_id"].startswith("vdz_"))
        voice = c.data("voice_save", asset_id=bob, design_id=design["design_id"], index=2, name="Sailor")
        self.assertEqual(voice["name"], "Sailor")
        self.assertEqual(c.data("library_get", asset_id=bob)["voice"]["voice_id"], voice["voice_id"])

    def test_tools_are_named_in_the_guide_and_the_docs(self):
        guide = (ROOT / "animator" / "director_prompt.md").read_text()
        self.assertIn("## Sound", guide)
        for name in ("voices_list", "voice_save", "voice_design", "audio_cue_add", "audio_take", "audio_cue_update", "audio_quota"):
            self.assertIn(f"`{name}`", guide)
        docs = (ROOT / "docs" / "agents.md").read_text()
        for name in SOUND_TOOLS:
            self.assertIn(f"`{name}`", docs)
        self.assertLess(len(__import__("json").dumps([t["def"] for t in mcp.TOOLS.values()])), 60_000)


if __name__ == "__main__":
    unittest.main()
