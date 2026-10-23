"""Sound through the studio: scenes that share their sound, takes from cue to approval against the fake ElevenLabs (queue,
review policy, redo, allowance, pause, cancel, retry), voices, lip sync in the mannequin and the drawing prompts, the HTTP
routes and the person's reasons. No test spends a credit."""

import json
import math
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import numpy as np
from audio_helpers import SoundCase

from animator import audio, elevenlabs, guide, lipsync, scenes, server
from animator.errors import Forbidden, StudioError


class SceneSoundTest(SoundCase):
    def make_scene(self):
        bob, project, _shot, _cast = self.studio_with_bob()
        s = self.s
        sc = s.create_scene(project["id"], "Kitchen", 120)
        cam_b = s.add_camera(sc["id"], "B")
        s.set_cuts(sc["id"], [{"camera_id": sc["cameras"][0]["id"], "start": 0, "end": 60},
                              {"camera_id": cam_b["id"], "start": 60, "end": 120}])
        a, b = sorted(scenes.shots_of(s.store, sc["id"]), key=lambda x: x["scene"]["start"])
        s.add_cast(a["id"], bob["id"])
        return bob, sc, a, b

    def test_a_scenes_sound_is_shared_by_its_shots_in_scene_frames(self):
        s = self.s
        _bob, sc, a, b = self.make_scene()
        cue = s.add_cue(b["id"], "dialog", "Is anyone home?", start=10)  # frame 10 of the second shot
        self.assertEqual([c["start"] for c in s.scene(sc["id"])["audio"]], [70])  # frame 70 of the scene
        self.assertNotIn("audio", s.store.get("shots", b["id"]))  # a linked shot keeps no sound of its own
        self.assertEqual((s.audio_view(a["id"])["cues"][0]["id"], s.audio_view(a["id"])["cues"][0]["start"]), (cue["id"], 70))
        self.assertEqual(s.audio_view(b["id"])["cues"][0]["start"], 10)
        s.add_cue(b["id"], "sfx", "a thump", start=-30, length=12)  # before its shot starts, still inside the scene
        self.assertEqual(sorted(c["start"] for c in s.scene(sc["id"])["audio"]), [30, 70])
        for start in (-61, 61):
            with self.assertRaisesRegex(StudioError, "starts between frame"):
                s.add_cue(b["id"], "sfx", "outside", start=start)
        s.update_cue(a["id"], cue["id"], {"start": 80})  # edited from the other shot: edited for both
        self.assertEqual(s.audio_view(b["id"])["cues"][1]["start"], 20)
        # recutting the scene keeps its sound
        s.set_cuts(sc["id"], [{"camera_id": sc["cameras"][0]["id"], "start": 0, "end": 120}])
        self.assertEqual(len(s.scene(sc["id"])["audio"]), 2)

    def test_a_shot_turned_into_a_scene_takes_its_sound_along(self):
        _bob, _p, shot, _cast = self.studio_with_bob()
        self.s.add_cue(shot["id"], "music", "calm piano", 0)
        sc = self.s.scene_from_shot(shot["id"])
        self.assertEqual(len(sc["audio"]), 1)
        self.assertEqual(len(self.s.audio_view(shot["id"])["cues"]), 1)
        self.assertNotIn("audio", self.s.store.get("shots", shot["id"]))

    def test_cues_are_added_changed_and_removed(self):
        s = self.s
        _bob, _p, shot, cast = self.studio_with_bob()
        music = s.add_cue(shot["id"], "music", "tense strings", 12)
        self.assertEqual((music["length"], music["volume_db"]), (72 - 12, -14.0))  # to the end of the shot
        amb = s.add_cue(shot["id"], "ambience", "rain on a tin roof", 0)
        self.assertEqual((amb["loop"], amb["length"]), (True, 72))
        with self.assertRaisesRegex(StudioError, "cannot change kind"):
            s.update_cue(shot["id"], music["id"], {"kind": "sfx"})
        with self.assertRaisesRegex(StudioError, "volume_db"):
            s.update_cue(shot["id"], music["id"], {"volume_db": 99})
        self.assertEqual(s.update_cue(shot["id"], music["id"], {"volume_db": -20, "fade_in": 12, "text": "slow strings"})["fade_in"], 12)
        with self.assertRaisesRegex(StudioError, "no cast member"):
            s.add_cue(shot["id"], "dialog", "Hello", 0, cast_id="cst_nobody")
        line = s.add_cue(shot["id"], "dialog", "Hello", 0)
        self.assertEqual(line["cast_id"], cast["id"])
        s.add_cast(shot["id"], s.create_asset("character", "Ann", "a clerk")["id"])
        with self.assertRaisesRegex(StudioError, "who speaks"):  # two in the cast: which one says it?
            s.add_cue(shot["id"], "dialog", "Hello", 0)
        self.assertEqual(s.delete_cue(shot["id"], line["id"]), {"removed": line["id"]})
        self.assertEqual(sorted(c["kind"] for c in s.audio_view(shot["id"])["cues"]), ["ambience", "music"])
        self.assertEqual([c["kind"] for c in s.shot_summary(shot["id"])["audio"]], ["music", "ambience"])


