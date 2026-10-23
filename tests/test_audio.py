"""Sound, the parts that stand alone: audio blobs, the ElevenLabs proxy and client against the fake server, the cue model,
lip sync. Nothing here touches the network or spends a credit."""

import json
import sys
import threading
import unittest
from unittest import mock
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from audio_helpers import SoundCase

from animator import audio, config, elevenlabs, lipsync, server
from animator.store import sniff_audio
from fake_elevenlabs import LIBRARY, FakeElevenLabs, tone


class StoreAudioTest(SoundCase):
    def test_audio_blobs_keep_their_real_extension(self):
        st = self.s.store
        mp3, wav = tone(0.5, 440, "mp3_44100_128"), tone(0.5, 440, "wav_44100")
        d1, e1 = st.put_audio(mp3)
        d2, e2 = st.put_audio(wav)
        self.assertEqual((e1, e2), ("mp3", "wav"))
        self.assertTrue(str(st.blob_path(d1, "mp3")).endswith(f"{d1}.mp3") and st.has_blob(d1, "mp3"))
        self.assertTrue(st.has_blob(d2, "wav") and not st.has_blob(d2, "mp3"))
        self.assertEqual(st.put_audio(mp3), (d1, "mp3"))  # content-addressed: the same take is the same blob
        with self.assertRaises(ValueError):
            st.put_audio(b"not audio at all")
        with self.assertRaises(ValueError):
            st.blob_path(d1, "exe")
        self.assertEqual((sniff_audio(b"ID3\x04" + bytes(20)), sniff_audio(b"\xff\xfb\x90\xc4"), sniff_audio(b"\x89PNG")),
                         ("mp3", "mp3", None))
        png = st.put_blob(b"\x89PNG\r\n\x1a\n" + bytes(8))  # images are unchanged
        self.assertTrue(str(st.blob_path(png)).endswith(f"{png}.png"))

    def test_blobs_are_served_with_their_content_type_and_ranges(self):
        st = self.s.store
        digest, _ = st.put_audio(tone(0.5, 440, "mp3_44100_128"))
        wav, _ = st.put_audio(tone(0.2, 440, "wav_44100"))
        png = st.put_blob(b"\x89PNG\r\n\x1a\n" + bytes(8))
        server.Handler.studio = self.s
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        httpd.daemon_threads = True
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        with urlopen(f"{base}/blobs/{digest}.mp3") as r:
            body = r.read()
            self.assertEqual((r.headers["Content-Type"], r.headers["Accept-Ranges"]), ("audio/mpeg", "bytes"))
        with urlopen(f"{base}/blobs/{wav}.wav") as r:
            self.assertEqual(r.headers["Content-Type"], "audio/wav")
        with urlopen(f"{base}/blobs/{png}.png") as r:
            self.assertEqual(r.headers["Content-Type"], "image/png")
        with urlopen(Request(f"{base}/blobs/{digest}.mp3", headers={"Range": "bytes=10-19"})) as r:
            self.assertEqual((r.status, r.read(), r.headers["Content-Range"]), (206, body[10:20], f"bytes 10-19/{len(body)}"))
        with urlopen(Request(f"{base}/blobs/{digest}.mp3", headers={"Range": "bytes=-5"})) as r:
            self.assertEqual(r.read(), body[-5:])
        for name, code in ((f"{digest}.ogg", 400), (f"{'0' * 64}.mp3", 404)):
            with self.assertRaises(HTTPError) as cm:
                urlopen(f"{base}/blobs/{name}")
            self.assertEqual(cm.exception.code, code)
            cm.exception.close()


