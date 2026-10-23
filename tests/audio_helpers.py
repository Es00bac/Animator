"""Shared setup for the sound tests: a studio wired to the fake ElevenLabs through the real proxy (run on this machine, no
ssh), so a test exercises the whole path from a cue to an audio file without spending a credit."""

import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from animator import server  # noqa: E402
from fake_elevenlabs import FakeElevenLabs  # noqa: E402


class SoundCase(unittest.TestCase):
    audio_format = None   # e.g. "wav_44100" for tests that look inside the mix

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.fake = FakeElevenLabs().start()
        self.keys = self.tmp / "keys.env"
        self.keys.write_text(f"# keys\nexport ELEVENLABS_API_KEY_OTHER=not-this-one\nexport ELEVENLABS_API_KEY={self.fake.key}\n")
        self.s = server.build(self.tmp / "data", start_engine=False)
        self.s.update_settings({"elevenlabs_host": "local", "elevenlabs_keyfile": str(self.keys),
                                "elevenlabs_url": self.fake.url,
                                **({"audio_format": self.audio_format} if self.audio_format else {})})
        self.engine = self.s.engine
        self.engine.audio_retry_delay = 0.0

    def tearDown(self):
        self.engine.stop()
        self.fake.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def drain(self, timeout=60):
        """Run the audio queue until no take is waiting, queued or running."""
        end = time.time() + timeout
        while time.time() < end:
            self.engine._tick()
            busy = [j for j in self.s.store.list("jobs", type="audio") if j["status"] in ("waiting", "queued", "running")]
            if not busy and not self.engine.running:
                return
            time.sleep(0.05)
        raise AssertionError("the audio queue did not drain")

    def studio_with_bob(self, voice=True, seconds=3, width=320, height=180):
        s = self.s
        bob = s.create_asset("character", "Bob", "stocky courier")
        if voice:
            s.assign_voice(bob["id"], "voiceBella0000000001")
        project = s.create_project("Pilot", width=width, height=height)
        shot = s.create_shot(project["id"], "Talk", "Bob talks", seconds=seconds)
        cast = s.add_cast(shot["id"], bob["id"])
        return bob, project, shot, cast

    def plain_shot(self, seconds=3, width=320, height=180):
        """A project and a shot with nobody in it: cheap to render, enough for effects and music."""
        project = self.s.create_project("Pilot", width=width, height=height)
        return project, self.s.create_shot(project["id"], "Talk", "a shot", seconds=seconds)

    def take(self, shot_id, cue_id, count=1, approve=True, **kw):
        """Queue take(s) of a cue, run the queue, and (by default) approve what came back."""
        jobs = self.s.queue_take(shot_id, cue_id, count, **kw)
        self.drain()
        jobs = [self.s._get("jobs", j["id"]) for j in jobs]
        if approve:
            for j in jobs:
                self.assertEqual(j["status"], "review", j.get("error"))
                self.s.approve(j["id"])
        return jobs


def ffprobe(path, entries="stream=codec_type,codec_name,duration"):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", entries, "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout
    import json
    return json.loads(out)


def pcm(path, rate=8000):
    """The audio of a file as mono 16-bit samples (a list of ints) at `rate` Hz."""
    import array
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-f", "s16le", "-ac", "1", "-ar", str(rate), "-"],
                         capture_output=True, check=True).stdout
    samples = array.array("h")
    samples.frombytes(raw[: len(raw) // 2 * 2])
    return list(samples)


def rms(samples, start, end, rate=8000):
    """Root mean square of the samples between two times in seconds."""
    part = samples[int(start * rate):int(end * rate)]
    return (sum(x * x for x in part) / max(1, len(part))) ** 0.5
