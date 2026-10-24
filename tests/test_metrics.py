"""Throughput: drawings asked for, approved and rejected, the share accepted the first time, redraws, the time a drawing takes and waits for
review, and the seconds of animation accepted: worked out from synthetic job histories with known times (no job is ever run)."""

import io
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from animator import server
from animator import studio_metrics as sm

T0 = 1_700_000_000.0
NOW = T0 + 7200.0          # the window is the two hours before it: [T0, NOW]


def png(color="blue"):
    buf = io.BytesIO()
    Image.new("RGBA", (40, 60), color).save(buf, "PNG")
    return buf.getvalue()


class History:
    """A studio with a project of one shot (48 frames at 24 fps, one character who stands still) and the jobs of a morning's work."""

    def __init__(self, root):
        self.s = s = server.build(Path(root) / "data", start_engine=False)
        s.update_settings({"require_previs": False})
        self.bob = s.create_asset("character", "Bob", "courier")
        self.project = s.create_project("Pilot")
        self.shot = s.create_shot(self.project["id"], "Wave", duration=48)
        cast = s.add_cast(self.shot["id"], self.bob["id"])           # (one key: standing still, so a held drawing always fits the rig)
        self.sid, self.lid = self.shot["id"], cast["layer_id"]
        self.blob = s.store.put_blob(png())

    def job(self, id, type, status, created, run=None, ready=None, decided=None, by="user", previous=None, flag=None, drawing=None):
        events = [{"ts": created + 5, "status": "queued", "message": "Ready to draw", "by": "studio"}]
        if run is not None:
            events.append({"ts": run, "status": "running", "message": "Drawing", "by": "codex-1"})
        if ready is not None:
            events.append({"ts": ready, "status": "review", "message": "Ready for review", "by": "codex-1"})
        if decided is not None:
            events.append({"ts": decided, "status": status, "message": status.title(), "by": by})
        doc = {"id": id, "type": type, "status": status, "created": created, "events": events, "shot_id": self.sid, "layer_id": self.lid,
               "drawing_id": drawing, "attempt": 2 if previous else 1, "review_class": "key" if type == "key" else "inbetween",
               "request": {"flag": flag} if flag else {}, "deps": [], "frozen": {"prompt": "x" * 4000}, "result": None,
               "review": {"by": by, "verdict": status, "note": "", "ts": decided} if decided is not None else None}
        if previous:
            doc["previous"] = previous
        self.s.store.put("jobs", doc)
        return doc

    def drawing(self, id, frame, approved_job):
        self.s.store.put("drawings", {"id": id, "shot_id": self.sid, "layer_id": self.lid, "frame": frame, "status": "approved", "origin": "key",
                                      "level": 0, "blob": self.blob, "approved_job": approved_job, "job_id": approved_job, "history": []})

    def fill(self):
        j = self.job
        j("job_a", "key", "approved", T0 + 100, run=T0 + 120, ready=T0 + 180, decided=T0 + 480, drawing="drw_0")
        j("job_b", "inbetween", "approved", T0 + 200, run=T0 + 300, ready=T0 + 420, decided=T0 + 1020, by="claude")
        j("job_c", "key", "rejected", T0 + 250, run=T0 + 500, ready=T0 + 560, decided=T0 + 860)
        j("job_d", "key", "approved", T0 + 870, run=T0 + 900, ready=T0 + 1000, decided=T0 + 1000, by="auto", previous="job_c")
        j("job_e", "inbetween", "approved", T0 + 2000, run=T0 + 2010, ready=T0 + 2040, decided=T0 + 2100, previous="job_b", flag="outdated")
        j("job_f", "key", "approved", T0 - 90000, run=T0 - 89900, ready=T0 - 89800, decided=T0 - 89500, drawing="drw_24")   # (a day before)
        j("job_g", "key", "queued", T0 + 3000)
        j("job_h", "inbetween", "review", T0 + 5800, run=T0 + 5900, ready=T0 + 6000)
        self.drawing("drw_0", 0, "job_a")      # approved in the window: covers frames 0-23 until the next drawing
        self.drawing("drw_24", 24, "job_f")    # approved the day before: covers 24-47


class MetricsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.h = History(cls.tmp.name)
        cls.h.fill()
        cls.s = cls.h.s

    @classmethod
    def tearDownClass(cls):
        cls.s.engine.stop()
        cls.tmp.cleanup()

    def test_the_two_hours_before_now(self):
        m = self.s.metrics(since=T0, now=NOW)
        d = m["drawings"]
        # asked: every job made in the window (a second try is asked for too); the one from the day before is not in it
        self.assertEqual((d["asked"], d["approved"], d["rejected"]), (7, 4, 1))
        self.assertEqual(d["by_class"], {"key": {"asked": 4, "approved": 2, "rejected": 1}, "inbetween": {"asked": 3, "approved": 2, "rejected": 0}})
        # a second try after a rejection is a redraw; one made because what it was drawn from changed is not
        self.assertEqual((d["redraws"], d["redone_for_changes"], d["redraws_per_approved"]), (1, 1, 0.25))
        # accepted the first time they were looked at: the three first attempts decided in the window, two of them approved
        self.assertEqual(d["first_pass"], {"decided": 3, "approved": 2, "rate": 0.667})
        # the middle of the time each took to draw (30, 60, 60, 100, 100 and 120 s) and of the waits for a decision (an automatic approval waits for nobody)
        self.assertEqual(m["time"]["machine_s"], {"median": 80.0, "n": 6})
        self.assertEqual(m["time"]["review_wait_s"], {"median": 300.0, "n": 4})
        self.assertEqual(m["hours"], 2.0)
        self.assertEqual(m["waiting"], {"review": 1, "longest_s": 1200.0})

    def test_accepted_screen_seconds(self):
        m = self.s.metrics(since=T0, now=NOW)
        sc = m["screen"]
        # all 48 frames are covered by an approved drawing that still fits the rig: 2 seconds at 24 frames a second
        self.assertEqual((sc["accepted_frames"], sc["accepted_seconds"]), (48, 2.0))
        # of which the drawing approved in the window covers frames 0-23: one second in two hours
        self.assertEqual((sc["in_window_seconds"], sc["per_hour"]), (1.0, 0.5))
        # the whole history: both drawings count, over the hours since the first job (a day and a bit)
        m = self.s.metrics(now=NOW)
        self.assertEqual((m["screen"]["in_window_seconds"], m["since"]), (2.0, None))
        self.assertEqual(m["hours"], round((7200 + 90000) / 3600, 2))
        self.assertEqual(m["screen"]["per_hour"], round(2.0 / ((7200 + 90000) / 3600), 2))
        self.assertEqual((m["drawings"]["asked"], m["drawings"]["approved"], m["drawings"]["first_pass"]),
                         (8, 5, {"decided": 4, "approved": 3, "rate": 0.75}))
        self.assertEqual(m["time"]["machine_s"]["n"], 7)

    def test_frames_a_held_drawing_no_longer_fits_are_not_accepted(self):
        s, h = self.s, self.h
        member = s.shot(h.sid)["cast"][0]
        s.set_pose_key(h.sid, member["id"], 24, joints={"r_shoulder": [0, 0, 150], "l_shoulder": [0, 0, -150]}, by="claude")
        s.set_pose_key(h.sid, member["id"], 47, joints={"r_shoulder": [0, 0, 150], "l_shoulder": [0, 0, -150]}, by="claude")
        try:
            sc = s.metrics(since=T0, now=NOW)["screen"]
            self.assertLess(sc["accepted_frames"], 48)                    # (the arms moved: the standing drawing is stale for some frames)
            self.assertGreater(sc["accepted_frames"], 24)
            self.assertEqual(sc["accepted_seconds"], round(sc["accepted_frames"] / 24, 2))
            states = s.frame_states(h.sid)[h.lid]["states"]
            self.assertEqual(sc["accepted_frames"], sum(1 for x in states if x in ("drawn", "held", "outdated")))   # the same frames the timeline shows
        finally:
            member = s.shot(h.sid)["cast"][0]
            s.delete_pose_key(h.sid, member["id"], 24, by="claude")
            s.delete_pose_key(h.sid, member["id"], 47, by="claude")

    def test_one_project_and_another(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = History(tmp)
            h.fill()
            s = h.s
            other = s.create_project("Other")
            shot = s.create_shot(other["id"], "Elsewhere", duration=24)
            cast = s.add_cast(shot["id"], h.bob["id"])
            doc = {"id": "job_z", "type": "key", "status": "approved", "created": T0 + 10, "events": [], "shot_id": shot["id"], "layer_id": cast["layer_id"],
                   "attempt": 1, "request": {}, "deps": [], "review": {"by": "user", "verdict": "approved", "ts": T0 + 900}}
            s.store.put("jobs", doc)
            mine = s.metrics(h.project["id"], since=T0, now=NOW)["drawings"]
            theirs = s.metrics(other["id"], since=T0, now=NOW)["drawings"]
            self.assertEqual((mine["asked"], mine["approved"]), (7, 4))
            self.assertEqual((theirs["asked"], theirs["approved"], theirs["first_pass"]["rate"]), (1, 1, 1.0))
            self.assertEqual(s.metrics(since=T0, now=NOW)["drawings"]["asked"], 8)          # everything together
            self.assertEqual(theirs["redraws_per_approved"], 0.0)
            with self.assertRaises(Exception):
                s.metrics("prj_nothere", since=T0, now=NOW)
            s.engine.stop()

    def test_nothing_to_go_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty = History(tmp)
            m = empty.s.metrics(since=T0, now=NOW)
            self.assertEqual((m["drawings"]["asked"], m["drawings"]["first_pass"]["rate"], m["drawings"]["redraws_per_approved"]), (0, None, None))
            self.assertEqual((m["time"]["machine_s"]["median"], m["time"]["review_wait_s"]["median"]), (None, None))
            self.assertEqual((m["screen"]["accepted_seconds"], m["screen"]["per_hour"], m["waiting"]), (0.0, 0.0, {"review": 0, "longest_s": None}))
            self.assertEqual(m["line"], "Last 2 hours: no drawings were asked for.")
            empty.s.engine.stop()

    def test_the_sentence_for_the_overview(self):
        m = self.s.metrics(since=T0, now=NOW)
        self.assertEqual(m["line"], "Last 2 hours: 4 drawings approved of 7 asked for, 67% right the first time, 1 rejected. "
                                    "2.0 s of animation accepted in all, 0.5 s for each hour of the window. "
                                    "Typically a drawing takes 80 s to draw and waits 5 min for review.")
        self.assertEqual([sm._seconds_text(x) for x in (None, 12, 80, 100, 600, 5400, 9000)], ["", "12 s", "80 s", "1.7 min", "10 min", "1.5 h", "2.5 h"])
        self.assertEqual([sm._window_label(x) for x in (1800, 7200, 86400, 7 * 86400)], ["Last 30 minutes", "Last 2 hours", "Last 24 hours", "Last 7 days"])
        overview = self.s.overview()
        self.assertIsInstance(overview["throughput"], str)
        self.assertTrue(overview["throughput"].startswith("Last 24 hours: "))


class KeptTest(unittest.TestCase):
    def test_kept_until_something_changes_and_the_overview_line_for_a_moment(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = History(tmp)
            h.fill()
            s = h.s
            a = s.metrics(since=T0)
            self.assertIs(s.metrics(since=T0), a)                              # nothing was written: the same answer
            h.job("job_new", "key", "queued", T0 + 7000)
            b = s.metrics(since=T0)
            self.assertIsNot(b, a)
            self.assertEqual(b["drawings"]["asked"], a["drawings"]["asked"] + 1)
            self.assertIs(s.metrics(since=T0), b)
            # the line the overview carries is worked out at most every few seconds, whatever is written meanwhile
            with mock.patch.object(s, "metrics", wraps=s.metrics) as spy:
                first = s.throughput_line(grace=60)
                h.job("job_newer", "key", "queued", T0 + 7100)
                self.assertEqual(s.throughput_line(grace=60), first)
                self.assertEqual(spy.call_count, 1)
                s.throughput_line(grace=0)
                self.assertEqual(spy.call_count, 2)
            s.engine.stop()

    def test_the_overview_line_is_worked_out_on_a_thread_once_there_is_one(self):
        """A big studio's numbers take seconds and everyone asks for the overview all the time: after the first line, an old one is
        answered at once while the new one is worked out on its own thread."""
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            h = History(tmp)
            h.fill()
            s = h.s
            first = s.throughput_line(grace=60, background=True)       # the first one: worked out there and then
            self.assertTrue(first)
            gate, real = threading.Event(), s.metrics

            def slow(*a, **k):
                gate.wait(5)
                return real(*a, **k)

            with mock.patch.object(s, "metrics", side_effect=slow):
                t0 = time.time()
                self.assertEqual(s.throughput_line(grace=0, background=True), first)
                self.assertLess(time.time() - t0, 1.0)
                self.assertEqual(s.throughput_line(grace=0, background=True), first)   # one thread at a time
                gate.set()
                for _ in range(200):
                    if not s._throughput_line[2]:
                        break
                    time.sleep(0.02)
            self.assertFalse(s._throughput_line[2])
            s.engine.stop()

    def test_the_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = History(tmp)
            h.fill()
            m = server._metrics(h.s, {}, {"hours": "24", "project": h.project["id"]}, {}, "claude")
            self.assertEqual(m["project_id"], h.project["id"])
            self.assertAlmostEqual(m["hours"], 24, delta=0.03)
            self.assertIsNone(server._metrics(h.s, {}, {}, {}, "user")["since"])
            self.assertEqual(server._metrics(h.s, {}, {"since": str(T0)}, {}, "user")["since"], T0)
            h.s.engine.stop()


class StoreTest(unittest.TestCase):
    def test_rows_and_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = History(tmp)
            h.fill()
            store = h.s.store
            n = store.coll_rev("jobs")
            rows = store.rows("jobs", ["id", "status", "review.ts", "events"], type=("key",), status="rejected")
            self.assertEqual([(r["id"], r["status"], r["review.ts"]) for r in rows], [("job_c", "rejected", T0 + 860)])
            self.assertEqual([e["status"] for e in rows[0]["events"]], ["queued", "running", "review", "rejected"])      # (an array comes back parsed)
            self.assertEqual({r["id"] for r in store.rows("jobs", ["id"], type=("inbetween", "key"))}, {"job_a", "job_b", "job_c", "job_d", "job_e", "job_f", "job_g", "job_h"})
            self.assertEqual(store.rows("jobs", ["id"], since=time.time() + 100), [])                  # (written at or after a time)
            self.assertEqual(store.rows("jobs", ["review.ts"], id="job_g"), [{"review.ts": None}])
            with self.assertRaises(ValueError):
                store.rows("jobs", ["id; drop table docs"])
            store.put("jobs", {"id": "job_x", "type": "key"})
            self.assertEqual(store.coll_rev("jobs"), n + 1)
            store.delete("jobs", "job_x")
            self.assertEqual(store.coll_rev("jobs"), n + 2)
            self.assertEqual(store.coll_rev("shots"), store.coll_rev("shots"))
            h.s.engine.stop()


if __name__ == "__main__":
    unittest.main()
