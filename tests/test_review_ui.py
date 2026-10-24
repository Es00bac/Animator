"""Reviewing in the shot, in the interface, offline under node (docs/design.md "Reviewing in the shot"): what needs no browser.
review-model.js (a drawing waiting for review is handed to the compositor as a drawing of its layer, so it is drawn where it will sit once
approved, held and carried like any; which candidate a frame shows; the previous and next one; where the pointer is on the drawing's own
pixels; moving and resizing its window) and live-model.js (the "What's happening" line, the running marker's time, the chip for the
director's edits). The browser itself is looked at by hand (headless Firefox)."""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")

REVIEW = r"""
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';
const dir = process.env.JS + '/';
const load = (n) => import(pathToFileURL(dir + n).href);
const RM = await load('review-model.js');
const C = await load('compositor.js');
const out = {};

const shot = { id: 's', duration: 60, layers: [{ id: 'bg', kind: 'background' }, { id: 'L1', kind: 'cel', cast_id: 'c1' }, { id: 'L2', kind: 'cel', cast_id: 'c2' }] };
const d = (id, layer, frame, extra = {}) => ({ id, layer_id: layer, frame, blob: `b${id}`, placement: [0, 0, 100, 200], status: 'approved', ...extra });
const drawings = [d('d0', 'L1', 0), d('d24', 'L1', 24), d('e0', 'L2', 0)];
const cand = (job, layer, frame, extra = {}) => ({ job_id: job, drawing_id: `dr_${job}`, layer_id: layer, frame, blob: `c${job}`, placement: [10, 20, 100, 200], base: null, who: 'Hana', type: 'inbetween', ...extra });
const cands = [cand('j12', 'L1', 12), cand('j36', 'L1', 36, { type: 'key', base: { blob: 'old36', placement: [0, 0, 90, 180] } })];

// ---- the compositor is handed the candidates as drawings of their layers --------------------------------------------------------------
assert.equal(RM.withCandidates(drawings, cands, { show: false }), drawings, 'off: the very same array, so the compositor keeps its index');
assert.equal(RM.withCandidates(drawings, [], {}), drawings);
const all = RM.withCandidates(drawings, cands);
assert.deepEqual(all.filter((x) => x.layer_id === 'L1').map((x) => [x.frame, x.blob, !!x.candidate]).sort((a, b) => a[0] - b[0]),
  [[0, 'bd0', false], [12, 'cj12', true], [24, 'bd24', false], [36, 'cj36', true]]);
assert.equal(all.find((x) => x.candidate === 'j12').placement.join(), '10,20,100,200', 'its own window, where it will sit once approved');
assert.equal(RM.withCandidates(drawings, cands), all, 'the same answer for the same inputs (it runs on every frame of playback)');
// the compositor's own index then exposes it like any approved drawing: held until the next drawing
const idx = C.drawingIndex(all).get('L1');
assert.deepEqual(idx.frames, [0, 12, 24, 36]);
assert.equal(idx.byFrame.get(12).candidate, 'j12');
// a candidate takes the place of the approved drawing it would replace
const redo = RM.withCandidates(drawings, [cand('r', 'L1', 24, { blob: 'cr' })]);
assert.deepEqual(redo.filter((x) => x.layer_id === 'L1' && x.frame === 24).map((x) => x.blob), ['cr']);
// a mouth or eyes drawing is glued to its head drawing by what it was made for and drawn on: the candidate carries both to the compositor
const onHead = { part: 'mouth', on: 0 };
const mouth = RM.withCandidates(drawings, [cand('m', 'L1', 12, { face: onHead, made_for: 12 }), cand('n', 'L1', 18)]);
assert.deepEqual([mouth.find((x) => x.candidate === 'm').face, mouth.find((x) => x.candidate === 'm').made_for], [onHead, 12]);
assert.equal(mouth.find((x) => x.candidate === 'n').face, undefined, 'a drawing that is not a face part says nothing of it');
assert.equal(RM.withCandidates(drawings, [cand('m', 'L1', 12, { face: onHead, made_for: 12 })], { before: 'm' }).some((x) => x.frame === 12), false);
// two for one frame: the newest (listed last) stands
assert.equal(RM.withCandidates(drawings, [cand('a', 'L1', 12), cand('b', 'L1', 12, { blob: 'cb' })]).find((x) => x.frame === 12).blob, 'cb');
// A/B: "before" is what the candidate would replace, or nothing there
const before = RM.withCandidates(drawings, cands, { before: 'j36' });
assert.equal(before.find((x) => x.layer_id === 'L1' && x.frame === 36).blob, 'old36');
assert.equal(before.find((x) => x.layer_id === 'L1' && x.frame === 36).candidate, null);
assert.equal(before.find((x) => x.frame === 12).candidate, 'j12', 'the others stay');
assert.ok(!RM.withCandidates(drawings, cands, { before: 'j12' }).some((x) => x.frame === 12), 'no drawing before: nothing of it is shown');
// a window being dragged is previewed at once, a candidate's or an approved drawing's
assert.equal(RM.withCandidates(drawings, cands, { moved: { job_id: 'j12', placement: [50, 60, 100, 200] } }).find((x) => x.candidate === 'j12').placement.join(), '50,60,100,200');
assert.equal(RM.withCandidates(drawings, cands, { moved: { drawing_id: 'd24', placement: [5, 5, 50, 100] } }).find((x) => x.id === 'd24').placement.join(), '5,5,50,100');
assert.equal(RM.withCandidates(drawings, [], { moved: { drawing_id: 'd24', placement: [5, 5, 50, 100] } }).find((x) => x.id === 'd24').placement.join(), '5,5,50,100');
assert.equal(drawings.find((x) => x.id === 'd24').placement.join(), '0,0,100,200', 'what the studio sent is never changed');

// ---- which candidate a frame shows ---------------------------------------------------------------------------------------------------------
const at = (f, show = true) => RM.shownAt(shot, drawings, cands, f, show).map((s) => [s.cand.job_id, s.held]);
assert.deepEqual(at(12), [['j12', false]]);
assert.deepEqual(at(13), [['j12', true]], 'held from its frame until the next drawing');
assert.deepEqual(at(23), [['j12', true]]);
assert.deepEqual(at(24), [], 'an approved drawing at 24 ends the hold');
assert.deepEqual(at(40), [['j36', true]]);
assert.deepEqual(at(5), []);
assert.deepEqual(at(12, false), [], 'switched off: nothing is a candidate');
assert.deepEqual(RM.shownAt(shot, drawings, [], 12), []);

// ---- the previous and next drawing waiting ---------------------------------------------------------------------------------------------------
assert.equal(RM.around(cands, 1, 5, null).job_id, 'j12');
assert.equal(RM.around(cands, 1, 12, 'j12').job_id, 'j36');
assert.equal(RM.around(cands, -1, 12, 'j12'), null);
assert.equal(RM.around(cands, -1, 50, null).job_id, 'j36');
assert.equal(RM.around(cands, 1, 50, 'j36'), null);
assert.equal(RM.around([], 1, 0, null), null);
// an edit made from a candidate waits beside it for the same frame: only the newest is the picture's, and stepping never loops on a frame
const two = [cand('a', 'L1', 12), cand('b', 'L1', 12, { type: 'edit' }), cand('c', 'L1', 36)];
assert.deepEqual(RM.latest(two).map((c) => c.job_id), ['b', 'c']);
assert.deepEqual(RM.latest(cands).map((c) => c.job_id), ['j12', 'j36']);
assert.equal(RM.around(RM.latest(two), -1, 12, 'b'), null, 'the older one of the same frame is not a step back');
assert.equal(RM.around(RM.latest(two), 1, 12, 'b').job_id, 'c');
assert.deepEqual(RM.latest([cand('x', 'L1', 5), cand('y', 'L2', 5)]).map((c) => c.job_id), ['x', 'y'], 'another layer at the same frame is its own drawing');

// ---- a background plate waiting for review stands on its layer (withPlates), as approving it would put it ----------------------------------------
const plate = { job_id: 'p1', type: 'background', drawing_id: null, layer_id: 'bg', frame: 0, blob: 'cp1', placement: [-10, -5, 120, 70], projection: null, base: null, who: 'Background' };
const withP = [...cands, plate];
assert.deepEqual(RM.withCandidates(drawings, withP).filter((x) => x.layer_id === 'bg'), [], 'a plate is not a drawing');
const ps = RM.withPlates(shot, withP);
assert.deepEqual([ps.layers[0].blob, ps.layers[0].placement.join(), ps.layers[0].projection, ps.layers[0].candidate], ['cp1', '-10,-5,120,70', null, 'p1']);
assert.equal(ps.layers[1], shot.layers[1], 'the other layers are the very same');
assert.equal(RM.withPlates(shot, withP), ps, 'the same answer for the same inputs (it runs on every frame of playback)');
assert.equal(RM.withPlates(shot, withP, { show: false }), shot);
assert.equal(RM.withPlates(shot, withP, { before: 'p1' }), shot, 'before: the layer as it is now');
assert.equal(RM.withPlates(shot, cands), shot, 'no plate: the shot itself');
const mapped = RM.withPlates(shot, [{ ...plate, projection: { camera: { pos: [0, 1, 5], target: [0, 1, 0], fov: 40 } } }]);
assert.equal(mapped.layers[0].projection.camera.fov, 40, 'a camera-mapped plate brings its projection');
assert.deepEqual(RM.shownAt(shot, drawings, withP, 12).map((s) => [s.cand.job_id, s.held]), [['j12', false], ['p1', false]], 'drawings first, then the plate');
assert.deepEqual(RM.shownAt(shot, drawings, [plate], 40).map((s) => s.cand.job_id), ['p1'], 'on every frame');
assert.deepEqual(RM.latest([plate, { ...plate, job_id: 'p2', frame: 30 }]).map((c) => c.job_id), ['p2'], 'a layer shows one plate');
assert.equal(RM.headline(plate), 'Background · Background plate · frame 0');

// ---- words ---------------------------------------------------------------------------------------------------------------------------------------
assert.equal(RM.headline(cands[0]), 'Hana · In-between · frame 12');
assert.equal(RM.headline(cands[1]), 'Hana · Key drawing · frame 36');
assert.equal(RM.kindWord({ type: 'edit', mode: 'colors' }), 'Colours matched to the sheet');
assert.equal(RM.kindWord({ type: 'edit', mode: 'take', from_frame: 30 }), 'Part taken from frame 30');
assert.equal(RM.kindWord({ type: 'edit', mode: 'model' }), 'Edit of a part');
assert.deepEqual(RM.NEEDS.map((n) => n[0]), ['edit', 'redraw', 'place', 'director']);
assert.ok(RM.NEEDS.every((n) => /^[A-Z].{20,}\.$/.test(n[2])), 'every choice says what it does');

// ---- where the pointer is on the drawing's own pixels --------------------------------------------------------------------------------------
// a window [100, 50, 200, 300] of the frame, 1000 x 1500 pixels, drawn with a layer scale of 0.5 about the frame's middle and a carry
const M = C.mul(C.T(960, 540), C.mul(C.S(0.5, 0.5), C.mul(C.R(10), C.T(-960, -540))));
const box = [100, 50, 200, 300], nat = [1000, 1500];
for (const ip of [[0, 0], [1000, 1500], [250, 700], [999, 1]]) {
  const p = RM.toComposition(M, box, nat, ip), back = RM.toImage(M, box, nat, p);
  assert.ok(Math.hypot(back[0] - ip[0], back[1] - ip[1]) < 1e-6, `${ip} -> ${p} -> ${back}`);
}
assert.ok(Math.abs(RM.imageScale(M, box, nat) - 0.5 * 0.2) < 1e-9, 'image pixels to composition pixels: the window is 0.2 of them, the layer half of that');
assert.equal(RM.toImage([0, 0, 0, 0, 0, 0], box, nat, [1, 1]), null, 'a collapsed layer has no pixels to point at');

// ---- moving and resizing the window ---------------------------------------------------------------------------------------------------------
const win = [100, 100, 200, 300], cf = [0.25, 0.1, 0.75, 0.9];   // it draws in the middle half of its width
assert.deepEqual(RM.movedRect(win, 10, -5), [110, 95, 200, 300]);
assert.deepEqual(RM.contentCorner(win, cf, 'nw'), [150, 130]);
assert.deepEqual(RM.contentCorner(win, cf, 'se'), [250, 370]);
// dragging the south-east corner of what it draws keeps the north-west one where it is, and the shape
const big = RM.scaledRect(win, cf, 'se', [350, 610]);   // from (250, 370): 2x on x, 2x on y
assert.deepEqual(RM.contentCorner(big, cf, 'nw').map(Math.round), [150, 130]);
assert.deepEqual(RM.contentCorner(big, cf, 'se').map(Math.round), [350, 610]);
assert.ok(Math.abs(big[2] / big[3] - win[2] / win[3]) < 1e-9);
const wide = RM.scaledRect(win, cf, 'se', [350, 370], { uniform: false });   // x only
assert.deepEqual(wide.map((v) => Math.round(v * 100) / 100), [50, 100, 400, 300]);
const kept = RM.scaledRect(win, cf, 'se', [350, 400]);   // uniform: the larger stretch (2x on x) wins
assert.ok(Math.abs(kept[2] / win[2] - 2) < 1e-9 && Math.abs(kept[3] / win[3] - 2) < 1e-9);
assert.ok(RM.scaledRect(win, cf, 'se', [100, 100])[2] >= win[2] * 0.05 - 1e-9, 'never smaller than a twentieth of itself, never turned inside out');
const mid = RM.scaledRect(win, cf, 'se', [300, 420], { center: true });   // about the middle of what it draws, (200, 250): 2x on x wins over 1.4x on y
assert.deepEqual([RM.contentCorner(mid, cf, 'nw'), RM.contentCorner(mid, cf, 'se')].map((p) => p.map(Math.round)), [[100, 10], [300, 490]]);
assert.deepEqual(RM.rounded([1.005, 2.0004, 3, 4.5]), [1, 2, 3, 4.5]);

// the compositor's report says which drawing was a candidate (compositor.js drawingSource)
out.ok = true;
console.log(JSON.stringify(out));
"""