class ProxyTest(SoundCase):
    def settings(self, **kw):
        return {**config.DEFAULT_SETTINGS, "elevenlabs_host": "local", "elevenlabs_keyfile": str(self.keys),
                "elevenlabs_url": self.fake.url, **kw}

    def test_the_command_and_stdin_carry_no_secret(self):
        seen = {}

        def runner(cmd, stdin, timeout, cancel):
            seen.update(cmd=cmd, stdin=stdin)
            return b'{"status": 200, "type": "application/json", "headers": {}, "length": 2}\n{}', b"", 0

        for host, here, expect in (("qinda", "qinda-top", ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "qinda", "python3", "-"]),
                                   ("local", "qinda-top", [sys.executable, "-"]),
                                   ("qinda", "qinda", [sys.executable, "-"])):   # on the key's own host: no ssh to itself
            with mock.patch("socket.gethostname", return_value=here):
                elevenlabs.Client(self.settings(elevenlabs_host=host), runner=runner).subscription()
            self.assertEqual(seen["cmd"], expect)
            self.assertTrue(seen["stdin"].startswith(elevenlabs.PROXY_SCRIPT.encode()))
            self.assertNotIn(self.fake.key.encode(), seen["stdin"] + " ".join(seen["cmd"]).encode())
        self.assertIn(b"user/subscription", __import__("base64").b64decode(seen["stdin"].split(b"run('")[1].split(b"'")[0]))
        # the ssh command is the person's setting
        elevenlabs.Client(self.settings(elevenlabs_host="box", ssh_command="ssh -i /k"), runner=runner).subscription()
        self.assertEqual(seen["cmd"][:3], ["ssh", "-i", "/k"])

    def test_the_proxy_reads_the_key_file_and_calls_the_api(self):
        sub = elevenlabs.Client(self.settings()).subscription()
        self.assertEqual((sub["tier"], sub["character_limit"]), ("creator", 100000))
        self.assertTrue(all(r["key_ok"] for r in self.fake.requests))  # the right line of the env file: exact name, last wins
        self.keys.write_text("export ELEVENLABS_API_KEY='old'\n# ELEVENLABS_API_KEY=commented\n"
                             f"ELEVENLABS_API_KEY = ignored spaces\nexport ELEVENLABS_API_KEY=\"{self.fake.key}\"  # now\n")
        self.assertEqual(elevenlabs.Client(self.settings()).subscription()["tier"], "creator")

    def test_it_works_over_ssh_too(self):
        ssh = str(Path(__file__).with_name("fake_ssh.py"))
        sub = elevenlabs.Client(self.settings(elevenlabs_host="otherbox", ssh_command=ssh)).subscription()
        self.assertEqual(sub["status"], "active")

    def test_problems_are_reported_without_the_key(self):
        c = elevenlabs.Client(self.settings(elevenlabs_keyfile=str(self.tmp / "missing.env")))
        with self.assertRaises(elevenlabs.ElevenLabsError) as cm:
            c.subscription()
        self.assertIn("cannot read the key file", str(cm.exception))
        self.assertFalse(cm.exception.transient)
        (self.tmp / "nokey.env").write_text("export OTHER=1\n")
        with self.assertRaisesRegex(elevenlabs.ElevenLabsError, "no ELEVENLABS_API_KEY in"):
            elevenlabs.Client(self.settings(elevenlabs_keyfile=str(self.tmp / "nokey.env"))).subscription()
        self.fake.mode = "bad_key"
        with self.assertRaises(elevenlabs.ElevenLabsError) as cm:
            elevenlabs.Client(self.settings()).subscription()
        self.assertIn("refused the API key", str(cm.exception))
        self.assertNotIn(self.fake.key, str(cm.exception))
        with self.assertRaisesRegex(elevenlabs.ElevenLabsError, "Could not run the ElevenLabs proxy"):
            elevenlabs.Client(self.settings(elevenlabs_host="x", ssh_command="/nonexistent-ssh-command-for-test")
                              ).subscription()

    def test_a_redirect_is_never_followed_with_the_key(self):
        other = FakeElevenLabs(key=self.fake.key).start()
        self.addCleanup(other.stop)
        self.fake.mode, self.fake.redirect_to = "redirect", other.url + "/v1/user/subscription"
        with self.assertRaisesRegex(elevenlabs.ElevenLabsError, "302"):
            elevenlabs.Client(self.settings()).subscription()
        self.assertEqual(other.requests, [])

    def test_a_cancelled_request_is_killed(self):
        cancel = threading.Event()
        started = threading.Event()

        def runner(cmd, stdin, timeout, c):
            started.set()
            return elevenlabs.Client._subprocess([sys.executable, "-c", "import time; time.sleep(30)"], b"", 60, c)

        client = elevenlabs.Client(self.settings(), cancel=cancel, runner=runner)
        threading.Timer(0.3, cancel.set).start()
        with self.assertRaisesRegex(elevenlabs.ElevenLabsError, "Cancelled"):
            client.subscription()


