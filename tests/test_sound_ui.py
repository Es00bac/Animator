"""The sound interface's arithmetic (web/js/sound-math.js), run under node and compared with the Python that decides the same things.

The interface says what a take will cost, what the voice is given, where a cue plays and how loud, and which mouth the mannequin
makes at a frame; the studio decides all of that for real (animator/audio.py, animator/lipsync.py), so the two must agree: the
delivery tags and the estimate, the slice of the take that the mix uses (delay, start inside the take, length, level, fades), the
mouth at a frame, and the out-of-date test. No browser, no ElevenLabs, no model turn.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")

sys.path.insert(0, str(ROOT))
from animator import audio, config, guide_mesh, server  # noqa: E402
import numpy as np  # noqa: E402

SCRIPT = r"""
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const M = await import(pathToFileURL(`${process.env.WEB_JS}/sound-math.js`).href);
const spec = JSON.parse(readFileSync(0, 'utf8'));
const out = {};
out.tags = spec.tags.map((d) => M.deliveryTags(...d));
out.supports = spec.models.map((m) => M.supportsTags(m));
out.chars = spec.chars.map(([cue, fps, model]) => M.estimateChars(cue, fps, model));
out.mouth = spec.mouth.map(([shot, cast, f]) => M.mouthAt(shot, cast, f));
out.stale = spec.stale.map((c) => M.staleWhy(c));
out.plans = spec.plans.map(({ cue, fps, duration, samples }) => {
  const p = M.playPlan(cue, 0, fps, duration);
  if (!p) return null;
  const at = (pts, t) => {   // the gain the plan's points give t seconds after it starts sounding
    for (let i = 1; i < pts.length; i++) if (t <= pts[i][0] + 1e-12) { const [t0, g0] = pts[i - 1], [t1, g1] = pts[i]; return t1 > t0 ? g0 + ((g1 - g0) * (t - t0)) / (t1 - t0) : g1; }
    return pts[pts.length - 1][1];
  };
  const end = duration / fps;
  return { delay: p.delay, offset: p.offset, play: Math.min(p.delay + p.play, end) - p.delay, loop: p.loop,
    gains: samples.map((t) => p.gain(t)), byPoints: samples.map((t) => at(p.points, t)) };
});
// What starting in the middle does: nothing for a sound that is over, the rest of one that is under way.
const mid = { start: 24, text: 'x', kind: 'sfx', length: 48, volume_db: 0, fade_in: 0, fade_out: 0, loop: false, take: { blob: 'b', ext: 'mp3', seconds: 4 } };
out.mid = [M.playPlan(mid, 60, 24, 144), M.playPlan(mid, 72, 24, 144), M.playPlan(mid, 12, 24, 144)].map((p) => p && { delay: p.delay, offset: p.offset, play: p.play });
const looped = { ...mid, loop: true, length: 144, take: { blob: 'b', ext: 'mp3', seconds: 2.5 } };
const lp = M.playPlan(looped, 100, 24, 144);
out.loop = { offset: lp.offset, play: lp.play, loop: lp.loop };
// Waveform peaks: the loudest sample of each stretch, scaled so the loudest is 1.
const ch = new Float32Array(1000);
for (let i = 0; i < 1000; i++) ch[i] = i === 130 ? -0.25 : i === 910 ? 0.5 : 0.05;
const pk = M.peaksOf([ch], 1000, 100);
out.peaks = { n: pk.peaks.length, per: pk.perSecond, max: Math.max(...pk.peaks), at: [pk.peaks[13], pk.peaks[91], pk.peaks[0]], between: M.peakBetween(pk, 0.1, 0.2) };
// Rows for blocks that overlap.
const items = [{ a: 0, b: 10 }, { a: 5, b: 15 }, { a: 10, b: 20 }, { a: 12, b: 14 }, { a: 30, b: 40 }];
out.pack = { rows: M.pack(items), subs: items.map((i) => i.sub) };
// The state of a cue from its takes.
const T = (...s) => s.map((status, i) => ({ job_id: `j${i}`, status }));
const base = { kind: 'sfx', text: 'a', start: 0, take: null, takes_info: [] };
const s = (c) => { const r = M.cueState({ ...base, ...c }); return [r.state, r.busy, r.pending, r.problem]; };
out.state = [s({}), s({ takes_info: T('queued') }), s({ takes_info: T('running') }), s({ takes_info: T('review') }), s({ takes_info: T('failed') }),
  s({ take: { seconds: 1, text: 'a' }, stale: false }), s({ take: { seconds: 1, text: 'a' }, stale: true }), s({ take: { seconds: 1, text: 'a' }, stale: false, takes_info: T('review') })];