class TakeFlowTest(SoundCase):
    def test_a_line_becomes_an_approved_take_with_lip_sync(self):
        s = self.s
        _bob, _p, shot, cast = self.studio_with_bob()
        cue = s.add_cue(shot["id"], "dialog", "Hello there. Nice to meet you.", 6, direction="softly, warm")
        self.assertEqual(cue["cast_id"], cast["id"])  # the only one in the cast speaks by default
        job = s.queue_take(shot["id"], cue["id"])[0]
        self.assertEqual((job["type"], job["status"], job["review_class"], job["cue_id"]), ("audio", "waiting", "audio", cue["id"]))
        self.drain()
        job = s._get("jobs", job["id"])
        self.assertEqual(job["status"], "review", job.get("error"))
        res = job["result"]["audio"]
        self.assertEqual(res["ext"], "mp3")
        self.assertAlmostEqual(res["seconds"], 1.4, delta=0.1)
        self.assertEqual(job["frozen"]["text"], "[softly] [warm] Hello there. Nice to meet you.")
        self.assertEqual((job["frozen"]["model"], job["frozen"]["voice"]["voice_id"]), ("eleven_v3", "voiceBella0000000001"))
        self.assertTrue(s.store.has_blob(res["blob"], "mp3"))
        self.assertIsNone(s.audio_view(shot["id"])["cues"][0]["take"])  # not heard until approved
        s.approve(job["id"])
        view = s.audio_view(shot["id"])["cues"][0]
        self.assertEqual((view["take"]["job"], view["takes_info"][0]["current"], view["stale"]), (job["id"], True, False))
        self.assertEqual(len(view["lipsync"]["frames"]), math.ceil(res["seconds"] * 24))
        self.assertEqual(view["end"], 6 + math.ceil(res["seconds"] * 24))
        self.assertEqual((view["speaker"], view["voice"]["name"][:5]), ("Bob", "Bella"))
        s.update_cue(shot["id"], cue["id"], {"text": "Hello again."})
        self.assertTrue(s.audio_view(shot["id"])["cues"][0]["stale"])
        events = s.bus.since(0, 10000)
        for kind in ("job.created", "job.queued", "job.running", "job.review", "job.approved", "shot.updated"):
            self.assertIn(kind, {e["type"] for e in events}, kind)
        done = [e for e in events if e["type"] == "job.approved"][-1]["data"]
        self.assertEqual((done["job_type"], done["cue_id"], done["audio_blob"]), ("audio", cue["id"], res["blob"]))
        self.assertTrue(any(a["kind"] == "audio" for a in s.list_agents()))  # the audio worker showed on its chip

    def test_a_line_needs_a_voice(self):
        _bob, _p, shot, _cast = self.studio_with_bob(voice=False)
        cue = self.s.add_cue(shot["id"], "dialog", "Hello", 0)
        with self.assertRaisesRegex(StudioError, "Bob has no voice yet"):
            self.s.queue_take(shot["id"], cue["id"])
        self.assertEqual(self.s.store.list("jobs", type="audio"), [])

    def test_composites_and_variants_speak_with_their_characters_voice(self):
        s = self.s
        bob, _p, _shot, _cast = self.studio_with_bob()
        uniform = s.create_asset("outfit", "Uniform", "navy")
        comp = s.create_composite("Bob in uniform", bob["id"], [uniform["id"]], request_sheet=False)
        variant = s.create_variant(comp["id"], "Bob, torn", "ripped", request_sheet=False)
        self.assertEqual(s.voice_of(variant["id"])[0]["voice_id"], "voiceBella0000000001")
        self.assertEqual(s.voice_of(uniform["id"]), (None, None))

    def test_who_may_approve_a_take(self):
        s = self.s
        _bob, _p, shot, _cast = self.studio_with_bob()
        cue = s.add_cue(shot["id"], "sfx", "a bell", 0, length=24)
        job = self.take(shot["id"], cue["id"], approve=False)[0]
        with self.assertRaises(Forbidden):
            s.approve(job["id"], by="claude")  # a director cannot hear it: the person decides by default
        s.update_settings({"review_policy": {**s.settings()["review_policy"], "audio": "agent"}})
        s.approve(job["id"], by="claude")
        self.assertEqual(s.audio_view(shot["id"])["cues"][0]["take"]["job"], job["id"])
        s.update_settings({"review_policy": {"reference": "human", "key": "human", "inbetween": "agent", "background": "human",
                                             "audio": "auto"}})
        again = s.queue_take(shot["id"], cue["id"])[0]
        self.drain()
        self.assertEqual(s._get("jobs", again["id"])["status"], "approved")
        self.assertEqual(s._get("jobs", again["id"])["review"]["by"], "auto")

    def test_a_policy_stored_before_audio_existed_still_has_the_audio_class(self):
        self.s.store.put("settings", {"id": "studio", "review_policy": {"reference": "auto", "key": "auto"}})
        policy = self.s.settings()["review_policy"]
        self.assertEqual((policy["reference"], policy["inbetween"], policy["audio"]), ("auto", "agent", "human"))

    def test_rejecting_with_a_note_makes_a_new_take_from_it(self):
        s = self.s
        _bob, _p, shot, _cast = self.studio_with_bob()
        cue = s.add_cue(shot["id"], "dialog", "I told you so.", 0, direction="angry")
        first = self.take(shot["id"], cue["id"], approve=False)[0]
        out = s.reject(first["id"], "calmer, slower", "user", regenerate=True)
        self.drain()
        second = s._get("jobs", out["retry"])
        self.assertEqual((second["status"], second["attempt"], second["previous"]), ("review", 2, first["id"]))
        self.assertEqual(second["frozen"]["text"], "[angry] [calmer] [slower] I told you so.")
        self.assertEqual(s._get("jobs", first["id"])["status"], "rejected")
        self.assertEqual(s.audio_view(shot["id"])["cues"][0]["takes"], [first["id"], second["id"]])
        redo = s.redraw(second["id"], "louder")
        self.assertEqual((redo["attempt"], redo["cue_id"], redo["type"]), (3, cue["id"], "audio"))

    def test_alternatives_and_going_back_to_an_earlier_take(self):
        s = self.s
        _bob, _p, shot, _cast = self.studio_with_bob()
        cue = s.add_cue(shot["id"], "sfx", "a bell rings", 0, length=24)
        jobs = self.take(shot["id"], cue["id"], count=3, approve=False)
        self.assertEqual(len(jobs), 3)
        self.assertEqual({j["status"] for j in jobs}, {"review"})
        s.use_take(shot["id"], cue["id"], jobs[1]["id"])  # choosing a take in review approves it
        self.assertEqual(s._get("jobs", jobs[1]["id"])["status"], "approved")
        s.use_take(shot["id"], cue["id"], jobs[2]["id"])
        cue_now = s.audio_view(shot["id"])["cues"][0]
        self.assertEqual((cue_now["take"]["job"], [h["job"] for h in cue_now["history"]]), (jobs[2]["id"], [jobs[1]["id"]]))
        s.use_take(shot["id"], cue["id"], jobs[1]["id"])  # an earlier approved take comes back
        self.assertEqual(s.audio_view(shot["id"])["cues"][0]["take"]["job"], jobs[1]["id"])
        s.reject(jobs[0]["id"])
        with self.assertRaisesRegex(StudioError, "only a take in review or an approved one"):
            s.use_take(shot["id"], cue["id"], jobs[0]["id"])  # rejected takes never come back
        other = s.add_cue(shot["id"], "sfx", "a different sound", 30, length=12)
        elsewhere = self.take(shot["id"], other["id"], approve=False)[0]
        with self.assertRaisesRegex(StudioError, "not a take of this cue"):
            s.use_take(shot["id"], cue["id"], elsewhere["id"])

    def test_the_monthly_allowance_holds_takes_back(self):
        s = self.s
        _bob, _p, shot, _cast = self.studio_with_bob()
        line = "x" * 40
        cue = s.add_cue(shot["id"], "dialog", line, 0)
        s.update_settings({"elevenlabs_month_chars": 100})
        self.take(shot["id"], cue["id"])  # 40 of 100
        self.assertEqual(s.audio_usage()["chars"], 40)
        self.take(shot["id"], cue["id"])  # 80
        with self.assertRaisesRegex(StudioError, "allowance is used up: 80 of 100"):
            s.queue_take(shot["id"], cue["id"])
        self.assertEqual(s.audio_quota(live=False)["usage"]["remaining"], 20)
        old = s.store.list("jobs", type="audio")[0]  # the allowance is a month's: last month's spending does not count
        old["created"] -= 40 * 86400
        s.store.put("jobs", old)
        self.assertEqual((s.audio_usage()["chars"], s.audio_usage()["takes"]), (40, 1))
        s.update_settings({"elevenlabs_month_chars": 0})  # 0 = no cap
        s.queue_take(shot["id"], cue["id"])

    def test_sound_can_be_switched_off_and_the_queue_paused(self):
        s = self.s
        _bob, _p, shot, _cast = self.studio_with_bob()
        cue = s.add_cue(shot["id"], "sfx", "a click", 0, length=12)
        s.update_settings({"audio_enabled": False})
        with self.assertRaisesRegex(StudioError, "switched off"):
            s.queue_take(shot["id"], cue["id"])
        s.update_settings({"audio_enabled": True, "queue_paused": True})
        job = s.queue_take(shot["id"], cue["id"])[0]
        self.engine._tick()
        self.assertEqual(s._get("jobs", job["id"])["status"], "queued")  # prepared, held like the images
        self.assertEqual([r for r in self.fake.requests if r["method"] == "POST"], [])  # nothing was asked for yet
        s.update_settings({"queue_paused": False})
        self.drain()
        self.assertEqual(s._get("jobs", job["id"])["status"], "review")

    def test_only_the_person_changes_the_sound_settings(self):
        s = self.s
        for key, value in (("audio_enabled", False), ("elevenlabs_host", "evil"), ("elevenlabs_url", "http://x"),
                           ("elevenlabs_month_chars", 1), ("tts_model", "eleven_v4"), ("audio_workers", 3)):
            with self.assertRaises(Forbidden):
                s.update_settings({key: value}, "claude")
        for bad in ({"elevenlabs_host": "-oProxyCommand=x"}, {"elevenlabs_host": "a b"}, {"audio_format": "pcm_44100"},
                    {"elevenlabs_url": "file:///etc"}, {"audio_workers": 99}, {"elevenlabs_month_chars": -5}):
            with self.assertRaises(StudioError):
                s.update_settings(bad)
        self.assertEqual(s.update_settings({"tts_model": "eleven_v4", "audio_workers": 3})["audio_workers"], 3)

    def test_takes_run_on_their_own_pool_and_can_be_cancelled(self):
        s = self.s
        _bob, _p, shot, _cast = self.studio_with_bob()
        started, release = [], threading.Event()

        class Slow:
            def __init__(self, cancel):
                self.cancel = cancel

            def generate(self, frozen):
                started.append(frozen["text"])
                while not release.is_set():
                    if self.cancel.is_set():
                        raise elevenlabs.ElevenLabsError("Cancelled")
                    release.wait(0.05)
                return {"audio": audio_bytes(), "ext": "mp3", "cost": 10}

        from fake_elevenlabs import tone

        def audio_bytes():
            return tone(0.5, 440, "mp3_44100_128")

        self.engine.audio_worker_factory = lambda slot, cancel: Slow(cancel)
        s.update_settings({"audio_workers": 1})
        a = s.add_cue(shot["id"], "sfx", "first sound", 0, length=12)
        b = s.add_cue(shot["id"], "sfx", "second sound", 20, length=12)
        ja, jb = s.queue_take(shot["id"], a["id"])[0], s.queue_take(shot["id"], b["id"])[0]
        self.engine._tick()
        for _ in range(100):
            if started:
                break
            threading.Event().wait(0.02)
        self.assertEqual(len([r for r in self.engine.running.values() if r[0].startswith("audio-")]), 1)
        self.assertEqual({s._get("jobs", j["id"])["status"] for j in (ja, jb)}, {"running", "queued"})
        running = next(j for j in (ja, jb) if s._get("jobs", j["id"])["status"] == "running")
        s.cancel(running["id"])
        for _ in range(100):
            if not self.engine.running:
                break
            threading.Event().wait(0.02)
        self.assertEqual(s._get("jobs", running["id"])["status"], "cancelled")
        release.set()
        self.drain()
        other = jb if running["id"] == ja["id"] else ja
        self.assertEqual(s._get("jobs", other["id"])["status"], "review")

    def test_a_busy_service_is_retried_and_a_refusal_is_reported(self):
        s = self.s
        _bob, _p, shot, _cast = self.studio_with_bob()
        cue = s.add_cue(shot["id"], "sfx", "a drip", 0, length=12)
        self.fake.mode = "rate_limit_once"
        job = self.take(shot["id"], cue["id"], approve=False)[0]
        self.assertEqual(job["status"], "review")
        self.assertTrue(any("Retrying after a transient" in e["message"] for e in job["events"]))
        self.fake.mode = "quota"
        job = s.queue_take(shot["id"], cue["id"])[0]
        self.drain()
        job = s._get("jobs", job["id"])
        self.assertEqual(job["status"], "failed")
        self.assertIn("credits remaining", job["error"])
        self.fake.mode = "ok"
        s.retry(job["id"])
        self.drain()
        self.assertEqual(s._get("jobs", job["id"])["status"], "review")

    def test_sound_effects_and_music_ask_for_what_the_cue_says(self):
        s = self.s
        _bob, _p, shot, _cast = self.studio_with_bob()
        sfx = s.add_cue(shot["id"], "sfx", "a heavy wooden door slams", 10, length=36, direction="in a stone hallway")
        amb = s.add_cue(shot["id"], "ambience", "rain on a roof", 0, length=48)
        music = s.add_cue(shot["id"], "music", "slow tense strings", 0, length=24 * 10, volume_db=-18)
        for cue in (sfx, amb, music):
            self.take(shot["id"], cue["id"])
        posted = {r["path"]: r["body"] for r in self.fake.requests if r["method"] == "POST"}
        bodies = [r["body"] for r in self.fake.requests if r["path"] == "/v1/sound-generation"]
        self.assertEqual(bodies[0], {"text": "a heavy wooden door slams. in a stone hallway.", "duration_seconds": 1.5})
        self.assertEqual(bodies[1], {"text": "rain on a roof.", "duration_seconds": 2.0, "loop": True})
        self.assertEqual(posted["/v1/music"], {"prompt": "slow tense strings.", "music_length_ms": 10000,
                                              "force_instrumental": True})
        self.assertEqual([c["take"]["seconds"] > 0 for c in s.audio_view(shot["id"])["cues"]], [True] * 3)
        with self.assertRaisesRegex(StudioError, "1000 characters"):
            s.add_cue(shot["id"], "sfx", "x" * 1001, 0)

    def test_a_song_is_made_from_its_composition_plan(self):
        """An opening song with sections, styles and lyrics: the plan is sent as it is (no prompt beside it), the take is
        as long as its sections, and it is a vocal piece because it has lines."""
        s = self.s
        _bob, _p, shot, _cast = self.studio_with_bob()
        plan = {"positive_global_styles": ["anime opening", "J-rock", "techno"], "negative_global_styles": ["lo-fi"],
                "sections": [{"section_name": "Intro", "positive_local_styles": ["koto riff"], "duration_ms": 8000},
                             {"section_name": "Chorus", "duration_ms": 12000,
                              "lines": ["Root and Relay 走れ 走れ", "Remember us before they count us"]}]}
        cue = s.add_cue(shot["id"], "music", "RELAY // ROOT, the opening song", 0, plan=plan)
        self.assertEqual(cue["plan"]["sections"][1]["lines"][0], "Root and Relay 走れ 走れ")
        job = self.take(shot["id"], cue["id"], approve=False)[0]
        self.assertEqual((job["frozen"]["length_ms"], job["frozen"]["instrumental"]), (20000, False))
        body = [r["body"] for r in self.fake.requests if r["path"] == "/v1/music"][-1]
        self.assertEqual(set(body), {"composition_plan"})
        self.assertEqual([x["duration_ms"] for x in body["composition_plan"]["sections"]], [8000, 12000])
        self.assertEqual(body["composition_plan"]["sections"][0]["lines"], [])
        for bad, why in (({"sections": []}, "at least one section"),
                         ({"sections": [{"duration_ms": 500}]}, "3000-120000"),
                         ({"sections": [{"duration_ms": 5000}]}, "10000-300000")):
            with self.assertRaisesRegex(StudioError, why):
                s.update_cue(shot["id"], cue["id"], {"plan": bad})
        with self.assertRaisesRegex(StudioError, "only music"):
            s.add_cue(shot["id"], "sfx", "a door", 0, plan=plan)

    def test_a_model_with_no_timestamps_still_records_the_line(self):
        s = self.s
        _bob, _p, shot, _cast = self.studio_with_bob()
        self.fake.mode = "no_timestamps"
        cue = s.add_cue(shot["id"], "dialog", "Well hello there", 0)
        job = self.take(shot["id"], cue["id"], approve=True)[0]
        self.assertIsNone(s._get("jobs", job["id"])["result"]["audio"]["alignment"])
        view = s.audio_view(shot["id"])["cues"][0]
        self.assertTrue(view["lipsync"]["estimated"])
        self.assertGreater(sum(1 for f in view["lipsync"]["frames"] if f != "rest"), 5)

    def test_a_model_that_does_not_read_tags_gets_none(self):
        s = self.s
        s.update_settings({"tts_model": "eleven_multilingual_v2"})
        _bob, _p, shot, _cast = self.studio_with_bob()
        cue = s.add_cue(shot["id"], "dialog", "Hello", 0, direction="whispering")
        job = self.take(shot["id"], cue["id"], approve=False)[0]
        self.assertEqual(job["frozen"]["text"], "Hello")
        body = [r["body"] for r in self.fake.requests if "with-timestamps" in r["path"]][0]
        self.assertEqual(body["model_id"], "eleven_multilingual_v2")