class ClientTest(SoundCase):
    def client(self):
        return elevenlabs.Client(self.s.settings())

    def test_a_line_comes_back_with_audio_and_character_timing(self):
        res = self.client().speak("voiceBella0000000001", "[softly] Hello there.", "eleven_v3",
                                  {"stability": 0.5, "similarity_boost": 0.75})
        self.assertEqual(res["ext"], "mp3")
        self.assertEqual(sniff_audio(res["audio"]), "mp3")
        al = res["alignment"]
        self.assertEqual("".join(al["characters"]), "[softly] Hello there.")
        self.assertEqual(len(al["character_start_times_seconds"]), len(al["characters"]))
        self.assertEqual(res["cost"], len("[softly] Hello there."))
        req = [r for r in self.fake.requests if "with-timestamps" in r["path"]][0]
        self.assertEqual((req["query"]["output_format"], req["body"]["model_id"]), ("mp3_44100_128", "eleven_v3"))
        self.assertEqual(req["body"]["voice_settings"], {"stability": 0.5, "similarity_boost": 0.75})

    def test_effects_music_and_voice_design(self):
        c = self.client()
        sfx = c.sound("a door slams", 2.0, loop=True, model="eleven_text_to_sound_v2")
        self.assertEqual(sfx["ext"], "mp3")
        music = c.music("calm strings", 5000, instrumental=True)
        self.assertGreater(len(music["audio"]), 1000)
        bodies = {r["path"]: r["body"] for r in self.fake.requests if r["method"] == "POST"}
        self.assertEqual(bodies["/v1/sound-generation"], {"text": "a door slams", "duration_seconds": 2.0, "loop": True,
                                                          "model_id": "eleven_text_to_sound_v2"})
        self.assertEqual(bodies["/v1/music"], {"prompt": "calm strings", "force_instrumental": True, "music_length_ms": 5000})
        design = c.design_voice("A gruff old sailor with a west country accent, slow and warm")
        self.assertEqual(len(design["previews"]), 3)
        self.assertEqual(self.fake.requests[-1]["body"]["auto_generate_text"], True)
        made = c.create_voice(design["previews"][1]["generated_voice_id"], "Old Sailor", "A gruff old sailor, slow and warm")
        self.assertEqual(made["name"], "Old Sailor")
        self.assertEqual(c.voices(voice_ids=[made["voice_id"]])["voices"][0]["name"], "Old Sailor")

    def test_voices_are_listed_a_page_at_a_time(self):
        page = self.client().voices(page_size=3)
        self.assertEqual((len(page["voices"]), page["has_more"]), (3, True))
        rest = self.client().voices(page_size=3, page_token=page["next_page_token"])
        self.assertEqual((len(rest["voices"]), rest["has_more"]), (1, False))
        self.assertEqual([v["name"].split()[0] for v in self.client().voices(search="harry")["voices"]], ["Harry"])

    def test_the_voice_library_is_searched_with_its_own_filters_a_page_at_a_time(self):
        c = self.client()
        page = c.shared_voices(use_case="characters_animation", age="young", gender="female", category="professional", page_size=2)
        self.assertEqual((page["total"], page["has_more"], [v["name"].split()[0] for v in page["voices"]]), (4, True, ["Lyra", "Ruby"]))
        query = self.fake.requests[-1]["query"]
        self.assertEqual(self.fake.requests[-1]["path"], "/v1/shared-voices")
        # the use case travels as `use_cases`: the library ignores a `use_case` without a word (measured on the real one)
        self.assertEqual((query["use_cases"], "use_case" in query, query["page_size"], query["page"]),
                         ("characters_animation", False, "2", "0"))
        rest = c.shared_voices(use_case="characters_animation", age="young", gender="female", category="professional", page_size=2, page=1)
        self.assertEqual(([v["name"].split()[0] for v in rest["voices"]], rest["has_more"]), (["Mina", "Zofia"], False))
        # a voice is told in the fields to pick it by, not the forty of the library's entry
        self.assertEqual(set(page["voices"][0]), {"voice_id", "public_owner_id", "name", "description", "gender", "age", "accent",
                                                   "language", "use_case", "category", "preview_url", "cloned_by_count", "descriptive",
                                                   "in_account"})
        lyra = page["voices"][0]
        self.assertEqual((lyra["voice_id"], lyra["public_owner_id"], lyra["descriptive"], lyra["cloned_by_count"], lyra["in_account"]),
                         (LIBRARY[0]["voice_id"], LIBRARY[0]["public_owner_id"], "cute", 12, False))
        teen = c.shared_voices(search="sarcastic")["voices"][0]
        self.assertTrue(len(teen["description"]) <= 200 and teen["description"].endswith("…"))
        # the other filters, and a word the library does not know: nothing matches, no error
        self.assertEqual([v["name"].split()[0] for v in c.shared_voices(language="pl")["voices"]], ["Zofia"])
        self.assertEqual([v["name"].split()[0] for v in c.shared_voices(accent="british", gender="male")["voices"]], ["Gerald", "Dusty"])
        self.assertEqual([v["name"].split()[0] for v in c.shared_voices(search="goblin")["voices"]], ["Lex", "Valf"])
        self.assertEqual((c.shared_voices(age="ancient")["voices"], c.shared_voices(age="ancient")["total"]), ([], 0))
        self.assertEqual(c.shared_voices()["total"], len(LIBRARY))
        # what the library itself refuses comes back in its words
        with self.assertRaisesRegex(elevenlabs.ElevenLabsError, "Invalid category received: bogus"):
            c.shared_voices(category="bogus")
        c.shared_voices()
        self.assertEqual(self.fake.requests[-1]["query"]["page_size"], "25")
        c.shared_voices(page_size=500)
        self.assertEqual(self.fake.requests[-1]["query"]["page_size"], "100")   # kept to what the library takes
        self.fake.mode = "bad_key"
        with self.assertRaisesRegex(elevenlabs.ElevenLabsError, "refused the API key"):
            c.shared_voices()

    def test_a_library_voice_is_added_to_the_account_under_the_librarys_id(self):
        c = self.client()
        lyra = LIBRARY[0]
        new_id = c.add_shared_voice(lyra["public_owner_id"], lyra["voice_id"], "Lyra for Bob")
        self.assertEqual(new_id, lyra["voice_id"])
        request = self.fake.requests[-1]
        self.assertEqual((request["method"], request["path"], request["body"]),
                         ("POST", f"/v1/voices/add/{lyra['public_owner_id']}/{lyra['voice_id']}", {"new_name": "Lyra for Bob"}))
        mine = c.voices(voice_ids=[new_id])["voices"][0]
        self.assertEqual((mine["name"], mine["category"], mine["sharing"]["original_voice_id"]), ("Lyra for Bob", "professional", new_id))
        self.assertTrue(c.shared_voices(search="Lyra")["voices"][0]["in_account"])
        # refusals say why: the same voice twice, a voice the library does not have, a plan without library voices
        with self.assertRaisesRegex(elevenlabs.ElevenLabsError, "already in your voices"):
            c.add_shared_voice(lyra["public_owner_id"], lyra["voice_id"], "Again")
        with self.assertRaisesRegex(elevenlabs.ElevenLabsError, "voice_not_found"):
            c.add_shared_voice(lyra["public_owner_id"], "lib99999999999999999", "Nobody")
        self.fake.library_closed = True
        with self.assertRaisesRegex(elevenlabs.ElevenLabsError, "Free users cannot add"):
            c.add_shared_voice(LIBRARY[1]["public_owner_id"], LIBRARY[1]["voice_id"], "Ruby")
        self.assertEqual(len([v for v in self.fake.voices if v["voice_id"] == LIBRARY[1]["voice_id"]]), 0)

    def test_errors_say_what_happened(self):
        self.fake.mode = "quota"
        with self.assertRaises(elevenlabs.ElevenLabsError) as cm:
            self.client().speak("voiceBella0000000001", "Hi", "eleven_v3")
        self.assertIn("credits remaining", str(cm.exception))
        self.assertFalse(cm.exception.transient)
        self.fake.mode = "rate_limit_once"
        with self.assertRaises(elevenlabs.ElevenLabsError) as cm:
            self.client().sound("x", 1.0)
        self.assertTrue(cm.exception.transient)
        self.assertEqual(self.client().sound("x", 1.0)["ext"], "mp3")  # and the second try goes through
        with self.assertRaisesRegex(elevenlabs.ElevenLabsError, "voice_not_found"):
            self.client().speak("nosuchvoice", "Hi", "eleven_v3")