out.novoice = [M.cueState({ ...base, kind: 'dialog' }).novoice, M.cueState({ ...base, kind: 'dialog', voice: { voice_id: 'v' } }).novoice];
// Who speaks with which voice: its own, else the character's it is made from (Studio.voice_of), and a cycle ends.
const assets = [{ id: 'a', voice: { name: 'Roger' }, parents: [] }, { id: 'b', parents: ['a'] }, { id: 'c', parents: ['b', 'a'] }, { id: 'd', parents: [] }, { id: 'e', parents: ['f'] }, { id: 'f', parents: ['e'] }];
out.voices = assets.map((a) => { const v = M.voiceOfAsset(a, assets); return v && [v.voice.name, v.from.id]; });
process.stdout.write(JSON.stringify(out));
"""


def _cue(kind, start, text="Hello there", **kw):
    cue = {"id": f"cue_{kind}{start}", "kind": kind, "start": start, "text": text, "cast_id": "c1" if kind == "dialog" else None,
           "direction": "", "length": None, "volume_db": audio.DEFAULTS[kind]["volume_db"], "fade_in": 0, "fade_out": 0,
           "loop": audio.DEFAULTS[kind]["loop"], "take": None, "takes": [], "lipsync": None, "history": []}
    cue.update(kw)
    return cue


def _take(seconds, text="Hello there", direction="", length=None):
    return {"job": "job_1", "blob": "b" * 64, "ext": "mp3", "seconds": seconds, "text": text, "direction": direction, "length": length}


class _Store:
    """Just enough of the store for audio.mix_tracks: every blob exists."""

    def has_blob(self, blob, ext):
        return True

    def blob_path(self, blob, ext):
        return Path("/nowhere") / f"{blob}.{ext}"


@unittest.skipUnless(NODE, "node is not installed")
class SoundMathTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fps, duration = 24, 144
        cls.fps, cls.duration = fps, duration
        cls.tags = [["whispering, urgent"], ["whispering", "calmer, slower"], ["[laughs]; very very very very long phrase here"], [""], ["  angry,  fast ", "angry"],
                    ["a b c d", "a b c d e"], ["out of breath\nshaking"]]
        cls.models = ["eleven_v3", "eleven_v3_alpha", "eleven_multilingual_v2", "eleven_flash_v2_5", "eleven_turbo_v2_5", "", "other"]
        cls.chars = [(_cue("dialog", 0, "Hello there"), "eleven_v3"), (_cue("dialog", 0, "Hello there", direction="whispering, urgent"), "eleven_v3"),
                     (_cue("dialog", 0, "Hello there", direction="whispering"), "eleven_multilingual_v2"), (_cue("dialog", 0, "Hello there"), "eleven_flash_v2_5"),
                     (_cue("sfx", 0, "door"), "eleven_v3"), (_cue("sfx", 0, "door", length=48), "eleven_v3"), (_cue("sfx", 0, "door", length=1), "eleven_v3"),
                     (_cue("sfx", 0, "door", length=24 * 90), "eleven_v3"), (_cue("music", 0, "tune"), "eleven_v3"), (_cue("music", 0, "tune", length=24 * 2), "eleven_v3"),
                     (_cue("music", 0, "tune", length=24 * 1000), "eleven_v3"), (_cue("ambience", 0, "rain", length=96), "")]
        lip = {"fps": 24, "frames": ["rest", "small", "wide", "round", "closed", "ee", "teeth", "small", "rest"], "estimated": False}
        lip30 = {"fps": 30, "frames": ["closed", "wide", "wide", "round", "ee", "small"], "estimated": False}
        cls.shot = {"id": "s1", "fps": 24, "duration": duration, "audio": [
            _cue("dialog", 10, take=_take(0.4), lipsync=lip), _cue("dialog", 60, take=_take(0.2), lipsync=lip30), _cue("dialog", 100, cast_id="c2", take=_take(0.4), lipsync=lip),
            _cue("dialog", 120, take=None, lipsync=None), _cue("sfx", 4, take=_take(1.0)), _cue("dialog", 130, take=_take(1.0), lipsync=None)]}
        cls.mouth = [(cast, f) for cast in ("c1", "c2", "nobody") for f in list(range(-3, 25)) + list(range(58, 70)) + list(range(98, 112)) + [119, 125, 131, 143]]
        cls.stale = [_cue("dialog", 0, "Hi", take=_take(1.0, "Hi")), _cue("dialog", 0, "Hi!", take=_take(1.0, "Hi")), _cue("dialog", 0, "Hi", direction="soft", take=_take(1.0, "Hi")),
                     _cue("sfx", 0, "door", length=48, take=_take(2.0, "door", length=48)), _cue("sfx", 0, "door", length=30, take=_take(2.0, "door", length=48)),
                     _cue("sfx", 0, "door", take=_take(2.0, "door")), _cue("music", 0, "tune", length=100, take=_take(4.0, "tune", length=100)), _cue("music", 0, "tune")]
        plans = [(_cue("dialog", 6, take=_take(1.9)), "a spoken line"),
                 (_cue("sfx", 36, length=36, take=_take(3.0)), "an effect cut short by its length"),
                 (_cue("sfx", 36, length=100, take=_take(2.0)), "an effect shorter than its length"),
                 (_cue("music", 0, length=144, volume_db=-14, fade_in=12, fade_out=24, take=_take(20.0)), "music faded in and out"),
                 (_cue("ambience", 10, length=100, loop=True, fade_in=6, fade_out=6, take=_take(4.0)), "a looped ambience"),
                 (_cue("sfx", 130, volume_db=-3, fade_out=12, take=_take(3.0)), "an effect that runs past the end of the shot (no fade-out)"),
                 (_cue("dialog", 0, volume_db=3.5, fade_in=4, take=_take(0.5)), "a line at the very start, louder"),
                 (_cue("sfx", 20, take=None), "no take: no sound")]
        cls.plans = plans
        cls.js = cls._run(plans)

    @classmethod
    def _run(cls, plans):
        spec = {"tags": cls.tags, "models": cls.models, "chars": [[c, cls.fps, m] for c, m in cls.chars], "mouth": [[cls.shot, cast, f] for cast, f in cls.mouth],
                "stale": cls.stale,
                "plans": [{"cue": c, "fps": cls.fps, "duration": cls.duration, "samples": [0, 0.05, 0.1, 0.25, 0.5, 0.9, 1.0, 1.4, 2.0, 2.6, 3.4, 5.0, 8.0, 15.0]} for c, _ in plans]}
        env = dict(os.environ, WEB_JS=str(ROOT / "web" / "js"))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", SCRIPT], input=json.dumps(spec), env=env, capture_output=True, text=True, timeout=120)
        if run.returncode:
            raise AssertionError(f"node could not run the sound checks: {run.stderr.strip()[:1500]}")
        return json.loads(run.stdout)

    def test_delivery_tags_and_the_models_that_read_them(self):
        for args, got in zip(self.tags, self.js["tags"]):
            self.assertEqual(got, audio.delivery_tags(*args), args)
        for model, got in zip(self.models, self.js["supports"]):
            self.assertEqual(got, audio.supports_tags(model), model)

    def test_a_take_costs_what_the_studio_says(self):
        for (cue, model), got in zip(self.chars, self.js["chars"]):
            seconds = cue["length"] / self.fps if cue.get("length") else None
            if cue["kind"] == "dialog":
                text = (audio.delivery_tags(cue["direction"]) + " " if audio.supports_tags(model) and audio.delivery_tags(cue["direction"]) else "") + cue["text"]
                want = audio.estimate_chars("dialog", text, model=model)
            else:
                want = audio.estimate_chars(cue["kind"], seconds=audio.clamp_seconds(cue["kind"], seconds))
            self.assertEqual(got, want, (cue["kind"], cue["text"], cue.get("length"), model))

    def test_the_mouth_at_a_frame_is_the_studios(self):
        self.assertGreater(len({m for m in self.js["mouth"] if m}), 4)
        for (cast, f), got in zip(self.mouth, self.js["mouth"]):
            self.assertEqual(got, audio.mouth_at(self.shot, cast, f), (cast, f))

    def test_out_of_date_is_decided_the_same_way(self):
        for cue, got in zip(self.stale, self.js["stale"]):
            self.assertEqual(got is not None, audio.is_stale(cue), (cue["kind"], cue["text"], cue.get("length"), got))
        self.assertEqual(self.js["stale"][1], "words")
        self.assertEqual(self.js["stale"][2], "delivery")
        self.assertEqual(self.js["stale"][4], "length")

    def test_a_cue_plays_the_slice_the_export_mixes(self):
        """Starting at frame 0 the player schedules the same delay, length, level and fades as the mix's ffmpeg graph."""
        shot = {"id": "s", "fps": self.fps, "duration": self.duration}
        compared = faded = 0
        for (cue, what), got in zip(self.plans, self.js["plans"]):
            tracks, _skipped = audio.mix_tracks(_Store(), [({**shot, "audio": [cue]}, 0.0)], self.duration / self.fps)
            if not tracks:
                self.assertIsNone(got, what)
                continue
            t = tracks[0]
            self.assertIsNotNone(got, what)
            self.assertAlmostEqual(got["delay"], t["delay"], places=6, msg=what)
            self.assertAlmostEqual(got["offset"], t["skip"], places=6, msg=what)
            self.assertAlmostEqual(got["play"], t["dur"], places=6, msg=what)
            self.assertEqual(got["loop"], t["loop"], what)
            compared += 1
            for time, g, by_points in zip([0, 0.05, 0.1, 0.25, 0.5, 0.9, 1.0, 1.4, 2.0, 2.6, 3.4, 5.0, 8.0, 15.0], got["gains"], got["byPoints"]):
                if time > t["dur"] + 1e-9:
                    continue
                want = 10 ** (t["db"] / 20)
                if t["fade_in"] > 0.001:
                    want *= min(1.0, time / t["fade_in"])
                if t["fade_out"] > 0.001:
                    want *= min(1.0, max(0.0, 1.0 - (time - t["fade_out_at"]) / t["fade_out"]))
                self.assertAlmostEqual(g, want, places=6, msg=f"{what} at {time} s")
                self.assertAlmostEqual(by_points, g, places=6, msg=f"{what}: the points follow the gain at {time} s")
                faded += 0.0 < want / 10 ** (t["db"] / 20) < 1.0   # a moment inside a fade
        self.assertEqual(compared, 7)
        self.assertGreater(faded, 5)

    def test_starting_in_the_middle(self):
        """Playing from frame 60 of an effect that runs 24-72 joins it 36 frames in; from 72 it is over; before it, it waits."""
        under_way, over, waiting = self.js["mid"]
        self.assertAlmostEqual(under_way["offset"], 1.5)
        self.assertAlmostEqual(under_way["play"], 0.5)
        self.assertAlmostEqual(under_way["delay"], 0.0)
        self.assertIsNone(over)
        self.assertAlmostEqual(waiting["delay"], 0.5)
        self.assertAlmostEqual(waiting["offset"], 0.0)
        # a looped sound wraps its take: it began at 1 s, so at frame 100 (4.1667 s) it is 3.1667 s in, which is 0.6667 s into the 2.5 s take
        self.assertTrue(self.js["loop"]["loop"])
        self.assertAlmostEqual(self.js["loop"]["offset"], (100 / 24 - 1.0) % 2.5, places=6)

    def test_waveform_peaks_and_rows(self):
        p = self.js["peaks"]
        self.assertEqual(p["n"], 100)
        self.assertAlmostEqual(p["per"], 100.0)
        self.assertAlmostEqual(p["max"], 1.0)
        self.assertAlmostEqual(p["at"][1], 1.0)        # the 0.5 at sample 910 is the loudest and becomes 1
        self.assertAlmostEqual(p["at"][0], 0.5, places=2)   # the -0.25 at sample 130
        self.assertAlmostEqual(p["at"][2], 0.1, places=2)   # the quiet floor
        self.assertAlmostEqual(p["between"], 0.5, places=2)
        self.assertEqual(self.js["pack"]["rows"], 3)
        self.assertEqual(self.js["pack"]["subs"], [0, 1, 0, 2, 0])

    def test_voices_come_from_the_character_when_a_cue_has_none_of_its_own(self):
        self.assertEqual(self.js["voices"], [["Roger", "a"], ["Roger", "a"], ["Roger", "a"], None, None, None])

    def test_states_in_plain_words(self):
        states = self.js["state"]
        self.assertEqual(states[0][0], "none")
        self.assertEqual(states[1][:2], ["queued", False])
        self.assertEqual(states[2][:2], ["queued", True])      # recording now: queued, and busy
        self.assertEqual(states[3][0], "review")
        self.assertEqual(states[4][0], "none")
        self.assertTrue(states[4][3])                          # and says why
        self.assertEqual(states[5][0], "approved")
        self.assertEqual(states[6][0], "stale")
        self.assertEqual(states[7][:3], ["approved", False, "review"])   # a newer take waits beside the one in use
        self.assertEqual(self.js["novoice"], [True, False])


