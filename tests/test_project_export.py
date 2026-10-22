"""Whole-project export: every shot rendered and joined into one mp4."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from animator import compose, server


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg not installed")
class ProjectExportTest(unittest.TestCase):
    def test_joins_shots_in_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(tmp, start_engine=False)
            p = s.create_project("Pilot", width=320, height=180)
            s.create_shot(p["id"], "One", duration=6)
            s.create_shot(p["id"], "Two", duration=9)
            seen = []
            out = compose.export_project(s.store, s.project(p["id"]), Path(tmp) / "pilot.mp4", mode="animatic",
                                         progress=lambda d, t: seen.append((d, t)))
            probe = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                                    "stream=width,height,nb_read_frames", "-of", "json", str(out)],
                                   capture_output=True, text=True, check=True)
            stream = json.loads(probe.stdout)["streams"][0]
            self.assertEqual((stream["width"], stream["height"]), (320, 180))
            self.assertEqual(int(stream["nb_read_frames"]), 15)
            self.assertEqual(seen[-1], (15, 15))
            s.engine.stop()


if __name__ == "__main__":
    unittest.main()