class LibraryQueryTest(unittest.TestCase):
    def test_what_people_say_becomes_the_librarys_words(self):
        q = elevenlabs.library_query("  warm   grandmother ", "Woman", "Middle-aged", " British ", "English", "Characters & Animation",
                                     "Professional", "40", "2")
        self.assertEqual(q, {"gender": "female", "age": "middle_aged", "use_case": "characters_animation", "category": "professional",
                             "language": "en", "accent": "british", "search": "warm grandmother", "page_size": 40, "page": 2})
        self.assertEqual(elevenlabs.library_query(), {"gender": None, "age": None, "use_case": None, "category": None, "language": None,
                                                       "accent": None, "search": None, "page_size": 25, "page": 0})
        more = elevenlabs.library_query(gender="men", age="older", use_case="narration", language="pt_BR", accent="New-Zealand",
                                        limit=500, page_token=None)
        self.assertEqual((more["gender"], more["age"], more["use_case"], more["language"], more["accent"], more["page_size"]),
                         ("male", "old", "narrative_story", "pt", "new zealand", 100))
        self.assertEqual(elevenlabs.library_query(limit=0)["page_size"], 1)

    def test_a_word_the_library_does_not_have_is_explained(self):
        for kwargs, pattern in (({"age": "ancient"}, r"age is young, middle_aged or old \(not 'ancient'\)"),
                                ({"gender": "robot"}, "gender is male, female or neutral"),
                                ({"use_case": "poetry"}, "use_case is characters_animation, narrative_story"),
                                ({"category": "cheap"}, "category is professional, high_quality or famous"),
                                ({"language": "klingon!"}, "language is a code such as en"),
                                ({"limit": "lots"}, "limit is a number of voices"),
                                ({"page_token": "next"}, "page_token is the next_page_token")):
            with self.assertRaisesRegex(ValueError, pattern):
                elevenlabs.library_query(**kwargs)
        # and every word it offers is one it accepts
        for words, key in ((elevenlabs.LIBRARY_GENDERS, "gender"), (elevenlabs.LIBRARY_AGES, "age"),
                           (elevenlabs.LIBRARY_USES, "use_case"), (elevenlabs.LIBRARY_CATEGORIES, "category")):
            for word in words:
                self.assertEqual(elevenlabs.library_query(**{key: word})[key], word)