class VoiceTest(SoundCase):
    def test_voices_are_listed_designed_and_given_to_characters(self):
        s = self.s
        bob = s.create_asset("character", "Bob", "courier")
        page = s.list_voices(limit=2)
        self.assertEqual((len(page["voices"]), page["has_more"]), (2, True))
        self.assertEqual(set(page["voices"][0]), {"voice_id", "name", "category", "description", "labels", "preview_url"})
        assigned = s.assign_voice(bob["id"], "voiceRoger0000000002")
        self.assertEqual((assigned["voice"]["name"][:5], assigned["voice"]["settings"]["stability"], assigned["voice"]["model"]),
                         ("Roger", 0.5, ""))
        self.assertEqual(s.asset(bob["id"])["voice"]["voice_id"], "voiceRoger0000000002")
        design = s.design_voice("A gruff old sailor with a west country accent, slow and warm", asset_id=bob["id"])
        self.assertEqual(len(design["previews"]), 3)
        self.assertTrue(all(s.store.has_blob(p["blob"], p["ext"]) for p in design["previews"]))
        self.assertEqual([d["id"] for d in s.voice_designs(bob["id"])], [design["id"]])
        kept = s.assign_voice(bob["id"], design_id=design["id"], index=1, name="Old Sailor",
                              settings={"stability": 1.0, "speed": 0.9})
        self.assertEqual((kept["voice"]["name"], kept["voice"]["settings"]["stability"], kept["voice"]["settings"]["speed"]),
                         ("Old Sailor", 1.0, 0.9))
        self.assertEqual(s.voice_design(design["id"])["saved"], {"1": kept["voice"]["voice_id"]})
        self.assertEqual(self.fake.voice_slots, 6)
        self.fake.voice_slots = 30
        with self.assertRaisesRegex(StudioError, "no free voice slot"):
            s.assign_voice(bob["id"], design_id=design["id"], index=0)
        self.assertNotIn("voice", s.clear_voice(bob["id"]))

    def test_a_recast_withdraws_the_takes_waiting_in_the_old_voice(self):
        """The person is never asked to judge a performance in a voice no character has any longer; approved takes stay,
        and a voice another character still speaks with keeps its takes."""
        s = self.s
        bob, _p, shot, _cast = self.studio_with_bob()
        a = s.add_cue(shot["id"], "dialog", "First line.", 0)
        b = s.add_cue(shot["id"], "dialog", "Second line.", 40)
        ja, jb = s.queue_take(shot["id"], a["id"])[0], s.queue_take(shot["id"], b["id"])[0]
        self.drain()
        s.approve(ja["id"])
        ann = s.create_asset("character", "Ann", "friend")
        s.assign_voice(ann["id"], "voiceBella0000000001")            # Bob's voice, Ann's as well
        self.assertEqual(s.assign_voice(bob["id"], "voiceRoger0000000002")["retired"], 0)
        self.assertEqual(s._get("jobs", jb["id"])["status"], "review")
        out = s.assign_voice(ann["id"], "voiceRoger0000000002")      # now nobody speaks with Bella
        self.assertEqual(out["retired"], 1)
        self.assertEqual([s._get("jobs", j["id"])["status"] for j in (ja, jb)], ["approved", "cancelled"])
        self.assertIn("1 take in the old voice withdrawn", [e for e in s.bus.since(0, 10000) if e["type"] == "voice.assigned"][-1]["message"])
        jc = s.queue_take(shot["id"], b["id"])[0]
        self.drain()
        s.clear_voice(bob["id"]), s.clear_voice(ann["id"])
        self.assertEqual(s._get("jobs", jc["id"])["status"], "cancelled")

    def test_bad_voice_requests_are_explained(self):
        s = self.s
        bob = s.create_asset("character", "Bob", "courier")
        outfit = s.create_asset("outfit", "Hat", "a hat")
        for call, pattern in ((lambda: s.design_voice("too short"), "20 to 1000"),
                              (lambda: s.design_voice("x" * 30, text="short sample"), "100 to 1000"),
                              (lambda: s.assign_voice(bob["id"]), "give a voice_id"),
                              (lambda: s.assign_voice(bob["id"], "voiceNobody0000000000"), "no voice with that id"),
                              (lambda: s.assign_voice(outfit["id"], "voiceRoger0000000002"), "only characters speak"),
                              (lambda: s.update_asset(bob["id"], {"voice": {"voice_id": "abc"}}), "voice_id is an ElevenLabs"),
                              (lambda: s.update_asset(bob["id"], {"voice": {"voice_id": "voiceRoger0000000002",
                                                                            "settings": {"speed": 3}}}), "speed is between")):
            with self.assertRaisesRegex(StudioError, pattern):
                call()
        self.fake.mode = "bad_key"
        with self.assertRaisesRegex(StudioError, "refused the API key") as cm:
            s.list_voices()
        self.assertEqual(cm.exception.status, 502)  # the service said no: not the caller's mistake

    def test_the_voice_library_is_searched_in_the_librarys_words(self):
        s = self.s
        page = s.voice_library(gender="woman", age="Young", use_case="Characters & Animation", language="English", category="Professional",
                               limit=2)
        self.assertEqual((page["total"], page["has_more"], page["next_page_token"]), (3, True, "1"))
        self.assertEqual([v["name"].split()[0] for v in page["voices"]], ["Lyra", "Ruby"])
        query = [r for r in self.fake.requests if r["path"] == "/v1/shared-voices"][-1]["query"]
        self.assertEqual((query["gender"], query["age"], query["use_cases"], query["language"], query["category"], query["page_size"]),
                         ("female", "young", "characters_animation", "en", "professional", "2"))
        rest = s.voice_library(gender="female", age="young", use_case="characters_animation", language="en", category="professional",
                               limit=2, page_token=page["next_page_token"])
        self.assertEqual(([v["name"].split()[0] for v in rest["voices"]], rest["has_more"], rest["next_page_token"]), (["Mina"], False, None))
        self.assertEqual(s.voice_library(search="nobody sounds like this")["voices"], [])   # nothing matches: an empty page

    def test_a_library_voice_is_added_to_the_account_and_given_to_a_character_in_one_step(self):
        s = self.s
        bob, ann, carl = (s.create_asset("character", n, "a character") for n in ("Bob", "Ann", "Carl"))
        lyra, ruby = s.voice_library(gender="female", use_case="characters_animation", language="en", limit=2)["voices"]
        seen = s.bus.seq
        out = s.assign_voice(bob["id"], lyra["voice_id"], name=lyra["name"], public_owner_id=lyra["public_owner_id"])
        self.assertTrue(out["added"])
        voice = out["voice"]
        self.assertEqual((voice["voice_id"], voice["name"], voice["model"]), (lyra["voice_id"], "Lyra - Character", ""))
        self.assertEqual((voice["description"], voice["preview_url"], voice["settings"]["stability"]),
                         ("A great voice for a female character.", lyra["preview_url"], 0.5))
        self.assertEqual(s.asset(bob["id"])["voice"]["voice_id"], lyra["voice_id"])
        adds = [r for r in self.fake.requests if r["path"].startswith("/v1/voices/add/")]
        self.assertEqual([(r["path"].split("/")[-2:], r["body"]) for r in adds],
                         [([lyra["public_owner_id"], lyra["voice_id"]], {"new_name": "Lyra - Character"})])   # added first, once
        mine = [v for v in s.list_voices(limit=100)["voices"] if v["voice_id"] == lyra["voice_id"]]
        self.assertEqual([v["name"] for v in mine], ["Lyra - Character"])   # now one of the account's own voices
        self.assertTrue(s.voice_library(search="Lyra")["voices"][0]["in_account"])
        event = [e for e in s.bus.since(seen) if e["type"] == "voice.assigned"][-1]
        self.assertEqual((event["data"]["added"], event["data"]["voice_id"], "added to the ElevenLabs account" in event["message"]),
                         (True, lyra["voice_id"], True))
        # the account holds it now: another character takes the same voice and nothing is added a second time
        again = s.assign_voice(ann["id"], lyra["voice_id"], public_owner_id=lyra["public_owner_id"])
        self.assertEqual((again["added"], again["voice"]["name"]), (False, "Lyra - Character"))
        self.assertEqual(len([r for r in self.fake.requests if r["path"].startswith("/v1/voices/add/")]), 1)
        # no name given (or only blanks): the voice joins the account under the character's name
        out = s.assign_voice(carl["id"], ruby["voice_id"], name="   ", public_owner_id=ruby["public_owner_id"], settings={"speed": 0.9})
        self.assertEqual((out["added"], out["voice"]["name"], out["voice"]["settings"]["speed"]), (True, "Carl", 0.9))
        self.assertEqual([r["body"] for r in self.fake.requests if r["path"].startswith("/v1/voices/add/")][-1], {"new_name": "Carl"})

    def test_bad_library_requests_are_explained(self):
        s = self.s
        bob = s.create_asset("character", "Bob", "courier")
        lyra = s.voice_library(search="Lyra")["voices"][0]
        for call, pattern in ((lambda: s.voice_library(age="ancient"), r"age is young, middle_aged or old \(not 'ancient'\)"),
                              (lambda: s.voice_library(gender="robot"), "gender is male, female or neutral"),
                              (lambda: s.voice_library(use_case="poetry"), "use_case is characters_animation"),
                              (lambda: s.voice_library(category="cheap"), "category is professional, high_quality or famous"),
                              (lambda: s.voice_library(language="klingon!"), "language is a code such as en"),
                              (lambda: s.voice_library(limit="lots"), "limit is a number of voices"),
                              (lambda: s.voice_library(page_token="-3"), "page_token is the next_page_token"),
                              (lambda: s.assign_voice(bob["id"], public_owner_id=lyra["public_owner_id"]), "needs its voice_id too"),
                              (lambda: s.assign_voice(bob["id"], "short", public_owner_id=lyra["public_owner_id"]),
                               "voice_id of a Voice Library voice"),
                              (lambda: s.assign_voice(bob["id"], lyra["voice_id"], public_owner_id="not valid!"),
                               "public_owner_id of a Voice Library voice"),
                              (lambda: s.assign_voice(bob["id"], lyra["voice_id"]), "also needs its public_owner_id")):
            with self.assertRaisesRegex(StudioError, pattern):
                call()
        # a voice the library does not have under that owner: the service's own words, as a failure of the service
        with self.assertRaisesRegex(StudioError, "could not be added to the ElevenLabs account.*voice_not_found") as cm:
            s.assign_voice(bob["id"], lyra["voice_id"], public_owner_id="f" * 64)
        self.assertEqual(cm.exception.status, 502)
        # a plan whose account cannot add library voices
        self.fake.library_closed = True
        with self.assertRaisesRegex(StudioError, "could not be added to the ElevenLabs account.*Free users cannot add") as cm:
            s.assign_voice(bob["id"], lyra["voice_id"], public_owner_id=lyra["public_owner_id"])
        self.assertEqual(cm.exception.status, 502)
        self.assertNotIn("voice", s.asset(bob["id"]))   # nothing was given to the character
        self.fake.library_closed = False
        # the service refusing the key, and sound switched off
        self.fake.mode = "bad_key"
        with self.assertRaisesRegex(StudioError, "refused the API key") as cm:
            s.voice_library()
        self.assertEqual(cm.exception.status, 502)
        self.fake.mode = "ok"
        s.update_settings({"audio_enabled": False})
        with self.assertRaisesRegex(StudioError, "Sound is switched off"):
            s.voice_library()
        with self.assertRaisesRegex(StudioError, "Sound is switched off"):
            s.assign_voice(bob["id"], lyra["voice_id"], public_owner_id=lyra["public_owner_id"])

    def test_the_allowance_counts_voice_designs(self):
        s = self.s
        s.update_settings({"elevenlabs_month_chars": 150})
        s.design_voice("A calm, friendly young woman with a soft american accent", text="s" * 120)
        self.assertEqual(s.audio_usage()["chars"], 120)
        with self.assertRaisesRegex(StudioError, "allowance is used up"):
            s.design_voice("A calm, friendly young woman with a soft american accent", text="s" * 120)

    def test_quota_shows_the_studio_and_the_account(self):
        q = self.s.audio_quota()
        self.assertEqual((q["enabled"], q["host"], q["elevenlabs"]["limit"], q["elevenlabs"]["remaining"], q["usage"]["cap"]),
                         (True, "local", 100000, 99000, 0))
        self.fake.mode = "bad_key"
        self.assertIn("refused the API key", self.s.audio_quota()["elevenlabs"]["error"])
        self.assertNotIn("elevenlabs", self.s.audio_quota(live=False))
        self.assertEqual(self.s.overview()["audio"]["workers"], 2)


