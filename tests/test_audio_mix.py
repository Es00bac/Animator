"""The mix: approved takes become the sound of an exported shot or project (ffmpeg: adelay per cue, volume, afade, amix
normalize=0, AAC). The takes are sine tones from the fake ElevenLabs as wav files, so the exported audio can be
measured: when it starts, how loud it is, how it fades. No test spends a credit."""

import json
import shutil
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

from audio_helpers import SoundCase, ffprobe, pcm, rms

from animator import audio, compose, scenes, server

FULL = 0.5 * 32767 / 2 ** 0.5  # rms of the fake's tones at 0 dB


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg not installed")
class MixTest(SoundCase):
    audio_format = "wav_44100"

    def export(self, shot_id, name="out.mp4"):
        out = self.tmp / name
        compose.export(self.s.store, self.s.shot(shot_id), out, "mp4", "animatic")
        return out

    def sfx(self, shot_id, text, start, length, **kw):
        kw.setdefault("volume_db", 0)  # sound effects start at -3 dB: measure at the level the tone was made
        cue = self.s.add_cue(shot_id, "sfx", text, start, length=length, **kw)
        self.take(shot_id, cue["id"])
        return cue

    def streams(self, path):
        return {s["codec_type"]: s for s in ffprobe(path)["streams"]}

    def test_cues_land_at_their_start_with_their_level_and_fades(self):
        _p, shot = self.plain_shot(3)
        self.sfx(shot["id"], "a bell", 12, 24, fade_in=6)                    # 0.5 - 1.5 s at full level, fading in
        self.sfx(shot["id"], "a quiet bell", 48, 24, volume_db=-12, fade_out=12)  # 2.0 - 3.0 s at -12 dB, fading out
        out = self.export(shot["id"])
        streams = self.streams(out)
        self.assertEqual(streams["audio"]["codec_name"], "aac")
        self.assertAlmostEqual(float(streams["audio"]["duration"]), 3.0, delta=0.1)
        self.assertAlmostEqual(float(streams["video"]["duration"]), 3.0, delta=0.05)
        x = pcm(out)
        self.assertLess(rms(x, 0.0, 0.4), FULL * 0.03)            # silent before the first cue
        self.assertLess(rms(x, 0.5, 0.6), rms(x, 1.0, 1.4) * 0.6)  # faded in over a quarter second
        self.assertAlmostEqual(rms(x, 1.0, 1.4), FULL, delta=FULL * 0.15)
        self.assertLess(rms(x, 1.6, 1.9), FULL * 0.03)            # silent between them
        quiet = rms(x, 2.1, 2.4)
        self.assertAlmostEqual(quiet, FULL * 10 ** (-12 / 20), delta=FULL * 0.06)  # -12 dB
        self.assertLess(rms(x, 2.9, 3.0), quiet * 0.5)             # faded out by the end

    def test_a_spoken_line_starts_where_its_cue_does(self):
        s = self.s
        _bob, _p, shot, _cast = self.studio_with_bob(seconds=3)
        cue = s.add_cue(shot["id"], "dialog", "Hello there my friend", 24)
        self.take(shot["id"], cue["id"])
        x = pcm(self.export(shot["id"]))
        self.assertLess(rms(x, 0.0, 0.9), FULL * 0.03)
        self.assertAlmostEqual(rms(x, 1.1, 1.3), FULL, delta=FULL * 0.15)  # a mono voice keeps its level in stereo

    def test_a_looped_cue_repeats_its_take_to_fill_its_length(self):
        s = self.s
        _p, shot = self.plain_shot(4)
        cue = self.sfx(shot["id"], "a hum", 0, 24)  # a one second take...
        s.update_cue(shot["id"], cue["id"], {"length": 72, "loop": True})  # ...asked to fill three seconds
        x = pcm(self.export(shot["id"]))
        self.assertGreater(rms(x, 2.2, 2.8), FULL * 0.5)
        self.assertLess(rms(x, 3.2, 3.9), FULL * 0.03)  # and stops where the cue does
        s.update_cue(shot["id"], cue["id"], {"loop": False})
        x = pcm(self.export(shot["id"], "once.mp4"))
        self.assertLess(rms(x, 2.2, 2.8), FULL * 0.03)  # played once, then silence

    def test_overlapping_cues_are_summed_but_not_clipped(self):
        _p, shot = self.plain_shot(2)
        for text in ("a siren", "another siren"):
            self.sfx(shot["id"], text, 0, 36, volume_db=0)
        x = pcm(self.export(shot["id"]))
        peak = max(abs(v) for v in x[int(0.2 * 8000):int(1.2 * 8000)])
        self.assertGreater(peak, 20000)
        self.assertLess(peak, 32500)

    def test_a_shot_without_approved_sound_has_no_audio_stream(self):
        s = self.s
        _p, shot = self.plain_shot(1)
        self.assertNotIn("audio", self.streams(self.export(shot["id"])))
        s.add_cue(shot["id"], "sfx", "a cue nobody recorded", 0, length=12)  # a cue with no approved take is silent
        self.assertNotIn("audio", self.streams(self.export(shot["id"], "again.mp4")))
        report = audio.export_report(s.store, [(s.shot(shot["id"]), 0.0)], 1.0)
        self.assertEqual((report["cues"], report["mixed"], report["silent"][0]["why"]), (1, 0, "no approved take"))

    def test_a_project_is_mixed_once_over_its_joined_shots(self):
        s = self.s
        project, one = self.plain_shot(2)
        two = s.create_shot(project["id"], "Quiet", "nothing happens", seconds=2)
        three = s.create_shot(project["id"], "Bell", "a bell", seconds=2)
        self.sfx(one["id"], "a bell", 24, 12)    # 1.0 s into the film
        self.sfx(three["id"], "a bell", 12, 12)  # 0.5 s into the third shot: 4.5 s into the film
        out = self.tmp / "film.mp4"
        compose.export_project(s.store, s.project(project["id"]), out, mode="animatic")
        streams = self.streams(out)
        self.assertAlmostEqual(float(streams["audio"]["duration"]), 6.0, delta=0.1)
        x = pcm(out)
        self.assertGreater(rms(x, 1.1, 1.4), FULL * 0.5)
        self.assertLess(rms(x, 2.0, 4.4), FULL * 0.03)  # the quiet shot is quiet
        self.assertGreater(rms(x, 4.6, 4.9), FULL * 0.5)

    def test_a_cue_that_spans_a_cut_goes_on_sounding_across_it(self):
        s = self.s
        project, _shot = self.plain_shot(1)
        sc = s.create_scene(project["id"], "Hall", 96)
        cam_b = s.add_camera(sc["id"], "B")
        s.set_cuts(sc["id"], [{"camera_id": sc["cameras"][0]["id"], "start": 0, "end": 48},
                              {"camera_id": cam_b["id"], "start": 48, "end": 96}])
        first, second = sorted(scenes.shots_of(s.store, sc["id"]), key=lambda x: x["scene"]["start"])
        cue = s.add_cue(first["id"], "sfx", "a long engine hum", 12, length=72, volume_db=0)  # frames 12 - 84: over the cut at 48
        self.take(first["id"], cue["id"])
        out = self.tmp / "scene.mp4"
        p = s.project(project["id"])  # the film is the scene's two shots, in order, and nothing else
        p["shots"] = [first["id"], second["id"]]
        s.store.put("projects", p)
        compose.export_project(s.store, p, out, mode="animatic")
        x = pcm(out)
        steady = rms(x, 1.0, 1.8)
        self.assertAlmostEqual(steady, FULL, delta=FULL * 0.15)
        self.assertGreater(rms(x, 1.95, 2.05), steady * 0.85)   # no dip at the cut
        self.assertGreater(rms(x, 2.2, 3.0), steady * 0.85)     # the second shot carries on with the rest of it
        self.assertLess(rms(x, 3.6, 4.0), FULL * 0.03)          # until the cue ends at frame 84 (3.5 s)

    def test_the_tracks_of_a_cue_before_its_shot_are_trimmed(self):
        class Store:
            def has_blob(self, digest, ext):
                return True

            def blob_path(self, digest, ext):
                return Path(f"/blobs/{digest}.{ext}")

        shot = {"id": "sht_1", "fps": 24, "duration": 48, "audio": [
            {"id": "cue_a", "kind": "sfx", "start": -12, "length": None, "volume_db": -6.0, "fade_in": 6, "fade_out": 6,
             "loop": False, "take": {"blob": "a" * 64, "ext": "wav", "seconds": 2.0, "channels": 1}},
            {"id": "cue_b", "kind": "ambience", "start": 24, "length": 48, "volume_db": -16.0, "fade_in": 0, "fade_out": 0,
             "loop": True, "take": {"blob": "b" * 64, "ext": "mp3", "seconds": 1.0}},
            {"id": "cue_c", "kind": "sfx", "start": 100, "length": None, "volume_db": 0.0, "fade_in": 0, "fade_out": 0,
             "loop": False, "take": {"blob": "c" * 64, "ext": "wav", "seconds": 1.0}},
            {"id": "cue_d", "kind": "music", "start": 0, "take": None}]}
        tracks, skipped = audio.mix_tracks(Store(), [(shot, 0.0)], 2.0)
        self.assertEqual([t["cue_id"] for t in tracks], ["cue_a", "cue_b"])  # c is after the shot; d has no take
        self.assertEqual(skipped, [{"cue_id": "cue_d", "shot_id": "sht_1", "why": "no approved take"}])
        a, b = tracks
        self.assertEqual((a["delay"], a["skip"], round(a["dur"], 3)), (0.0, 0.5, 1.5))  # starts half a second in
        self.assertEqual((a["fade_in"], round(a["fade_out"], 3), round(a["fade_out_at"], 3)), (0.0, 0.25, 1.25))
        self.assertEqual((b["delay"], b["skip"], b["dur"], b["loop"]), (1.0, 0.0, 1.0, True))  # looped, cut off by the shot end
        inputs, graph = audio.mix_graph(tracks, 2.0)
        self.assertEqual(inputs, ["-i", "/blobs/" + "a" * 64 + ".wav", "-stream_loop", "-1", "-i", "/blobs/" + "b" * 64 + ".mp3"])
        self.assertIn("adelay=48000S:all=1", graph)
        self.assertIn("amix=inputs=2:duration=longest:normalize=0", graph)
        self.assertIn("volume=-6.00dB", graph)
        self.assertIn("[1:a]aformat=sample_fmts=fltp:sample_rates=48000,pan=stereo|c0=c0|c1=c0,", graph)  # a mono take
        self.assertIn("[2:a]aformat=sample_fmts=fltp:sample_rates=48000,aformat=channel_layouts=stereo,", graph)
        self.assertIn("apad=whole_dur=2.0000,atrim=end=2.0000", graph)