# The browser mannequin's mouth (web/js/rig3d.js) against the guide image's (animator/guide_mesh.py _mouth_mask): the same shapes in the
# same proportions, drawn into a recording stand-in for a canvas.
DRAW = r"""
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const R = await import(pathToFileURL(`${process.env.WEB_JS}/rig3d.js`).href);
const spec = JSON.parse(readFileSync(0, 'utf8'));
// A canvas context that remembers each filled path: [{style, points: [[x, y]], arcs}].
function recorder() {
  const fills = [];
  let path = null, style = '';
  const g = new Proxy({ globalAlpha: 1, set fillStyle(v) { style = v; }, get fillStyle() { return style; } }, {
    get(t, k) {
      if (k in t) return t[k];
      if (k === 'getTransform') return () => ({ a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 });
      if (k === 'beginPath') return () => { path = { points: [], arcs: 0 }; };
      if (k === 'moveTo' || k === 'lineTo') return (x, y) => path && path.points.push([x, y]);
      if (k === 'ellipse' || k === 'arc' || k === 'rect' || k === 'roundRect') return () => path && path.arcs++;
      if (k === 'fill') return () => path && fills.push({ style, points: path.points.slice(), arcs: path.arcs });
      if (k === 'createLinearGradient' || k === 'createRadialGradient') return () => ({ addColorStop() {} });
      return () => undefined;
    },
    set(t, k, v) { t[k] = v; return true; },
  });
  return { g, fills };
}
const out = {};
for (const shape of spec.shapes) {
  const { g, fills } = recorder();
  R.drawMannequins(g, spec.rig, spec.shot, 0, null, 1600, 900, { camera: spec.camera, mouths: shape === 'none' ? undefined : { c1: shape } });
  // the mouth: a filled outline of many points and no arcs, in the dark face color (facets are triangles, the nose a triangle and an ellipse)
  const polys = fills.filter((f) => f.points.length >= 12 && f.arcs === 0);
  const box = (pts) => { const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]); return [Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys)]; };
  out[shape] = { mouths: polys.length, size: polys[0] ? box(polys[0].points) : null, teethSize: polys[1] ? box(polys[1].points) : null, dark: polys[0]?.style || '', light: polys[1]?.style || '' };
}
// An onion-skin figure and a head turned away draw no mouth.
const ghost = recorder();
R.drawMannequins(ghost.g, spec.rig, spec.shot, 0, null, 1600, 900, { camera: spec.camera, ghost: true, mouths: { c1: 'wide' } });
out.ghost = ghost.fills.filter((f) => f.points.length >= 12 && f.arcs === 0).length;
const behind = recorder();
R.drawMannequins(behind.g, spec.rig, spec.shot, 0, null, 1600, 900, { camera: { ...spec.camera, pos: [0, 1.4, -4.5] }, mouths: { c1: 'wide' } });
out.behind = behind.fills.filter((f) => f.points.length >= 12 && f.arcs === 0).length;
process.stdout.write(JSON.stringify(out));
"""


