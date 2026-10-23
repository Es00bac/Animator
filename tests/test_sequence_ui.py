"""The interface of the sequence review, offline under node: which run opens, how it plays, where each flag is, the addresses of the
pictures, what a drawing can be compared with, and what a flag turns into (a note on its frames, a redraw with its note). The
studio's own review of a faulty run (animator/sequence.py) is fed to the same functions, so the two sides agree on the answer's
shape. The dialog itself (web/js/sequence.js) is looked at by hand in headless Firefox."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from animator import sequence, server  # noqa: E402
from test_sequence import Run, swap_rb  # noqa: E402

NODE = shutil.which("node")

SCRIPT = r"""
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';
const M = await import(pathToFileURL(process.env.JS + '/sequence-math.js').href);
const result = JSON.parse(process.env.RESULT);
const under = JSON.parse(process.env.UNDER);   // the same run with the redraw waiting for review standing in its frame

// 1. The run that opens: the selected frames (cut to what the view takes), else the frames around the playhead.
{
  assert.deepEqual(M.openingRange({ range: { start: 10, end: 20, primary: 14 }, duration: 100 }), { start: 10, end: 20, notice: '' });
  const long = M.openingRange({ range: { start: 0, end: 199, primary: 150 }, duration: 200 });
  assert.equal(long.end - long.start + 1, M.MAX_VIEW_FRAMES);
  assert.ok(long.start <= 150 && 150 <= long.end, 'the run keeps the primary frame');
  assert.match(long.notice, /longer than 96 frames/);
  assert.deepEqual(M.openingRange({ range: { start: 30, end: 30, primary: 30 }, duration: 100 }), { start: 22, end: 38, notice: '' });
  assert.deepEqual(M.openingRange({ range: null, frame: 3, duration: 100 }), { start: 0, end: 11, notice: '' });
  assert.deepEqual(M.openingRange({ range: null, frame: 98, duration: 100 }), { start: 90, end: 99, notice: '' });
  assert.deepEqual(M.openingRange({ range: null, frame: 5, duration: 4 }), { start: 0, end: 3, notice: '' });
  assert.deepEqual(M.clampRange(20, 5, 100), { start: 5, end: 20 });
  assert.deepEqual(M.clampRange(-4, 500, 100), { start: 0, end: 95 });
  assert.deepEqual(M.clampRange('x', '7', 10), { start: 0, end: 7 });
}

// 2. Playing: the next frame, looping, stopping, stepping, the pace.
{
  assert.deepEqual(M.nextFrame(3, 2, 6, true), { f: 4, stop: false });
  assert.deepEqual(M.nextFrame(6, 2, 6, true), { f: 2, stop: false });
  assert.deepEqual(M.nextFrame(6, 2, 6, false), { f: 6, stop: true });
  assert.deepEqual(M.nextFrame(0, 2, 6, false), { f: 2, stop: false });
  assert.equal(M.stepFrame(3, 2, 6, -9), 2); assert.equal(M.stepFrame(3, 2, 6, 1e9), 6); assert.equal(M.stepFrame(3, 2, 6, 1), 4);
  assert.equal(M.frameDelay(24, 1), 1000 / 24); assert.equal(M.frameDelay(24, 0.25), 4000 / 24); assert.equal(M.frameDelay(0, 0), 1000 / 24);
  assert.deepEqual(M.SPEEDS.map((s) => s[0]), [0.25, 0.5, 1]);
}