class LipSyncInPicturesTest(SoundCase):
    def speaking_shot(self):
        s = self.s
        _bob, _p, shot, cast = self.studio_with_bob(width=640, height=360)
        s.set_camera3d_key(shot["id"], 0, pos=[0, 1.55, 1.1], target=[0, 1.52, 0], fov=30)  # a close-up of the face
        cue = s.add_cue(shot["id"], "dialog", "Oh what a wonderful morning", 2)
        self.take(shot["id"], cue["id"])
        view = s.audio_view(shot["id"])["cues"][0]
        return shot, cast, view

    def test_the_mannequin_opens_its_mouth_while_it_speaks(self):
        shot, cast, view = self.speaking_shot()
        frames = view["lipsync"]["frames"]
        self.assertTrue(set(frames) - {"rest"})
        shape = next(f for f in ("wide", "round", "ee") if f in frames)
        at = view["start"] + frames.index(shape)
        resolved = self.s.shot(shot["id"])
        self.assertEqual(audio.mouth_at(resolved, cast["id"], at), shape)
        self.assertIsNone(audio.mouth_at(resolved, cast["id"], 0))                      # before the line
        self.assertIsNone(audio.mouth_at(resolved, cast["id"], view["end"] + 5))        # after it
        size = (640, 360)
        speaking = np.asarray(guide.render_pose_guide(resolved, at, size=size)).astype(int)
        quiet = np.asarray(guide.render_pose_guide({**resolved, "audio": []}, at, size=size)).astype(int)
        diff = np.abs(speaking - quiet).sum(axis=2) > 30
        self.assertGreater(int(diff.sum()), 25)  # the mouth changed some pixels...
        ys, xs = np.nonzero(diff)
        self.assertLess(ys.max() - ys.min(), 60)  # ...in one small place: the face
        # a frame without a spoken sound is the picture the mannequin always had
        a = np.asarray(guide.render_pose_guide(resolved, 0, size=size))
        b = np.asarray(guide.render_pose_guide({**resolved, "audio": []}, 0, size=size))
        self.assertTrue((a == b).all())

    def test_the_drawing_prompt_names_the_mouth_shape_of_the_frame(self):
        shot, cast, view = self.speaking_shot()
        s = self.s
        frames = view["lipsync"]["frames"]
        loud = next(i for i, f in enumerate(frames) if f != "rest")
        job = s.request_key(shot["id"], cast["layer_id"], view["start"] + loud)
        prompt = s.freeze(job)["prompt"]
        self.assertIn("Mouth (lip sync", prompt)
        self.assertIn(lipsync.phrase(frames[loud]), prompt)
        silent = s.freeze(s.request_key(shot["id"], cast["layer_id"], 0))["prompt"]
        self.assertNotIn("Mouth (lip sync", silent)


