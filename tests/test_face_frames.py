"""Drawing selection counts faces (qa.needed_frames): a new expression or, while a character speaks, a new lip-sync
mouth needs a drawing even where the body holds still; a split body layer has no face."""

import tempfile
import unittest
from pathlib import Path

from animator import qa, rig, server


class FaceFramesTest(unittest.TestCase):
    def test_expressions_and_mouths_ask_for_drawings(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(Path(tmp) / "d", start_engine=False)
            bob = s.create_asset("character", "Bob", "courier")
            p = s.create_project("P")
            shot = s.create_shot(p["id"], "Talk", duration=48)
            cast = s.add_cast(shot["id"], bob["id"])
            stand = rig.preset("stand")["joints"]
            s.set_pose_key(shot["id"], cast["id"], 0, joints=stand, expression="calm")
            s.set_pose_key(shot["id"], cast["id"], 24, joints=stand, expression="smiling")
            shot = s.shot(shot["id"])
            member = next(m for m in shot["cast"] if m["id"] == cast["id"])
            layer = next(l for l in shot["layers"] if l["id"] == member["layer_id"])
            # A spoken line from frame 30: the mouth changes every three frames for half a second.
            shot["audio"] = [{"kind": "dialog", "cast_id": cast["id"], "start": 30, "take": {"seconds": 0.5},
                              "lipsync": {"fps": 24, "frames": ["closed"] * 3 + ["open"] * 3 + ["wide"] * 3 + ["round"] * 3}}]
            need = qa.needed_frames(s.store, shot, layer, member)
            self.assertEqual(need[0], 0)
            self.assertIn(12, need)                       # the expression changes halfway between the keys
            for f in (30, 33, 36, 39, 42):               # every mouth change, and the mouth closing after the line
                self.assertIn(f, need)
            body = dict(layer, part="body")               # a split body layer: the face is someone else's job
            self.assertEqual(qa.needed_frames(s.store, shot, body, member), [0])
            s.engine.stop()


if __name__ == "__main__":
    unittest.main()