def _mask_size(shape):
    """Width and height of a shape's mask in guide_mesh (the head-radius units of the face disc)."""
    xs = np.linspace(-0.5, 0.5, 2001, dtype=np.float32)
    ys = np.linspace(-0.2, 0.2, 801, dtype=np.float32)
    x, y = np.meshgrid(xs, ys)
    hit = guide_mesh._mouth_mask(x, y, shape)
    cols, rows = np.flatnonzero(hit.any(axis=0)), np.flatnonzero(hit.any(axis=1))
    return float(xs[cols.max()] - xs[cols.min()]), float(ys[rows.max()] - ys[rows.min()])


@unittest.skipUnless(NODE, "node is not installed")
class MouthDrawingTest(unittest.TestCase):
    SHAPES = ["rest", "closed", "small", "wide", "round", "teeth", "ee"]

    @classmethod
    def setUpClass(cls):
        rig = json.loads(json.dumps(server._rig(None, {}, {}, {}, "user")))
        shot = {"cast": [{"id": "c1", "keys": [], "body": {}}], "camera3d": {"keys": []}, "fps": 24}
        camera = {"pos": [0.0, 1.4, 4.5], "target": [0.0, 1.0, 0.0], "fov": 40, "roll": 0}
        env = dict(os.environ, WEB_JS=str(ROOT / "web" / "js"))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", DRAW], input=json.dumps({"rig": rig, "shot": shot, "camera": camera,
                             "shapes": ["none", *cls.SHAPES]}), env=env, capture_output=True, text=True, timeout=120)
        if run.returncode:
            raise AssertionError(f"node could not draw the mannequin: {run.stderr.strip()[:1500]}")
        cls.js = json.loads(run.stdout)

    def test_every_lip_sync_shape_has_its_own_mouth(self):
        for shape in self.SHAPES:
            self.assertEqual(self.js[shape]["mouths"], 2 if shape == "teeth" else 1, shape)   # teeth: the mouth and the row of teeth over it
        self.assertEqual(self.js["none"]["mouths"], 1)   # nobody speaking: the plain resting line, as in the guide image
        self.assertEqual(self.js["none"]["size"], self.js["rest"]["size"])

    def test_the_shapes_have_the_proportions_of_the_guide_images(self):
        want = {shape: _mask_size(shape) for shape in self.SHAPES}
        base_w = self.js["rest"]["size"][0] / want["rest"][0]   # pixels per unit of the face
        for shape in self.SHAPES:
            w, h = self.js[shape]["size"]
            self.assertAlmostEqual(w / base_w, want[shape][0], delta=0.015, msg=f"{shape} width")
            self.assertAlmostEqual(h / base_w, want[shape][1], delta=0.012, msg=f"{shape} height")

    def test_teeth_are_light_and_the_mouth_dark(self):
        self.assertNotEqual(self.js["teeth"]["dark"], self.js["teeth"]["light"])
        tw, th = self.js["teeth"]["teethSize"]
        mw, mh = self.js["teeth"]["size"]
        self.assertLess(tw, mw)     # a row of teeth narrower than the lips
        self.assertLess(th, mh)

    def test_no_mouth_on_an_onion_skin_or_a_head_turned_away(self):
        self.assertEqual(self.js["ghost"], 0)
        self.assertEqual(self.js["behind"], 0)


