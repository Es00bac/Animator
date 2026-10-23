"""Character detail sheets (expressions, mouth shapes, hands): asked for on their own, drawn from the approved front view,
and given to a drawing only when its frame needs one."""

import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from animator import rig, server


def png(color):
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, "PNG")
    return buf.getvalue()


class DetailSheetTest(unittest.TestCase):
    def test_detail_sheets_on_request_and_only_when_needed(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(Path(tmp) / "d", start_engine=False)
            bob = s.create_asset("character", "Bob", "courier")
            self.assertNotIn("mouths", s.asset(bob["id"])["views"])            # not part of the usual sheet
            jobs = s.request_sheet(bob["id"], ["expressions", "mouths", "hands"])
            self.assertEqual(len(jobs), 3)
            self.assertTrue(all({"view": [bob["id"], "front"]} in j["deps"] for j in jobs))   # drawn from the front view
            self.assertIn("mouths", s.asset(bob["id"])["views"])
            for v, c in (("front", "red"), ("expressions", "green"), ("mouths", "blue"), ("hands", "gray")):
                s.import_view(bob["id"], v, png(c))
            p = s.create_project("P")
            shot = s.create_shot(p["id"], "Talk", duration=48)
            cast = s.add_cast(shot["id"], bob["id"])
            stand = rig.preset("stand")["joints"]
            s.set_pose_key(shot["id"], cast["id"], 0, joints=stand)
            s.set_pose_key(shot["id"], cast["id"], 24, joints=stand, expression="smiling", hands={"r": "fist"})
            view = s.shot(shot["id"])
            member = next(m for m in view["cast"] if m["id"] == cast["id"])
            subject = s.asset(bob["id"])
            self.assertEqual(s._detail_sheets(subject, view, member, 2), [])               # nothing special at frame 2
            late = [v for v, _l in s._detail_sheets(subject, view, member, 30)]
            self.assertEqual(late, ["expressions", "hands"])                                # smiling, a fist
            view["audio"] = [{"kind": "dialog", "cast_id": cast["id"], "start": 0, "take": {"seconds": 1.0},
                              "lipsync": {"fps": 24, "frames": ["wide"] * 24}}]
            speaking = s._detail_sheets(subject, view, member, 5)
            self.assertEqual([v for v, _l in speaking], ["mouths"])
            self.assertIn("“wide”", speaking[0][1])
            s.engine.stop()


if __name__ == "__main__":
    unittest.main()