class CueModelTest(unittest.TestCase):
    def test_cues_get_defaults_for_their_kind(self):
        line = audio.new_cue("dialog", "  Hello there ", 12, cast_id="cst_1")
        self.assertEqual((line["text"], line["start"], line["volume_db"], line["loop"], line["take"], line["takes"]),
                         ("Hello there", 12, 0.0, False, None, []))
        self.assertEqual(audio.new_cue("music", "tense", 0)["volume_db"], -14.0)
        amb = audio.new_cue("ambience", "rain", 0)
        self.assertEqual((amb["loop"], amb["volume_db"]), (True, -16.0))
        self.assertEqual(audio.new_cue("sfx", "bang", 3, length=24, fade_out=6)["length"], 24)
        for bad in (lambda: audio.new_cue("poem", "x"), lambda: audio.new_cue("sfx", "  "),
                    lambda: audio.new_cue("sfx", "x", volume_db=40), lambda: audio.new_cue("sfx", "x", length="soon"),
                    lambda: audio.new_cue("sfx", "x" * 2000), lambda: audio.new_cue("sfx", "x", colour="red")):
            with self.assertRaises(ValueError):
                bad()

    def test_labels_ends_and_staleness(self):
        cue = audio.new_cue("dialog", "Hello there", 24, cast_id="c")
        self.assertEqual(audio.label(cue, "Bob"), "Bob: “Hello there”")
        self.assertEqual(audio.end_frame(cue, 24), 24)  # nothing recorded yet
        cue["take"] = {"seconds": 1.5, "text": "Hello there", "direction": ""}
        self.assertEqual(audio.end_frame(cue, 24), 24 + 36)
        self.assertFalse(audio.is_stale(cue))
        cue["text"] = "Hello again"
        self.assertTrue(audio.is_stale(cue))
        cue["length"] = 12
        self.assertEqual(audio.end_frame(cue, 24), 36)

    def test_delivery_becomes_audio_tags_only_for_models_that_read_them(self):
        self.assertEqual(audio.delivery_tags("whispering, urgent", "calmer; slower"),
                         "[whispering] [urgent] [calmer] [slower]")
        self.assertEqual(audio.delivery_tags("a long sentence that is not a delivery note at all"), "")
        self.assertEqual([audio.supports_tags(m) for m in ("eleven_v3", "eleven_v4", "eleven_multilingual_v2", "eleven_flash_v2_5")],
                         [True, True, False, False])
        self.assertEqual(audio.voice_settings({"stability": 0.3, "speed": 1.1, "style": 0.2}, "eleven_v3"),
                         {"stability": 0.5, "similarity_boost": 0.75, "style": 0.2, "speed": 1.1})
        self.assertEqual(audio.voice_settings({"stability": 0.3}, "eleven_multilingual_v2")["stability"], 0.3)

    def test_costs_are_estimated_high(self):
        self.assertEqual(audio.estimate_chars("dialog", "x" * 100, model="eleven_v3"), 100)
        self.assertEqual(audio.estimate_chars("dialog", "x" * 100, model="eleven_flash_v2_5"), 50)
        self.assertEqual(audio.estimate_chars("sfx", seconds=2.0), 40)
        self.assertEqual(audio.estimate_chars("sfx"), 100)
        self.assertEqual(audio.estimate_chars("music", seconds=10), 400)
        self.assertEqual((audio.clamp_seconds("sfx", 0.1), audio.clamp_seconds("sfx", 99), audio.clamp_seconds("music", 1)),
                         (0.5, 30.0, 3.0))

    def test_file_lengths(self):
        self.assertAlmostEqual(audio.file_seconds(self._write("a.wav", tone(1.25, 440, "wav_44100"))), 1.25, places=2)
        self.assertAlmostEqual(audio.file_seconds(self._write("a.mp3", tone(1.0, 440, "mp3_44100_128"))), 1.0, delta=0.08)
        seconds, channels = audio._mp3_info(tone(2.0, 440, "mp3_44100_128"))
        self.assertAlmostEqual(seconds, 2.0, delta=0.08)
        self.assertEqual((channels, audio.file_info(self._write("b.wav", tone(0.5, 440, "wav_44100")))[1]), (1, 1))

    def _write(self, name, data):
        import tempfile
        d = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, d, True)
        (d / name).write_bytes(data)
        return d / name