@unittest.skipUnless(NODE, "node is not installed")
class ReviewClassesTest(unittest.TestCase):
    """Settings and the Agents tab list one row per review class (web/js/review.js CLASS_LABEL) and Settings saves the whole
    review_policy from those rows. A class missing there (sound was) would be dropped from the saved policy and come back as its
    default: the rows must be exactly the classes the studio has."""

    def test_a_row_for_every_review_class_of_the_studio(self):
        script = ("import { pathToFileURL } from 'node:url';"
                  "const R = await import(pathToFileURL(`${process.env.WEB_JS}/review.js`).href);"
                  "process.stdout.write(JSON.stringify({labels: Object.keys(R.CLASS_LABEL), hints: Object.keys(R.CLASS_HINT)}));")
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", script], env=dict(os.environ, WEB_JS=str(ROOT / "web" / "js")),
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr[:800])
        got = json.loads(run.stdout)
        classes = set(config.DEFAULT_SETTINGS["review_policy"])
        self.assertIn("audio", classes)
        self.assertEqual(set(got["labels"]), classes)
        self.assertEqual(set(got["hints"]), classes)   # and every row says in words what it decides


LIBRARY_SCRIPT = r"""
import { pathToFileURL } from 'node:url';
const M = await import(pathToFileURL(`${process.env.WEB_JS}/voice-library-model.js`).href);
const voice = { voice_id: 'v1', name: 'Lyra', gender: 'female', age: 'young', accent: 'american', language: 'en', use_case: 'characters_animation',
  descriptive: 'cute', category: 'professional', cloned_by_count: 1234 };
const words = (list) => list.map(([v]) => v);
process.stdout.write(JSON.stringify({
  words: { gender: words(M.GENDERS), age: words(M.AGES), use_case: words(M.USES), category: words(M.KINDS), language: words(M.LANGUAGES), accent: M.ACCENTS },
  page: M.PAGE, start: M.startFilters(),
  query: [M.libraryQuery({ ...M.startFilters(), search: ' warm  ', gender: 'female', accent: '' }), M.libraryQuery(M.startFilters(), '2'), M.libraryQuery({})],
  key: [M.libraryKey({ ...M.startFilters(), gender: 'male' }), M.libraryKey({ ...M.startFilters(), gender: 'male' }), M.libraryKey(M.startFilters())],
  chips: [M.voiceChips(voice, { language: 'en' }),
    M.voiceChips({ ...voice, language: 'pl', accent: 'standard', category: 'high_quality', descriptive: 'soft_spoken' }, { language: 'en' }),
    M.voiceChips({ gender: 'neutral' }, {}), M.voiceChips({ accent: 'new zealand' }, {})],
  pop: [M.popularity(voice), M.popularity({ cloned_by_count: 1 }), M.popularity({ cloned_by_count: 0 }), M.popularity({})],
  lines: [M.countLine({ loading: true }), M.countLine({ error: 'boom' }), M.countLine({ shown: 0 }), M.countLine({ shown: 12, total: 117, more: true }),
    M.countLine({ shown: 5, total: 5 }), M.countLine({ shown: 1, total: 1 }), M.countLine({ shown: 12, total: null, more: true })],
}));
"""