LIVE = r"""
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';
const dir = process.env.JS + '/';
const LM = await import(pathToFileURL(dir + 'live-model.js').href);
const out = {};

const shot = { id: 's1', cast: [{ id: 'c1', name: 'Hana', layer_id: 'L1' }, { id: 'c2', name: 'Bob', layer_id: 'L2' }], layers: [{ id: 'L1' }, { id: 'L2' }] };
const NOW = 10000;
const job = (id, type, status, frame, layer = 'L1', extra = {}) => ({ id, type, status, frame, layer_id: layer, shot_id: 's1', events: [], updated: NOW - 5, ...extra });
const settings = { image_workers: 3, remote_workers: [{ host: 'qinda', count: 2 }], review_policy: { key: 'human', inbetween: 'agent' } };
const overview = { settings, previs: { required: true, held: 0, shots: {} }, agents: [] };
const text = (state) => LM.happening({ shot, overview, now: NOW, ...state }).text;

// the line the person reads
assert.equal(text({ jobs: [] }), 'Nothing is happening in this shot right now.');
const running = [job('a', 'key', 'running', 34), job('b', 'inbetween', 'running', 36), job('o', 'key', 'running', 9, 'L2', { shot_id: 'other' })];
assert.equal(text({ jobs: running }), 'Drawing Hana f34 and f36 (3 of 5 painters busy)');   // (the other shot's painter is busy too: the studio has five)
const more = [...running, job('c', 'inbetween', 'queued', 40), job('d', 'inbetween', 'queued', 42), job('e', 'inbetween', 'waiting', 44)];
assert.equal(text({ jobs: more }), 'Drawing Hana f34 and f36 (3 of 5 painters busy) · 2 more in line · 1 drawing waits for earlier ones');
assert.equal(text({ jobs: [job('c', 'inbetween', 'queued', 40)] }), '1 drawing in line');
const cands = [{ frame: 30, review_class: 'key' }, { frame: 31, review_class: 'key' }];
assert.equal(text({ jobs: [], cands }), '2 drawings wait for you at f30 and f31');
assert.equal(text({ jobs: [], cands: [{ frame: 30, review_class: 'inbetween' }] }), '1 drawing waits for approval at f30', 'a class the person left to the director is not "for you"');
const plateWaits = { frame: 0, review_class: 'background', type: 'background' };
assert.equal(text({ jobs: [], cands: [plateWaits] }), '1 background plate waits for you at f0');
assert.equal(text({ jobs: [], cands: [cands[0], plateWaits] }), '2 pictures wait for you at f0 and f30');
const said = { text: "Posing Bob's reach at frame 12.", agent: 'claude', ts: NOW - 20, shot_id: 's1' };
assert.equal(text({ jobs: running.slice(0, 1), cands: [cands[0]], said }),
  'Drawing Hana f34 (1 of 5 painters busy) · 1 drawing waits for you at f30 · claude: posing Bob\'s reach at frame 12');
assert.equal(text({ jobs: [], said: { ...said, ts: NOW - 500 } }), 'Nothing is happening in this shot right now.', 'old narration is not news');
assert.equal(text({ jobs: [], said: { ...said, shot_id: 'other' } }), 'Nothing is happening in this shot right now.');
const working = { ...overview, agents: [{ id: 'claude-ab12', kind: 'claude', state: 'working' }, { id: 'codex-1', kind: 'codex', state: 'working' }] };
assert.equal(LM.happening({ shot, overview: working, jobs: [], now: NOW }).text, 'The director is working', 'an image worker (codex-1) is not the director');
assert.ok(LM.isDirector({ id: 'claude-ab12', kind: 'claude' }) && LM.isDirector({ id: 'codex-1f3a', kind: 'codex' }) && LM.isDirector({ id: 'claude', kind: 'claude' }));
assert.ok(!LM.isDirector({ id: 'codex-2', kind: 'codex' }) && !LM.isDirector({ id: 'qinda-1', kind: 'codex' }) && !LM.isDirector({ id: 'audio-1', kind: 'audio' }));
const paused = { ...overview, settings: { ...settings, queue_paused: true } };
assert.equal(LM.happening({ shot, overview: paused, jobs: [job('c', 'inbetween', 'queued', 40), job('d', 'inbetween', 'waiting', 44)], now: NOW }).text, 'The queue is paused (2 drawings wait)');
const held = { ...overview, previs: { required: true, held: 2, shots: { s1: 2 } } };
assert.equal(LM.happening({ shot, overview: held, jobs: [job('c', 'key', 'waiting', 1), job('d', 'key', 'waiting', 5)], now: NOW }).text, '2 drawings wait for you to approve the animatic');
assert.equal(text({ jobs: [job('f', 'key', 'failed', 12), job('g', 'key', 'failed', 20, 'L1', { updated: NOW - 5000 })] }), '1 drawing failed at f12', 'only recent failures are news');
assert.equal(LM.happening({ shot: null, jobs: [] }).text, '');
// every part says where clicking goes
const parts = LM.happening({ shot, overview, jobs: more, cands, now: NOW }).parts;
assert.deepEqual(parts.map((p) => p.id), ['running', 'queued', 'waiting', 'review']);
assert.deepEqual(parts.map((p) => p.go), [{ frame: 34 }, { frame: 40 }, { frame: 44 }, { frame: 30 }]);
assert.deepEqual(LM.happening({ shot, overview: working, jobs: [], now: NOW }).parts[0].go, { tab: ['right', 'activity'] });
assert.deepEqual(LM.framesText([36, 34]), 'f34 and f36');
assert.deepEqual(LM.framesText([30, 31, 33]), 'f30, f31 and f33');
assert.deepEqual(LM.framesText([30, 31, 32, 33, 34]), 'f30 … f34 (5 frames)');
assert.deepEqual(LM.painters(overview, running), { cap: 5, busy: 3 });
// an edit is "redrawing part of"
assert.equal(text({ jobs: [job('x', 'edit', 'running', 12)] }), 'Redrawing part of Hana f12 (1 of 5 painters busy)');

// the marker on the picture where a frame is being drawn: how long, and how long it usually takes
const finished = (id, secs) => job(id, 'key', 'approved', 1, 'L1', { events: [{ status: 'running', ts: 100 }, { status: 'review', ts: 100 + secs }, { status: 'approved', ts: 100 + secs + 5 }] });
assert.equal(LM.typicalSeconds([finished('p', 100)]), null, 'one drawing is not a habit');
assert.equal(LM.typicalSeconds([finished('p', 100), finished('q', 300), finished('r', 200)]), 200);
assert.equal(LM.typicalSeconds([finished('p', 100), finished('q', 300)], 'inbetween'), null, 'by the kind of drawing');
const me = job('m', 'key', 'running', 12, 'L1', { events: [{ status: 'queued', ts: NOW - 300 }, { status: 'running', ts: NOW - 72 }] });
let marks = LM.runningMarks({ shot, jobs: [me], now: NOW });
assert.deepEqual(marks.map((m) => [m.name, m.frame, m.seconds, m.text]), [['Hana', 12, 72, 'Drawing… 1:12']]);
marks = LM.runningMarks({ shot, jobs: [me, finished('p', 100), finished('q', 160), finished('r', 150)], now: NOW });
assert.equal(marks[0].text, 'Drawing… 1:12 · usually about 2:30');
assert.equal(LM.clock(5), '0:05'); assert.equal(LM.clock(3599), '59:59'); assert.equal(LM.clock(-4), '0:00');
assert.equal(LM.runningMarks({ shot, jobs: [{ ...me, shot_id: 'other' }], now: NOW }).length, 0);
// frames in line or waiting get a calmer marker of their own, so they are told from the one being drawn
const q1 = job('q1', 'inbetween', 'queued', 40, 'L1', { created: 1 }), q2 = job('q2', 'inbetween', 'queued', 42, 'L1', { created: 2 }), w1 = job('w1', 'inbetween', 'waiting', 44);
assert.deepEqual(LM.pendingMarks({ shot, jobs: [q1, q2, w1, me], overview, now: NOW }).map((m) => [m.kind, m.frame, m.text]),
  [['queued', 40, 'Next in line'], ['queued', 42, 'In line · 1 drawing ahead'], ['waiting', 44, 'Waiting for earlier drawings'], ['running', 12, 'Drawing… 1:12']]);
assert.equal(LM.pendingMarks({ shot, jobs: [w1], overview: held, now: NOW })[0].text, 'Waiting for you to approve the animatic');
assert.equal(LM.pendingMarks({ shot, jobs: [job('d', 'inbetween', 'review', 30), job('a', 'key', 'approved', 31)], overview, now: NOW }).length, 0, 'only drawings in the making');

// what a director's change says
const ev = (over = {}) => ({ type: 'shot.updated', agent: 'claude', message: 'Moved the camera key at frame 40', ts: NOW, data: { shot_id: 's1', f: 40 }, ...over });
assert.deepEqual(LM.directorChip(ev(), shot), { agent: 'claude', text: 'Moved the camera key at frame 40', frame: 40, ts: NOW });
assert.equal(LM.directorChip(ev({ agent: 'user' }), shot), null, 'your own changes are not announced to you');
assert.equal(LM.directorChip(ev({ data: { shot_id: 'other' } }), shot), null);
assert.equal(LM.directorChip(ev({ data: { shot_id: 's1', plan: true } }), shot), null);
assert.equal(LM.directorChip(ev({ data: { shot_id: 's1', cue_id: 'c' } }), shot), null);
assert.equal(LM.directorChip(ev({ data: { shot_id: 's1' } }), shot).frame, null);
assert.ok(LM.directorChip(ev({ message: 'x'.repeat(200) }), shot).text.length <= 90);

out.ok = true;
console.log(JSON.stringify(out));
"""


def run_node(script):
    import os
    env = dict(os.environ, JS=str(ROOT / "web" / "js"))
    run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", script], env=env, capture_output=True, text=True, timeout=120)
    if run.returncode:
        raise AssertionError(f"node stopped: {run.stderr.strip()[:3500]}")
    return json.loads(run.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class ReviewModelTest(unittest.TestCase):
    def test_candidates_are_drawings_of_their_layers_and_the_pointer_finds_the_pixels(self):
        self.assertTrue(run_node(REVIEW)["ok"])

    def test_what_is_happening_in_the_shot_in_plain_words(self):
        self.assertTrue(run_node(LIVE)["ok"])


if __name__ == "__main__":
    unittest.main()