class LipSyncTest(unittest.TestCase):
    def alignment(self, text, spans):
        """text with a (start, end) per character from `spans` [(from char index, start, end)...] spread evenly."""
        starts, ends = [], []
        for (i, t0, t1), nxt in zip(spans, spans[1:] + [(len(text), spans[-1][2], spans[-1][2])]):
            n = nxt[0] - i
            for k in range(n):
                starts.append(t0 + (t1 - t0) * k / n)
                ends.append(t0 + (t1 - t0) * (k + 1) / n)
        return {"text": text, "starts": starts, "ends": ends}

    def test_letters_have_shapes(self):
        shapes = {c: lipsync.classify(c) for c in "abefimouwpvx .,"}
        self.assertEqual((shapes["a"], shapes["e"], shapes["i"], shapes["o"], shapes["u"], shapes["w"]),
                         ("wide", "ee", "ee", "round", "round", "round"))
        self.assertEqual((shapes["b"], shapes["m"], shapes["p"], shapes["f"], shapes["v"], shapes["x"]),
                         ("closed", "closed", "closed", "teeth", "teeth", "small"))
        self.assertEqual((shapes[" "], shapes["."], lipsync.classify("é"), lipsync.classify("语")), (None, None, "ee", "wide"))
        self.assertEqual(lipsync.classify("p", "h"), "teeth")  # "ph" is an f

    def test_audio_tags_are_not_spoken(self):
        al = self.alignment("[laughs] Hi", [(0, 0.0, 0.5), (9, 0.5, 0.8)])
        words = lipsync.words(al)
        self.assertEqual(len(words), 1)
        self.assertEqual([s for s, _w in words[0]["letters"]], ["small", "ee"])

    def test_without_the_audio_the_alignment_times_decide(self):
        al = self.alignment("mama", [(0, 0.0, 0.8)])
        lip = lipsync.build(al, 1.0, 10)
        self.assertEqual(lip["fps"], 10)
        self.assertEqual(len(lip["frames"]), 10)
        self.assertIn("closed", lip["frames"][:3])
        self.assertIn("wide", lip["frames"][:5])
        self.assertEqual(lip["frames"][-1], "rest")
        self.assertFalse(lip["estimated"])

    def test_a_pause_booked_to_the_next_word_stays_silent(self):
        """ElevenLabs gave 'nice' the time of the silence before it (measured on the real service): the audio's loudness
        puts the mouth back where the sound is."""
        al = self.alignment("Hello nice", [(0, 0.0, 0.1), (6, 0.5, 1.6)])  # 'nice' owns 0.5 - 1.6, sounds from 1.1
        import numpy as np
        env = np.zeros(170, np.float32)   # 10 ms steps
        env[0:50] = 1000.0                # "Hello" sounds 0 - 0.5 s
        env[110:160] = 1000.0             # "nice" sounds 1.1 - 1.6 s
        lip = lipsync.build(al, 1.7, 20, env=env)
        frames = lip["frames"]
        self.assertEqual(frames[12:20], ["rest"] * 8)                      # 0.6 - 1.0 s: silent
        self.assertTrue(all(f != "rest" for f in frames[23:31]), frames)    # 1.15 - 1.55 s: the four letters of "nice"
        naive = lipsync.build(al, 1.7, 20)["frames"]
        self.assertNotEqual(naive[12:20], ["rest"] * 8)                     # the alignment alone would flap in the silence

    def test_a_line_with_no_alignment_is_spread_over_the_take(self):
        lip = lipsync.build(None, 1.0, 12, text="Hello world")
        self.assertTrue(lip["estimated"])
        self.assertEqual(len(lip["frames"]), 12)
        self.assertGreater(sum(1 for f in lip["frames"] if f != "rest"), 8)
        self.assertEqual(lipsync.shape_at(lip, 5.0), "rest")
        self.assertEqual(lipsync.shape_at(lip, -1), "rest")

    def test_alignment_is_stored_compactly_and_numbers_use_the_spoken_form(self):
        a = {"characters": list("Hi 5"), "character_start_times_seconds": [0, .1234, .2, .3],
             "character_end_times_seconds": [.1234, .2, .3, .5]}
        n = {"characters": list("Hi five"), "character_start_times_seconds": [0, .1, .2, .3, .35, .4, .45],
             "character_end_times_seconds": [.1, .2, .3, .35, .4, .45, .5]}
        self.assertEqual(lipsync.compact(a)["starts"][1], 0.123)
        self.assertEqual(lipsync.pick(a, n)["text"], "Hi five")
        self.assertEqual(lipsync.pick(a, None)["text"], "Hi 5")
        self.assertIsNone(lipsync.compact({"characters": []}))


if __name__ == "__main__":
    unittest.main()