@unittest.skipUnless(NODE, "node is not installed")
class VoiceLibraryModelTest(unittest.TestCase):
    """The Voice Library search of a character's Voice tab (web/js/voice-library-model.js) under node: the question it asks of
    GET /api/voices/library, the words its filters offer (the studio must accept every one) and how a voice is told in words."""

    @classmethod
    def setUpClass(cls):
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", LIBRARY_SCRIPT], env=dict(os.environ, WEB_JS=str(ROOT / "web" / "js")),
                             capture_output=True, text=True, timeout=60)
        assert run.returncode == 0, run.stderr[:800]
        cls.got = json.loads(run.stdout)

    def test_every_word_the_filters_offer_is_one_the_studio_accepts(self):
        from animator import elevenlabs
        words = self.got["words"]
        for key in ("gender", "age", "use_case", "category", "language", "accent"):
            for word in (w for w in words[key] if w):
                self.assertEqual(elevenlabs.library_query(**{key: word})[key], word, f"{key} {word}")
        self.assertEqual(sorted(w for w in words["use_case"] if w), sorted(elevenlabs.LIBRARY_USES))   # and no word is missing
        self.assertEqual(sorted(w for w in words["gender"] if w), sorted(elevenlabs.LIBRARY_GENDERS))
        self.assertEqual(sorted(w for w in words["age"] if w), sorted(elevenlabs.LIBRARY_AGES))
        self.assertLessEqual({w for w in words["category"] if w}, set(elevenlabs.LIBRARY_CATEGORIES))
        start = self.got["start"]
        self.assertEqual(start, {"search": "", "gender": "", "age": "", "accent": "", "language": "en", "use_case": "characters_animation",
                                 "category": "professional"})
        self.assertEqual(elevenlabs.library_query(**start, limit=self.got["page"])["page_size"], 12)

    def test_the_question_it_asks_has_only_what_was_chosen(self):
        a, b, c = self.got["query"]
        self.assertEqual(a, "limit=12&search=warm&gender=female&language=en&use_case=characters_animation&category=professional")
        self.assertEqual(b, "limit=12&language=en&use_case=characters_animation&category=professional&page_token=2")
        self.assertEqual(c, "limit=12")
        one, two, other = self.got["key"]
        self.assertEqual(one, two)           # the same filters keep the same answer
        self.assertNotEqual(one, other)

    def test_a_voice_is_told_in_words(self):
        first, second, bare, accent = self.got["chips"]
        self.assertEqual(first, ["Female", "Young", "American accent", "Characters & animation", "Cute"])   # (English was asked for)
        self.assertEqual(second, ["Female", "Young", "Polish", "Characters & animation", "Soft spoken", "High quality"])
        self.assertEqual(bare, ["Neutral"])
        self.assertEqual(accent, ["New Zealand accent"])
        self.assertEqual(self.got["pop"], ["Added by 1,234 people", "Added by 1 person", "", ""])
        self.assertEqual(self.got["lines"], ["Asking ElevenLabs…", "Could not search the Voice Library: boom",
                                             "No voice matches. Try fewer filters or other words.", "117 voices match. Showing 12.",
                                             "5 voices match.", "1 voice matches.", "12 voices so far."])


@unittest.skipUnless(NODE, "node is not installed")
class SoundModulesParseTest(unittest.TestCase):
    """The sound modules need a browser to run, but they must at least be valid modules."""

    def test_every_sound_module_parses(self):
        names = ["sound.js", "sound-math.js", "sound-player.js", "sound-actions.js", "sound-editor.js", "timeline-sound.js", "review-sound.js", "voices.js", "voice-library.js", "voice-library-model.js", "settings.js",
                 "review.js", "timeline.js", "timeline-model.js", "timeline-draw.js", "timeline-actions.js", "ws-center.js", "workspaces.js", "agents.js", "app.js",
                 "director.js", "rig3d.js", "compositor.js", "viewport.js", "stage.js", "shotpanel.js", "shotpanel-export.js"]
        with tempfile.TemporaryDirectory() as tmp:
            for name in names:
                copy = Path(tmp) / (name[:-3] + ".mjs")
                copy.write_text((ROOT / "web" / "js" / name).read_text("utf-8"), "utf-8")
                run = subprocess.run([NODE, "--check", str(copy)], capture_output=True, text=True, timeout=60)
                self.assertEqual(run.returncode, 0, f"{name}: {run.stderr[:400]}")


if __name__ == "__main__":
    unittest.main()