class ExportRouteTest(SoundCase):
    audio_format = "wav_44100"

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_the_export_says_which_cues_are_silent(self):
        s = self.s
        _p, shot = self.plain_shot(1)
        done = s.add_cue(shot["id"], "sfx", "a bell", 0, length=12)
        self.take(shot["id"], done["id"])
        s.add_cue(shot["id"], "sfx", "a bell nobody recorded", 6, length=12)
        server.Handler.studio = s
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        httpd.daemon_threads = True
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"

        def call(method, path, body=None):
            with urlopen(Request(base + path, json.dumps(body).encode() if body is not None else None,
                                 {"Content-Type": "application/json"}, method=method)) as r:
                return json.loads(r.read())

        task = call("POST", f"/api/shots/{shot['id']}/export", {"format": "mp4", "mode": "animatic"})
        self.assertEqual((task["audio"]["cues"], task["audio"]["mixed"], task["audio"]["silent"][0]["why"]),
                         (2, 1, "no approved take"))
        for _ in range(100):
            status = call("GET", f"/api/exports/{task['id']}")
            if status["status"] != "running":
                break
            time.sleep(0.2)
        self.assertEqual(status["status"], "done", status)
        out = s.store.root / "exports" / status["file"]
        self.assertEqual({st["codec_type"] for st in ffprobe(out)["streams"]}, {"video", "audio"})


if __name__ == "__main__":
    unittest.main()