// 3. Flags of the studio's own review of a faulty run: where they are and how bad.
{
  const kinds = result.flags.map((f) => f.kind).sort();
  assert.deepEqual(kinds, ['palette', 'silhouette']);
  const by = M.flagsByFrame(result.flags);
  const pal = result.flags.find((f) => f.kind === 'palette'), pop = result.flags.find((f) => f.kind === 'silhouette');
  for (let f = pal.frames[0]; f <= pal.frames[1]; f++) assert.ok(by.get(f).includes(pal));
  assert.ok(!(by.get(pal.frames[0] - 1) || []).includes(pal), 'a flag covers its frames and no others');
  assert.equal(M.worstSeverity([pal, pop]), [pal.severity, pop.severity].sort((a, b) => M.severityRank(a) - M.severityRank(b))[0]);
  assert.equal(M.worstSeverity([]), null); assert.equal(M.worstSeverity(null), null);
  const hit = M.flagAt(result.flags, pop.frame);
  assert.ok(hit && hit.frames[0] <= pop.frame && pop.frame <= hit.frames[1], 'the flag at a frame is one that covers it');
  assert.equal(M.flagAt(result.flags, 999), null);
  assert.deepEqual(M.sortFlags(result.flags).map((f) => f.frame), [...result.flags.map((f) => f.frame)].sort((a, b) => a - b));
  assert.match(M.headline(result), /^2 flags in frames 0–11: /);
  assert.match(M.headline({ ...result, flags: [], counts: {} }), /^Nothing flagged in frames 0–11/);
  assert.equal(M.headline(null), '');
  // what could not be checked is said, with why: nothing is skipped silently
  assert.equal(M.notChecked([]), ''); assert.equal(M.notChecked(null), '');
  const unchecked = [{ check: 'pose', reason: 'only 2% of Bob is in the picture' }, { check: 'pose', reason: 'another' }, { check: 'feet', reason: 'none is planted' }];
  assert.equal(M.notChecked(unchecked), 'pose: only 2% of Bob is in the picture; feet: none is planted');
  assert.equal(M.headline({ ...result, flags: [], counts: {}, unchecked }),
    'Nothing flagged in frames 0–11, though not everything could be checked: pose: only 2% of Bob is in the picture; feet: none is planted. Look at it anyway.');
  assert.match(M.headline({ ...result, unchecked: [{ check: 'size', reason: 'too little shows' }] }), /^2 flags in frames 0–11: .*\. Not checked, and why: size: too little shows\.$/);
  assert.equal(M.framesWord(4, 4), 'frame 4'); assert.equal(M.framesWord(4, 9), 'frames 4–9'); assert.equal(M.plural(1, 'flag'), '1 flag'); assert.equal(M.plural(2, 'flag'), '2 flags');
  for (const k of Object.keys(M.KIND_LABEL)) assert.ok(M.KIND_HINT[k], `${k} has a hint`);
  for (const f of result.flags) assert.ok(M.KIND_LABEL[f.kind] === f.label, 'the label the studio gives is the label the interface uses');
}

// 4. Picture addresses: only what is asked for is said; a candidate in place of a drawing travels as use + at.
{
  assert.equal(M.frameUrl('sht_1', 'lyr_2', 5), '/api/shots/sht_1/sequence/frame.png?layer=lyr_2&f=5&w=560');
  assert.equal(M.frameUrl('sht_1', 'lyr_2', 0, { width: 140, window: [1.5, 2, 300, 200], overlay: true, plain: true, use: 'ab', at: 3 }),
    '/api/shots/sht_1/sequence/frame.png?layer=lyr_2&f=0&w=140&win=1.5%2C2%2C300%2C200&overlay=1&backdrop=plain&use=ab&at=3');
  assert.equal(M.sheetUrl('sht_1', 'lyr_2', 4, 20, { overlay: true }), '/api/shots/sht_1/sequence.png?layer=lyr_2&start=4&end=20&w=1280&overlay=1');
  assert.equal(M.reviewUrl('sht_1', undefined, 0, 7), '/api/shots/sht_1/sequence?start=0&end=7');
  // a drawing waiting for review stands in its frame: the same word on every address, so the pictures and the answer agree
  assert.equal(M.frameUrl('sht_1', 'lyr_2', 5, { candidates: 'job_7' }), '/api/shots/sht_1/sequence/frame.png?layer=lyr_2&f=5&w=560&candidates=job_7');
  assert.equal(M.sheetUrl('sht_1', 'lyr_2', 4, 20, { candidates: 'job_7' }), '/api/shots/sht_1/sequence.png?layer=lyr_2&start=4&end=20&w=1280&candidates=job_7');
  assert.equal(M.reviewUrl('sht_1', 'lyr_2', 0, 7, 'job_7'), '/api/shots/sht_1/sequence?layer=lyr_2&start=0&end=7&candidates=job_7');
}