class RoutesTest(SoundCase):
    def setUp(self):
        super().setUp()
        server.Handler.studio = self.s
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def call(self, method, path, body=None, agent=None, why=None):
        headers = {"Content-Type": "application/json", **({"X-Animator-Agent": agent} if agent else {}),
                   **({"X-Animator-Why": why} if why else {})}
        req = Request(self.base + path, json.dumps(body).encode() if body is not None else None, headers, method=method)
        try:
            with urlopen(req) as r:
                return r.status, json.loads(r.read() or b"null")
        except HTTPError as e:
            try:
                return e.code, json.loads(e.read())
            finally:
                e.close()

    def test_cues_takes_and_the_persons_reasons(self):
        _bob, _p, shot, cast = self.studio_with_bob()
        sid = shot["id"]
        code, body = self.call("POST", f"/api/shots/{sid}/audio", {"kind": "dialog", "text": "Hello", "start": 4})
        self.assertEqual(code, 428)  # the person's edit of a shot's sound says why, like any other edit
        why = "Bob greets the visitor"
        code, cue = self.call("POST", f"/api/shots/{sid}/audio", {"kind": "dialog", "text": "Hello", "start": 4}, why=why)
        self.assertEqual((code, cue["cast_id"]), (200, cast["id"]))
        self.assertEqual(self.call("PATCH", f"/api/shots/{sid}/audio/{cue['id']}", {"volume_db": -3})[0], 428)
        self.assertEqual(self.call("PATCH", f"/api/shots/{sid}/audio/{cue['id']}", {"volume_db": -3}, why=why)[1]["volume_db"], -3)
        self.assertEqual(self.call("POST", f"/api/shots/{sid}/audio", {"kind": "dialog", "text": "Hi"}, agent="claude")[0], 200)
        action = self.s.recent_actions()[-1]
        self.assertEqual((action["by"], action["why"]), ("user", why))  # the director reads it next turn
        code, jobs = self.call("POST", f"/api/shots/{sid}/audio/{cue['id']}/take", {"count": 2})  # asking for takes needs no reason
        self.assertEqual((code, len(jobs)), (200, 2))
        self.drain()
        code, review = self.call("GET", "/api/review")
        self.assertEqual({j["type"] for j in review}, {"audio"})
        self.assertEqual(self.call("GET", "/api/jobs?type=audio")[1][0]["cue_id"], cue["id"])
        self.assertEqual(self.call("GET", "/api/jobs?type=reference_view")[1], [])
        self.assertEqual(self.call("POST", f"/api/jobs/{jobs[0]['id']}/approve", agent="claude")[0], 403)
        self.assertEqual(self.call("POST", f"/api/jobs/{jobs[0]['id']}/approve")[1]["status"], "approved")
        code, view = self.call("GET", f"/api/shots/{sid}/audio")
        self.assertEqual(code, 200)
        first = [c for c in view["cues"] if c["id"] == cue["id"]][0]
        self.assertEqual((first["take"]["job"], len(first["takes_info"]), first["voice"]["name"][:5]), (jobs[0]["id"], 2, "Bella"))
        blob, ext = first["take"]["blob"], first["take"]["ext"]
        with urlopen(f"{self.base}/blobs/{blob}.{ext}") as r:
            self.assertEqual(r.headers["Content-Type"], "audio/mpeg")
        self.assertEqual(self.call("POST", f"/api/shots/{sid}/audio/{cue['id']}/use", {"job_id": jobs[1]["id"]}, agent="claude")[0], 403)
        self.assertEqual(self.call("DELETE", f"/api/shots/{sid}/audio/{cue['id']}")[0], 428)
        self.assertEqual(self.call("DELETE", f"/api/shots/{sid}/audio/{cue['id']}", why=why)[1], {"removed": cue["id"]})
        self.assertEqual(self.call("PATCH", f"/api/shots/{sid}/audio/cue_nope", {"loop": True}, why=why)[0], 404)

    def test_the_voice_library_routes(self):
        bob = self.s.create_asset("character", "Bob", "courier")
        base = "/api/voices/library?use_case=characters_animation&age=young&gender=female&category=professional&limit=2"
        code, page = self.call("GET", base)
        self.assertEqual((code, page["total"], page["has_more"], page["next_page_token"]), (200, 4, True, "1"))
        self.assertEqual([v["name"].split()[0] for v in page["voices"]], ["Lyra", "Ruby"])
        self.assertEqual(set(page["voices"][0]), {"voice_id", "public_owner_id", "name", "description", "gender", "age", "accent", "language",
                                                   "use_case", "category", "preview_url", "cloned_by_count", "descriptive", "in_account"})
        code, rest = self.call("GET", f"{base}&page_token={page['next_page_token']}")
        self.assertEqual((code, [v["name"].split()[0] for v in rest["voices"]], rest["has_more"]), (200, ["Mina", "Zofia"], False))
        code, err = self.call("GET", "/api/voices/library?age=ancient")
        self.assertEqual(code, 400)
        self.assertIn("age is young, middle_aged or old", err["error"])
        self.assertEqual(self.call("GET", "/api/voices/library?limit=many")[0], 400)
        lyra = page["voices"][0]
        code, done = self.call("POST", f"/api/assets/{bob['id']}/voice",
                               {"voice_id": lyra["voice_id"], "public_owner_id": lyra["public_owner_id"], "name": lyra["name"]})
        self.assertEqual((code, done["added"], done["voice"]["name"], done["asset"]["voice"]["voice_id"]), (200, True, "Lyra - Character", lyra["voice_id"]))
        self.assertEqual(self.call("GET", "/api/voices/library?search=lyra")[1]["voices"][0]["in_account"], True)
        code, err = self.call("POST", f"/api/assets/{bob['id']}/voice", {"public_owner_id": lyra["public_owner_id"]})
        self.assertEqual(code, 400)
        self.fake.mode = "bad_key"
        self.assertEqual(self.call("GET", "/api/voices/library")[0], 502)

    def test_voices_quota_and_settings(self):
        bob = self.s.create_asset("character", "Bob", "courier")
        self.assertEqual(self.call("GET", "/api/voices?search=sarah&limit=5")[1]["voices"][0]["name"][:5], "Sarah")
        code, design = self.call("POST", "/api/voices/design", {"description": "A bright young woman, american accent, quick", "asset_id": bob["id"]})
        self.assertEqual((code, len(design["previews"])), (200, 3))
        self.assertEqual(self.call("GET", "/api/voices/designs")[1][0]["id"], design["id"])
        self.assertEqual(self.call("GET", f"/api/voices/designs/{design['id']}")[1]["description"][:8], "A bright")
        code, kept = self.call("POST", f"/api/assets/{bob['id']}/voice", {"design_id": design["id"], "index": 2, "name": "Bobbie"})
        self.assertEqual((code, kept["voice"]["name"]), (200, "Bobbie"))
        self.assertEqual(self.call("GET", f"/api/assets/{bob['id']}")[1]["voice"]["name"], "Bobbie")
        self.assertNotIn("voice", self.call("DELETE", f"/api/assets/{bob['id']}/voice")[1])
        self.assertEqual(self.call("POST", f"/api/assets/{bob['id']}/voice", {})[0], 400)
        code, quota = self.call("GET", "/api/audio/quota")
        self.assertEqual((code, quota["elevenlabs"]["tier"], quota["usage"]["designs"]), (200, "creator", 1))
        self.assertNotIn("elevenlabs", self.call("GET", "/api/audio/quota?live=0")[1])
        self.assertEqual(self.call("PATCH", "/api/settings", {"audio_enabled": False}, agent="claude")[0], 403)
        self.assertEqual(self.call("PATCH", "/api/settings", {"audio_enabled": False})[1]["audio_enabled"], False)
        self.assertEqual(self.call("GET", "/api/state")[1]["audio"]["enabled"], False)
        self.call("PATCH", "/api/settings", {"audio_enabled": True})
        self.fake.mode = "bad_key"
        self.assertEqual(self.call("GET", "/api/voices")[0], 502)


if __name__ == "__main__":
    unittest.main()