// 5. Drawings and what they can be compared with (the studio's candidates), and the picture that shows one in place.
{
  const layer = result.layers[0], id = layer.id;
  const d = M.drawingAt(result, id, 3);
  assert.equal(d.d, 3); assert.equal(d.held, false); assert.equal(d.info.blob, layer.drawings[3].blob);
  assert.equal(M.drawingAt(result, id, 999), null); assert.equal(M.drawingAt(result, 'lyr_nope', 3), null);
  const list = M.candidatesOf(result, id, 3);
  assert.deepEqual(list.map((c) => c.kind), ['current', 'earlier', 'redraw']);
  assert.equal(list[0].blob, layer.drawings[3].blob);
  assert.equal(M.candidatesOf(result, id, 4).length, 1, 'a drawing with no history has only itself');
  assert.deepEqual(M.swapFor(result, id, 3, {}), {});
  assert.deepEqual(M.swapFor(result, id, 3, { 3: layer.drawings[3].blob }), {}, 'the drawing itself is not a swap');
  assert.deepEqual(M.swapFor(result, id, 3, { 3: list[1].blob }), { use: list[1].blob, at: 3 });
  assert.deepEqual(M.swapFor(result, id, 4, { 3: list[1].blob }), {}, 'a swap is for the frames that show that drawing');
}

// 5b. The same run with the redraw waiting for review in place of the drawing at frame 3: it is the drawing in use, the approved one
// it would replace is its first candidate, and the headline says so.
{
  const id = under.layers[0].id;
  assert.equal(under.candidates.length, 1);
  const d = M.drawingAt(under, id, 3);
  assert.equal(d.info.candidate, true);
  assert.equal(M.drawingAt(result, id, 3).info.candidate, false);
  assert.equal(under.layers[0].rows.filter((r) => r.candidate).map((r) => r.f).join(), '3');
  const list = M.candidatesOf(under, id, 3);
  assert.deepEqual(list.map((c) => c.kind), ['current', 'approved', 'earlier']);
  assert.equal(list[0].label, 'Waiting for review');
  assert.equal(list[1].blob, M.candidatesOf(result, id, 3)[0].blob, 'the approved drawing it would replace');
  assert.match(M.headline(under), /^1 drawing waiting for review shown in place, as if approved\. /);
  assert.doesNotMatch(M.headline(result), /waiting for review/);
  assert.ok(M.KIND_LABEL.pose && M.KIND_HINT.pose, 'a pose off the guide has its words');
}

// 6. What a flag turns into.
{
  const pal = result.flags.find((f) => f.kind === 'palette'), pop = result.flags.find((f) => f.kind === 'silhouette');
  assert.equal(M.redrawLabel(pal), `Redraw frame ${pal.action.frame} with this note`);
  assert.equal(M.redrawLabel({ action: { do: 'draw', frame: 4 } }), 'Draw a key at frame 4 with this note');
  // a drawing with a job is redrawn through it; one without (or a new one) asks for a key drawing with the note as its direction
  assert.deepEqual(M.redrawRequest('sht_1', { layer_id: 'lyr_2', action: { do: 'redraw', frame: 6, job_id: 'job_9', layer_id: 'lyr_2' } }, 'less pink'),
    { path: '/api/jobs/job_9/redraw', body: { note: 'less pink' } });
  assert.deepEqual(M.redrawRequest('sht_1', { layer_id: 'lyr_2', action: { do: 'redraw', frame: 6, job_id: null, layer_id: 'lyr_2' } }, 'x'),
    { path: '/api/shots/sht_1/layers/lyr_2/key-drawing', body: { f: 6, direction: 'x' } });
  assert.deepEqual(M.redrawRequest('sht_1', { layer_id: 'lyr_2', action: { do: 'draw', frame: 3, job_id: 'job_9', layer_id: 'lyr_2' } }, 'x').path, '/api/shots/sht_1/layers/lyr_2/key-drawing');
  // a drawing still in review is rejected (and asked for again) with the note, not redrawn through itself
  const waiting = { layer_id: 'lyr_2', action: { do: 'redraw', frame: 4, job_id: 'job_9', layer_id: 'lyr_2', under_review: true } };
  assert.equal(M.redrawLabel(waiting), 'Reject it, redraw frame 4 with this note');
  assert.deepEqual(M.redrawRequest('sht_1', waiting, 'arms down'), { path: '/api/jobs/job_9/reject', body: { note: 'arms down', regenerate: true } });
  // a drawing held while the pose moves on is answered with the in-betweens between it and the next drawing
  const hold = { layer_id: 'lyr_2', kind: 'hold', action: { do: 'inbetween', frame: 12, between: [0, 25], job_id: null, layer_id: 'lyr_2' } };
  assert.equal(M.redrawLabel(hold), 'Plan in-betweens between 0 and 25');
  assert.deepEqual(M.redrawRequest('sht_1', hold, 'draw the middle first'),
    { path: '/api/shots/sht_1/layers/lyr_2/inbetweens', body: { start: 0, end: 25, direction: 'draw the middle first' } });
  assert.equal(M.noteOf({ ...hold, frames: [1, 24], frame: 12 }, 40).intent, 'add');
  assert.ok(M.KIND_LABEL.hold && M.KIND_HINT.hold);
  const n = M.noteOf(pop, 12);
  assert.equal(n.text, pop.text); assert.equal(n.intent, 'conform'); assert.equal(n.range.layerId, pop.layer_id);
  assert.ok(n.range.start <= n.range.primary && n.range.primary <= n.range.end);
  assert.equal(M.noteOf(pal, 12).intent, 'replace');
  assert.equal(M.noteOf({ ...pal, action: { ...pal.action, do: 'draw' } }, 12).intent, 'add');
  assert.deepEqual(M.noteOf({ ...pop, frames: [-3, 99], frame: 50 }, 12).range, { start: 0, end: 11, primary: 11, layerId: pop.layer_id });
}
console.log('ok');
"""


def faulty_review():
    """The studio's review of 12 frames of Bob with a colour that changes for three drawings, a drawing that jumps, and for one
    drawing an earlier version and a redraw waiting for review."""
    with tempfile.TemporaryDirectory() as tmp:
        s = server.build(Path(tmp) / "data", start_engine=False)
        run = Run(s, duration=12)
        from animator.store import new_id
        for f in range(12):
            img, window = run.mannequin(f, recolor=swap_rb if f in (4, 5, 6) else None, shift=(60, -8) if f == 9 else (0, 0))
            doc = run.draw(f, img, window)
            if f == 3:
                doc["history"] = [{"blob": run.store.put_blob_image(run.mannequin(3, recolor=swap_rb)[0]), "job": None}]
                run.store.put("drawings", doc)
                run.store.put("jobs", {"id": new_id("job"), "type": "key", "status": "review", "shot_id": run.shot_id, "layer_id": run.layer_id,
                                       "drawing_id": doc["id"], "frame": 3, "title": "t", "request": {"note": "n"}, "frozen": None,
                                       "result": {"blob": run.store.put_blob_image(run.mannequin(3, recolor=lambda rgb: rgb[..., [1, 0, 2]])[0]),
                                                  "placement": window}})
        result = json.loads(json.dumps(sequence.review(run.store, run.shot, run.layer_id, 0, 11)))
        waiting = sequence.candidate_jobs(run.store, run.shot_id)
        under = json.loads(json.dumps(sequence.review(run.store, run.shot, run.layer_id, 0, 11, candidates=waiting)))
        s.engine.stop()
        for handle in (getattr(s.store, "_db", None), getattr(s.bus, "_log", None)):
            if handle:
                handle.close()
        return result, under


@unittest.skipUnless(NODE, "node is needed to run the browser modules")
class SequenceInterfaceTest(unittest.TestCase):
    def test_the_run_the_pace_the_flags_the_pictures_and_the_actions(self):
        result, under = faulty_review()
        env = dict(os.environ, JS=str(ROOT / "web" / "js"), RESULT=json.dumps(result), UNDER=json.dumps(under))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", SCRIPT], env=env, capture_output=True,
                             text=True, timeout=120)
        self.assertEqual(run.returncode, 0, (run.stderr or run.stdout)[-2500:])
        self.assertEqual(run.stdout.strip(), "ok")


if __name__ == "__main__":
    unittest.main()
