"""The shot plan in the interface, offline under node (docs/design.md "Shot plans"): the words (plan-model.js: every field's hint, the
words of a check and of its result, the request that asks the director to draft a plan, what the form for a new criterion sends, kept
in step with the studio's own validation), the beats on the timeline's ruler (timeline-beats.js: where they are drawn, what hovering
says) and the Plan section of the Shot tab (shotpanel-plan.js) on a small stand-in for the DOM: what it shows, what each control sends,
that the person can tick a judged point and the live results appear. Nothing is sent to the director here: the panel's "Draft the plan"
goes through a stand-in. The browser itself is looked at by hand (headless Firefox)."""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

from animator import shotplan

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")

MODEL = r"""
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';
const dir = process.env.JS + '/';
const load = (n) => import(pathToFileURL(dir + n).href);
const spec = JSON.parse(process.env.SPEC);
const PM = await load('plan-model.js');
const TB = await load('timeline-beats.js');
const TM = await load('timeline-model.js');
const out = {};

// every field of the plan has a one-line hint, and the lists are the studio's own
assert.deepEqual(Object.keys(PM.HINTS).sort(), [...spec.fields].sort());
for (const [k, [label, hint]] of Object.entries(PM.HINTS)) {
  assert.ok(label.length > 2 && /^[A-Z].{30,170}\.$/.test(hint), `${k}: ${hint}`);
}
assert.ok(PM.CHECK_KINDS.every((k) => spec.check_types.includes(k.type) && /^[A-Z].{20,200}\.$/.test(k.hint) && k.label), 'every check the form offers is one the studio measures, and says what it is');
assert.deepEqual(PM.PARTS.map((p) => p[0]), spec.parts);
assert.deepEqual(PM.AREAS.map((p) => p[0]).sort(), spec.areas.sort());
assert.deepEqual(PM.DIRS.map((p) => p[0]).sort(), spec.dirs.sort());

// the words of a check, and of a criterion with its result
assert.equal(PM.checkWords({ type: 'coverage' }), 'Every frame is drawn');
assert.equal(PM.checkWords({ type: 'coverage', who: 'Hana' }), 'Every frame of Hana is drawn');
assert.equal(PM.checkWords({ type: 'direction', who: 'Hana', dir: 'right' }), 'Hana travels left to right');
assert.equal(PM.checkWords({ type: 'direction', dir: 'toward' }), 'The character travels toward the camera');
assert.equal(PM.checkWords({ type: 'contacts' }), 'Planted feet and hands hold');
assert.equal(PM.checkWords({ type: 'framing', who: 'Hana', area: 'title_safe' }), 'Hana stays inside the title-safe area');
assert.equal(PM.checkWords({ type: 'framing' }), 'Everyone stays inside the picture');
assert.equal(PM.checkWords({ type: 'duration', min: 2, max: 4 }), 'The shot runs 2 to 4 seconds');
assert.equal(PM.checkWords({ type: 'duration', max: 4 }), 'The shot runs at most 4 seconds');
assert.equal(PM.checkWords({ type: 'sequence' }), 'The drawn frames read well in a row');
const measured = { id: 'a', kind: 'measured', text: 'x', check: { type: 'coverage' } }, judged = { id: 'b', kind: 'judged', text: 'y', status: 'open' };
assert.deepEqual([PM.view(measured, null).status, PM.view(measured, null).word], ['unknown', 'Measuring…']);
let v = PM.view(measured, { status: 'fail', why: 'Hana: 3 frames with no drawing', at: 4 });
assert.deepEqual([v.status, v.word, v.how, v.why, v.at], ['fail', 'Fails', 'Measured: Every frame is drawn', 'Hana: 3 frames with no drawing', 4]);
assert.equal(PM.view(measured, { status: 'pass', why: 'ok' }).word, 'Passes');
assert.equal(PM.view(measured, { status: 'unknown', why: 'later' }).word, 'Cannot tell yet');
assert.deepEqual([PM.view(judged, null).status, PM.view(judged, null).word, PM.view(judged, null).how, PM.view(judged, null).why], ['open', 'Yours to judge', 'Judged by you', '']);
assert.equal(PM.view({ ...judged, status: 'pass' }, { status: 'pass' }).word, 'You ticked it');
assert.equal(PM.view({ ...judged, status: 'fail' }, null).word, 'You said not yet');
assert.equal(PM.countsWords({ pass: 3, fail: 1, unknown: 0, open: 1 }), '3 of 5 pass · 1 fails · 1 is yours to judge');
assert.equal(PM.countsWords({ pass: 1, fail: 2, unknown: 1, open: 2 }), '1 of 6 pass · 2 fail · 1 cannot be measured yet · 2 are yours to judge');
assert.equal(PM.countsWords({}), '');
assert.equal(PM.rangeText(3, 3), 'frame 3'); assert.equal(PM.rangeText(3, 9), 'frames 3–9'); assert.equal(PM.chipText(3, 9), 'f3–9'); assert.equal(PM.chipText(3, 3), 'f3');

// the beat a frame belongs to: the same as the one the drawing is told (studio: shotplan.moment_at)
for (const [f, want] of spec.moments) assert.equal(PM.beatAt(spec.shot, f)?.text || '', want, `frame ${f}`);
assert.equal(PM.beatAt({}, 3), null);
assert.equal(PM.hasPlan({}), false); assert.equal(PM.hasPlan({ plan: {} }), false); assert.equal(PM.hasPlan({ plan: { timing: 'slow' } }), true);

// list edits send the whole list, in order
assert.deepEqual(PM.addBeat([{ start: 10, end: 20, text: 'b' }], { start: 0, end: 5, text: 'a' }).map((b) => b.text), ['a', 'b']);
assert.deepEqual(PM.setItem([{ a: 1 }, { a: 2 }], 1, { a: 9, b: 1 }), [{ a: 1 }, { a: 9, b: 1 }]);
assert.deepEqual(PM.dropItem([1, 2, 3], 1), [1, 3]);
assert.deepEqual(PM.retimed({ start: 10, end: 20 }, { start: 50, end: 60 }, 5), { start: 50, end: 60 });
assert.deepEqual(PM.retimed({ start: 10, end: 20 }, null, 40), { start: 40, end: 50 }, 'no selection: the playhead, with the length it had');
assert.deepEqual(PM.retimed({ start: 10 }, null, 40), { start: 40, end: 40 });
assert.equal(PM.asFrame('12.4', 100), 12); assert.equal(PM.asFrame('500', 100), 100); assert.equal(PM.asFrame('-4', 100), 0); assert.equal(PM.asFrame('x', 100), null);

// the script lines a shot was made from, wherever they are kept
const src = (id, text) => ({ project_id: 'p', element_id: id, text });
const shot = { id: 's', name: 'Hana finds the letter', fps: 24, duration: 96, action: 'Hana walks in and freezes.', source: src('s1.a.1', 'Hana walks in, humming, and finds a letter.'),
  cast: [{ source: src('s1.a.1', 'again'), motions: [{ source: src('s1.a.2', 'She freezes.') }, { what: 'no source' }] }, { }], audio: [{ source: src('s1.d.3', 'Who left this here?') }] };
const found = PM.planSources(shot, { source: src('s1.h.0', 'INT. KITCHEN - MORNING') });
assert.deepEqual(found.map((s) => s.id), ['s1.a.1', 's1.h.0', 's1.a.2', 's1.d.3']);
assert.deepEqual(PM.planSources({ id: 'x', cast: [] }, null), []);
const ask = PM.askText(shot, found);
assert.match(ask, /^Draft the plan for the shot “Hana finds the letter” \(96 frames, 4 s\)\. It was made from these script lines \(script_get shows them in their scene\): s1\.a\.1 “Hana walks in, humming, and finds a letter\.”; s1\.h\.0 “INT\. KITCHEN - MORNING”;/);
assert.match(ask, /Write it with shot_update \(plan\): the purpose in a sentence or two, the beats .* acceptance criteria .*Do not stage or draw anything yet\. Tell me what you wrote\.$/);
assert.match(PM.askText(shot, []), /What happens in it: Hana walks in and freezes\./);
assert.ok(PM.askText({ ...shot, action: 'x'.repeat(900) }, []).length < 900);

// what the form for a new point of the checklist sends (these are checked against the studio's validation by the test itself)
const forms = [
  { kind: 'judged', text: ' Hana reads as surprised ' },
  { kind: 'measured', type: 'coverage', who: '', text: '' },
  { kind: 'measured', type: 'coverage', who: 'Hana', text: 'Hana is all drawn' },
  { kind: 'measured', type: 'direction', who: 'Hana', dir: 'left', text: '' },
  { kind: 'measured', type: 'contacts', text: '' },
  { kind: 'measured', type: 'framing', who: '', area: 'action_safe', text: '' },
  { kind: 'measured', type: 'duration', min: '2', max: '3.5', text: '' },
  { kind: 'measured', type: 'duration', min: '', max: '4', text: '' },
];
out.items = forms.map((f) => PM.newCriterion(f).item);
assert.deepEqual(out.items[0], { text: 'Hana reads as surprised', kind: 'judged' });
assert.deepEqual(out.items[1], { text: 'Every frame is drawn', kind: 'measured', check: { type: 'coverage' } });
assert.deepEqual(out.items[3], { text: 'Hana travels right to left', kind: 'measured', check: { type: 'direction', who: 'Hana', dir: 'left' } });
assert.deepEqual(out.items[6].check, { type: 'duration', min: 2, max: 3.5 });
assert.deepEqual(out.items[7].check, { type: 'duration', max: 4 });
assert.match(PM.newCriterion({ kind: 'judged', text: '  ' }).error, /Write what you will judge/);
assert.match(PM.newCriterion({ kind: 'measured', type: 'duration', min: '', max: '' }).error, /at least a shortest or a longest length/);
assert.match(PM.newCriterion({ kind: 'measured', type: 'duration', min: '5', max: '2' }).error, /shorter than the shortest/);
assert.match(PM.newCriterion({ kind: 'measured', type: 'vibes' }).error, /Choose what to measure/);

// ---- the beats on the ruler ------------------------------------------------------------------------------------------------------------
const beats = [{ start: 0, end: 39, text: 'She walks in' }, { start: 40, end: 59, text: 'She sees the letter' }, { start: 50, end: 54, text: 'Her eyes widen' }];
const geo = new TM.Geo(); Object.assign(geo, { ppf: 10, duration: 96, viewW: 1200, viewH: 300 });
const xOf = (f) => geo.x(f) + 2;   // inside frame f
assert.equal(TB.beatHit(beats, geo, xOf(5), 25), 0);
assert.equal(TB.beatHit(beats, geo, xOf(45), 25), 1);
assert.equal(TB.beatHit(beats, geo, xOf(52), 25), 2, 'the narrowest beat that holds the frame');
assert.equal(TB.beatHit(beats, geo, xOf(70), 25), null);
assert.equal(TB.beatHit(beats, geo, xOf(5), 10), null, 'only the stretch of the ruler they are drawn in');
assert.equal(TB.beatHit([], geo, xOf(5), 25), null);
const tip = TB.beatTip(beats, 1, 24);
assert.equal(tip.title, 'Beat 2 of 3 · frames 40–59 · 1.67 s to 2.5 s');
assert.equal(tip.lines[0], 'She sees the letter');
assert.match(tip.lines.join(' '), /The drawings of these frames are told this story moment/);
const calls = [], sets = [];
const g = new Proxy({}, { get: (t, k) => (k in t ? t[k] : (...a) => { calls.push([k, ...a]); }), set: (t, k, v) => { t[k] = v; sets.push([k, v]); return true; } });
TB.drawBeats(g, { geo, M: { beats }, frame: 45 }, { beats: ['#4f7fe0', '#2f9f8a'], font: 'sans' });
const fills = calls.filter(([k]) => k === 'fillRect');
assert.ok(fills.length >= 9, 'a band, its bar and its left edge for each beat');
const band1 = fills.find(([, x, y, w]) => x === geo.x(40) && y === TB.BEAT_TOP && w > 150);
assert.ok(band1, 'the second beat is drawn from its first frame to its last');
assert.deepEqual(calls.filter(([k]) => k === 'fillText').map((c) => c[1]), ['1', '2', '3']);
assert.ok(sets.some(([k, v]) => k === 'fillStyle' && v === '#2f9f8a'), 'the colours alternate');
assert.ok(sets.some(([k, v]) => k === 'globalAlpha' && v === 0.5), 'the beat the playhead is in is stronger');
calls.length = 0;
TB.drawBeats(g, { geo, M: { beats: [] }, frame: 0 }, { beats: ['#000'], font: 'sans' });
assert.equal(calls.length, 0, 'no plan, nothing drawn');

// the timeline's model carries them, answers a hover with their words, and the legend explains them
const state = { shot: { id: 's', duration: 96, fps: 24, layers: [], cast: [], objects: [], camera: { keys: [] }, camera3d: { keys: [] }, plan: { beats } }, jobs: [], drawings: [], frames: {}, notes: [], audio: null, selection: {}, scene: null };
const M = TM.buildModel(state);
assert.deepEqual(M.beats, beats);
assert.deepEqual(TM.buildModel({ ...state, shot: { ...state.shot, plan: undefined } }).beats, []);
assert.deepEqual(TM.buildModel({ shot: null }).beats, []);
geo.duration = 96;
const hit = TM.hitTest(M, geo, xOf(45), 25, []);
assert.equal(hit.area, 'ruler'); assert.equal(hit.beat, 1);
assert.equal(TM.describe(hit, M, state).title, 'Beat 2 of 3 · frames 40–59 · 1.67 s to 2.5 s');
assert.equal(TM.hitTest(M, geo, xOf(45), 8, []).beat, null);
assert.equal(TM.describe(TM.hitTest(M, geo, xOf(70), 25, []), M, state).title, 'frame 70 · 2.92 s');
process.stdout.write(JSON.stringify(out));
"""


def spec_for_model():
    shot = {"plan": {"beats": [{"start": 0, "end": 71, "text": "Hana crosses the room"}, {"start": 20, "end": 40, "text": "Hana freezes"},
                               {"start": 20, "end": 40, "text": "(the same frames, listed second)"}, {"start": 30, "end": 30, "text": "One frame"},
                               {"start": 50, "end": 59, "text": "Ten frames from 50"}, {"start": 55, "end": 64, "text": "Ten frames from 55"}]}}
    moments = [[f, shotplan.moment_at(shot, f)] for f in (0, 19, 20, 30, 31, 40, 41, 52, 57, 60, 71, 72, 200)]
    return {"fields": list(shotplan.FIELDS), "check_types": shotplan.check_types(), "parts": list(shotplan.PARTS), "areas": list(shotplan.AREAS),
            "dirs": list(shotplan.DIRECTIONS), "moments": moments, "shot": shot}


def run_node(script, spec):
    import os
    env = dict(os.environ, JS=str(ROOT / "web" / "js"), SPEC=json.dumps(spec))
    run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", script], env=env, capture_output=True, text=True, timeout=120)
    if run.returncode:
        raise AssertionError(f"node stopped: {run.stderr.strip()[:3500]}")
    return json.loads(run.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class PlanModelAndRulerTest(unittest.TestCase):
    def test_the_words_the_hints_and_the_beats_on_the_ruler(self):
        spec = spec_for_model()
        # the beat of a frame is the studio's own (shotplan.moment_at): the narrowest, then the one that starts later, then the first listed
        got = dict(spec["moments"])
        self.assertEqual([got[f] for f in (0, 20, 30, 31, 52, 57, 60, 72)], ["Hana crosses the room", "Hana freezes", "One frame", "Hana freezes",
                                                                         "Ten frames from 50", "Ten frames from 55", "Ten frames from 55", ""])
        self.__class__.out = run_node(MODEL, spec)

    def test_what_the_form_sends_is_accepted_by_the_studio(self):
        out = getattr(self.__class__, "out", None) or run_node(MODEL, spec_for_model())
        plan = None
        for item in out["items"]:
            plan, _changes = shotplan.merge(plan, {"acceptance": [item]}, "user")
        self.assertEqual(len(plan["acceptance"]), len(out["items"]))
        kinds = [c["kind"] for c in plan["acceptance"]]
        self.assertEqual(kinds, ["judged"] + ["measured"] * 7)
        self.assertEqual(plan["acceptance"][3]["check"], {"type": "direction", "who": "Hana", "dir": "left"})
        self.assertEqual(plan["acceptance"][6]["check"], {"type": "duration", "min": 2.0, "max": 3.5})


PANEL = r"""
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';
const dir = process.env.JS + '/';

// ---- a small stand-in for the DOM: just what ui.js el(), shotpanel-ui.js and the plan panel use ---------------------------------
class Node {}
class Text extends Node { constructor(t) { super(); this.data = String(t); this.parentNode = null; } get textContent() { return this.data; } }
class Elem extends Node {
  constructor(tag) {
    super(); this.tag = tag; this.tagName = tag.toUpperCase(); this.children = []; this.attrs = {}; this.style = {}; this.dataset = {};
    this.handlers = {}; this.parentNode = null; this._cls = new Set(); this._value = null; this.checked = false; this.disabled = false; this.hidden = false;
    this.open = false; this.placeholder = ''; this.innerHTML = ''; this.title = '';
  }
  get className() { return [...this._cls].join(' '); }
  set className(v) { this._cls = new Set(String(v).split(/\s+/).filter(Boolean)); }
  get classList() { const s = this._cls; return { add: (...c) => c.forEach((x) => s.add(x)), remove: (...c) => c.forEach((x) => s.delete(x)), contains: (c) => s.has(c),
    toggle: (c, on) => { const want = on === undefined ? !s.has(c) : !!on; if (want) s.add(c); else s.delete(c); return want; } }; }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k === 'value') this._value = String(v);
    if (k === 'checked') this.checked = true;
    if (k === 'disabled') this.disabled = true;
    if (k === 'hidden') this.hidden = true;
    if (k === 'placeholder') this.placeholder = String(v);
    if (k === 'title') this.title = String(v);
    if (k === 'selected') this.selected = true;
    if (k === 'open') this.open = true;
  }
  getAttribute(k) { return this.attrs[k] ?? null; }
  append(...nodes) { for (const n of nodes) { const c = n instanceof Node ? n : new Text(n); c.parentNode = this; this.children.push(c); } }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  get textContent() { return this.children.map((c) => c.textContent).join(''); }
  set textContent(v) { this.children = []; this.append(String(v)); }
  get options() { return this.find((n) => n.tag === 'option'); }
  find(pred, out = []) { for (const c of this.children) { if (c instanceof Elem) { if (pred(c)) out.push(c); c.find(pred, out); } } return out; }
  get value() {
    if (this.tag === 'select') { const o = this.options; const s = o.find((x) => x.selected) || o[0]; return s ? s._value ?? s.textContent : ''; }
    if (this.tag === 'textarea') return this._value ?? this.textContent;
    return this._value ?? '';
  }
  set value(v) {
    if (this.tag === 'select') { let hit = false; for (const o of this.options) { o.selected = !hit && String(o._value) === String(v); hit = hit || o.selected; } return; }
    this._value = String(v);
  }
  addEventListener(t, fn) { (this.handlers[t] ||= []).push(fn); }
  dispatch(t, extra = {}) { const ev = { type: t, target: this, currentTarget: this, key: '', preventDefault() {}, stopPropagation() {}, ...extra }; for (const fn of this.handlers[t] || []) fn(ev); }
  click() { this.dispatch('click'); }
  querySelectorAll(sel) { return this.find((n) => (sel[0] === '.' ? n._cls.has(sel.slice(1)) : n.tag === sel)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  focus() {}
}
globalThis.Node = Node;
globalThis.document = { createElement: (t) => new Elem(t), createTextNode: (t) => new Text(t) };
globalThis.location = { hash: '' };

const { createPlan } = await import(pathToFileURL(`${dir}shotpanel-plan.js`).href);
const { section } = await import(pathToFileURL(`${dir}shotpanel-ui.js`).href);
const spec = JSON.parse(process.env.SPEC);

// ---- the shell around the panel ------------------------------------------------------------------------------------------------------
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(cond, ms = 3000) { const end = Date.now() + ms; while (Date.now() < end) { if (await cond()) return true; await sleep(20); } return false; }
const handlers = {}, toasts = [], asked = [], tabs = [], frames = [], patches = [], gets = [];
let results = spec.results;
const state = { shot: JSON.parse(JSON.stringify(spec.shot)), frame: 10, range: null, selection: {}, project: null };
const api = {
  async get(path) { gets.push(path); if (path.endsWith('/acceptance')) return results; throw new Error(`unexpected GET ${path}`); },
  async patch(path, body) { patches.push([path, body]); return {}; },
};
const ctx = {
  api, state, sceneDoc: () => spec.scene,
  on(n, fn) { (handlers[n] ||= []).push(fn); },
  emit(n, d) { (handlers[n] || []).forEach((fn) => fn(d)); },
  toast(m, k) { toasts.push([m, k]); },
  setFrame(f) { frames.push(f); state.frame = f; this.emit('frame', f); },
  showTab(a, t) { tabs.push([a, t]); },
  async refresh() { this.emit('shot', state.shot); },
};
let lives = [];
const kit = {
  ctx, api, shot: () => state.shot, frame: () => state.frame, live: (fn) => lives.push(fn),
  async run(fn, ok) { try { const r = await fn(); await ctx.refresh('shot'); if (ok) ctx.toast(ok, 'ok'); return r; } catch (e) { ctx.toast(e.message, 'error'); return undefined; } },
  rebuild() { draw(); },
  sendToDirector: async (t) => { asked.push(t); return true; },
};
const panel = createPlan(kit);
const root = new Elem('div');
function draw() { lives = []; const sec = section('plan', 'Plan', 'what this shot is for', panel.build(), { open: true }); panel.attach(sec); root.replaceChildren(sec); }

// ---- finding things ----------------------------------------------------------------------------------------------------------------------
const key = (k) => root.find((n) => n.dataset.k === k)[0];
const button = (text) => root.find((n) => n.tag === 'button' && n.textContent.trim() === text)[0];
const crit = (id) => root.find((n) => n.dataset.id === id)[0];
const inCrit = (id, pred) => crit(id).find(pred);
const type = (el, v, ev = 'input') => { el.value = v; el.dispatch(ev); };
const commit = (el, v) => { el.value = v; el.dispatch('change'); };
const last = () => patches[patches.length - 1][1].plan;

// 1. the plan as it is stored, drawn
draw();
assert.equal(asked.length, 0, 'drawing the panel asks the director for nothing');
const hint = () => root.find((n) => n.className.includes('sp-sec-h'))[0].textContent;
assert.equal(hint(), '2 beats', 'the header says how many beats before the results arrive');
assert.equal(key('pl-purpose').value, spec.shot.plan.purpose);
assert.equal(key('pl-timing').value, spec.shot.plan.timing);
const chips = root.find((n) => n.className.includes('pl-chip'));
assert.deepEqual(chips.map((c) => c.textContent), ['f0–39', 'f40–59', 'f60–95', 'f40'], 'the beats, the contact, the key pose');

// every field says what it is for, in a line
const labels = root.find((n) => n.tag === 'label' && n.className.includes('sp-l'));
assert.ok(labels.length >= 5 && labels.every((l) => l.find((n) => n.tag === 'small')[0]?.textContent.length > 20), 'every text field has a hint');
const blocks = root.find((n) => n.className.includes('pl-block'));
assert.deepEqual(blocks.map((b) => b.dataset.block), ['beats', 'contacts', 'key_poses', 'acceptance']);
assert.ok(blocks.every((b) => b.find((n) => n.className.includes('sp-bl'))[0].find((n) => n.tag === 'small')[0].textContent.length > 20), 'every list says what it is for');

// 2. chips jump the playhead, and light up where the playhead is
chips[0].find((n) => n.tag === 'button')[0].click();
chips[1].find((n) => n.tag === 'button')[0].click();
assert.deepEqual(frames, [0, 40]);
assert.ok(chips[0].find((n) => n.tag === 'button')[0].title.startsWith('Go to frames 0–39 (0 s)'));
state.frame = 45; lives.forEach((fn) => fn());
assert.deepEqual(chips.map((c) => c.classList.contains('now')), [false, true, false, false], 'the beat the playhead is in');
state.frame = 40; lives.forEach((fn) => fn());
assert.deepEqual(chips.map((c) => c.classList.contains('now')), [false, true, false, true], 'and the key pose it is on');

// 3. "Draft the plan from the script": offered because the shot came from the script, sends once, only when asked
const draft = button('Draft the plan from the script');
assert.ok(draft && draft.title.includes('2 script lines'));
assert.equal(asked.length, 0);
draft.click();
await until(() => asked.length);
assert.equal(asked.length, 1);
assert.match(asked[0], /^Draft the plan for the shot “Hana finds the letter”/);
assert.ok(asked[0].includes('s1.a.1') && asked[0].includes('s1.d.2'));
assert.deepEqual(tabs.at(-1), ['right', 'director']);
assert.ok(toasts.some(([m]) => m === 'The director has your request'));

// 4. the live results fill the checklist and the header
await until(() => hint().includes('of 4 pass'));
assert.equal(hint(), '2 beats · 2 of 4 pass');
assert.ok(gets.some((p) => p.endsWith('/acceptance')));
const mark = (id) => inCrit(id, (n) => n.className.includes('pl-mark'))[0];
assert.deepEqual(['acc_1', 'acc_2', 'acc_3', 'acc_4'].map((id) => crit(id).classList.contains(`st-${{ acc_1: 'fail', acc_2: 'pass', acc_3: 'open', acc_4: 'pass' }[id]}`)), [true, true, true, true]);
assert.equal(mark('acc_1').textContent, '✕'); assert.equal(mark('acc_2').textContent, '✓'); assert.equal(mark('acc_3').textContent, '');
assert.equal(inCrit('acc_1', (n) => n.className.includes('pl-why'))[0].textContent, 'Hana: 96 frames with no drawing (frames 0–95).');
assert.equal(inCrit('acc_1', (n) => n.className.includes('pl-word'))[0].textContent, 'Fails');
assert.equal(inCrit('acc_1', (n) => n.className.includes('pl-how'))[0].textContent, 'Measured: Every frame is drawn');
assert.equal(inCrit('acc_3', (n) => n.className.includes('pl-how'))[0].textContent, 'Judged by you');
const go = inCrit('acc_1', (n) => n.className.includes('pl-go'))[0];
assert.ok(!go.hidden && go.textContent === 'Go to frame 7'); go.click(); assert.equal(frames.at(-1), 7);
assert.ok(inCrit('acc_2', (n) => n.className.includes('pl-go'))[0].hidden, 'no frame to go to when it passes');
assert.equal(inCrit('acc_3', (n) => n.className.includes('pl-agent-note'))[0].textContent, 'claude wrote: Frame 70 has the wide eyes.');
assert.equal(root.find((n) => n.className.includes('pl-done'))[0].textContent, '2 of 4 pass · 1 fails · 1 is yours to judge');

// 5. the person ticks a judged point (or takes the tick back): the studio is asked, nothing is decided here
const tickBtns = (id) => inCrit(id, (n) => n.tag === 'button' && ['Passes', 'Not yet'].includes(n.textContent));
tickBtns('acc_3')[0].click();
await until(() => patches.length === 1);
assert.deepEqual(patches[0], [`/api/shots/${spec.shot.id}`, { plan: { acceptance: [{ id: 'acc_3', status: 'pass' }] } }]);
tickBtns('acc_3')[1].click();
await until(() => patches.length === 2);
assert.deepEqual(last(), { acceptance: [{ id: 'acc_3', status: 'fail' }] });
tickBtns('acc_4')[0].click();   // already ticked: pressing it again takes the tick back
await until(() => patches.length === 3);
assert.deepEqual(last(), { acceptance: [{ id: 'acc_4', status: 'open' }] });
assert.ok(tickBtns('acc_4')[0].classList.contains('on'), 'the tick the person gave shows as pressed');
assert.equal(inCrit('acc_1', (n) => n.tag === 'button' && ['Passes', 'Not yet'].includes(n.textContent)).length, 0, 'a measured point has nothing to tick');
commit(key('pl-note-acc_3'), '  Looks right at frame 70  ');
await until(() => patches.length === 4);
assert.deepEqual(last(), { acceptance: [{ id: 'acc_3', note: 'Looks right at frame 70' }] });
commit(key('pl-acc-acc_3'), 'Hana reads as surprised, not afraid');
await until(() => patches.length === 5);
assert.deepEqual(last(), { acceptance: [{ id: 'acc_3', text: 'Hana reads as surprised, not afraid' }] });
inCrit('acc_1', (n) => n.tag === 'button' && n.title === 'Remove this point from the checklist')[0].click();
await until(() => patches.length === 6);
assert.deepEqual(last(), { acceptance: [{ id: 'acc_1', remove: true }] });

// 6. writing the plan: every edit sends the field it changed, and the lists whole
state.frame = 10; draw();
commit(key('pl-purpose'), '  A new purpose.  ');
await until(() => patches.length === 7);
assert.deepEqual(last(), { purpose: 'A new purpose.' });
commit(key('pl-beat-0'), 'She walks in, humming');
await until(() => patches.length === 8);
assert.deepEqual(last().beats.map((b) => [b.start, b.end, b.text]), [[0, 39, 'She walks in, humming'], [40, 59, 'She sees the letter']]);
button('Add beat').click();
assert.ok(toasts.at(-1)[0].startsWith('Say what happens'), 'a beat needs words'); assert.equal(patches.length, 8);
type(key('pl-beat-text'), 'A beat at the start'); type(key('pl-beat-from'), '0'); type(key('pl-beat-to'), '5');
draw();   // the form's words survive the panel being drawn again
assert.equal(key('pl-beat-text').value, 'A beat at the start');
button('Add beat').click();
await until(() => patches.length === 9);
assert.deepEqual(last().beats.map((b) => [b.start, b.end]), [[0, 5], [0, 39], [40, 59]], 'the whole list, in order of time');
draw();   // (the studio's answer makes the panel draw itself again)
assert.equal(key('pl-beat-text').value, '', 'the form is empty once it is sent');
state.range = { start: 50, end: 70, primary: 55, layerId: null }; ctx.emit('range', state.range);
const retime = root.find((n) => n.tag === 'button' && n.textContent === 'Set frames')[0];
retime.click();
await until(() => patches.length === 10);
assert.deepEqual(last().beats.map((b) => [b.start, b.end]), [[40, 59], [50, 70]], 'the first beat takes the selected frames');
state.range = null; ctx.emit('range', null);
const noRange = root.find((n) => n.tag === 'button' && n.textContent === 'Set frames')[0];
noRange.click();
await until(() => patches.length === 11);
assert.deepEqual(last().beats.map((b) => [b.start, b.end]), [[10, 49], [40, 59]], 'no selection: the playhead, with the length it had');
root.find((n) => n.tag === 'button' && n.title === 'Remove this beat')[1].click();
await until(() => patches.length === 12);
assert.equal(last().beats.length, 1);

// the key pose and the contacts
type(key('pl-pose-text'), 'Hana spins round');
button('Add at frame 10').click();
await until(() => patches.length === 13);
assert.deepEqual(last().key_poses.map((p) => [p.frame, p.text]), [[10, 'Hana spins round'], [40, 'Hana mid-stride']]);
button('Add from frame 10').click();
await until(() => patches.length === 14);
assert.deepEqual(last().contacts.at(-1), { who: 'Hana', part: 'left foot', start: 10, end: 95 }, 'from the playhead to the end');
state.range = { start: 20, end: 30, primary: 25, layerId: null }; ctx.emit('range', state.range);
assert.ok(button('Add for frames 20–30'), 'the button says what it will use');
commit(key('pl-contact-new-who'), 'Bob'); commit(key('pl-contact-new-part'), 'both feet');
button('Add for frames 20–30').click();
await until(() => patches.length === 15);
assert.deepEqual(last().contacts.at(-1), { who: 'Bob', part: 'both feet', start: 20, end: 30 });
state.range = null; ctx.emit('range', null);
commit(key('pl-contact-part-0'), 'right hand');
await until(() => patches.length === 16);
assert.equal(last().contacts[0].part, 'right hand');

// 7. a new point of the checklist: what is asked and what is sent
commit(key('pl-new-type'), 'direction');
assert.ok(key('pl-new-dir') && key('pl-new-who'), 'direction asks who and which way');
assert.equal(key('pl-new-who').value, 'Hana', 'a direction is somebody\u2019s: the first of the cast is already chosen');
assert.deepEqual(key('pl-new-who').options.map((o) => o.textContent), ['Hana', 'Bob'], 'and there is no \u201ceveryone\u201d to choose');
commit(key('pl-new-who'), 'Hana'); commit(key('pl-new-dir'), 'right');
button('Add to the checklist').click();
await until(() => patches.length === 17);
assert.deepEqual(last(), { acceptance: [{ text: 'Hana travels left to right', kind: 'measured', check: { type: 'direction', who: 'Hana', dir: 'right' } }] });
commit(key('pl-new-type'), 'duration');
type(key('pl-new-min'), '3'); type(key('pl-new-max'), '5');
button('Add to the checklist').click();
await until(() => patches.length === 18);
assert.deepEqual(last().acceptance[0].check, { type: 'duration', min: 3, max: 5 });
button('I judge it').click();
type(key('pl-new-text'), 'The pause feels long enough');
button('Add to the checklist').click();
await until(() => patches.length === 19);
assert.deepEqual(last(), { acceptance: [{ text: 'The pause feels long enough', kind: 'judged' }] });
button('Add to the checklist').click();   // nothing written: it says so
assert.match(toasts.at(-1)[0], /Write what you will judge/); assert.equal(patches.length, 19);

// 8. a shot that did not come from the script asks in other words; one with nothing yet explains what to do
state.shot = { id: 'sht_2', name: 'Bob at the door', fps: 24, duration: 48, action: 'Bob knocks twice and waits.', cast: [], layers: [] };
results = { done: false, summary: '', counts: { pass: 0, fail: 0, unknown: 0, open: 0 }, criteria: [] };
draw();
assert.ok(!button('Draft the plan from the script'));
const ask2 = button('Ask the director to draft it');
assert.ok(ask2);
ask2.click();
await until(() => asked.length === 2);
assert.match(asked[1], /What happens in it: Bob knocks twice and waits\./);
assert.ok(root.textContent.includes('Nothing yet. Add what must be true for this shot to be finished'));
assert.equal(hint(), 'what this shot is for');
assert.ok(root.find((n) => n.tag === 'select' && n.dataset.k === 'pl-contact-new-who')[0].textContent.includes('Nobody is cast yet'));
process.stdout.write(JSON.stringify({ patches: patches.length }));
process.exit(0);
"""


def spec_for_panel():
    src = lambda i, t: {"project_id": "prj_1", "element_id": i, "text": t}   # noqa: E731
    shot = {"id": "sht_1", "name": "Hana finds the letter", "fps": 24, "duration": 96, "action": "Hana walks in and freezes.",
            "source": src("s1.a.1", "Hana walks in, humming, and finds a letter."), "cast": [{"id": "cst_1", "name": "Hana"}, {"id": "cst_2", "name": "Bob"}],
            "audio": [{"source": src("s1.d.2", "Who left this here?")}], "layers": [],
            "plan": {"purpose": "Hana comes in carefree and the letter stops her.", "timing": "Easy walk, then a hard stop.",
                     "beats": [{"start": 0, "end": 39, "text": "She walks in"}, {"start": 40, "end": 59, "text": "She sees the letter"}],
                     "key_poses": [{"frame": 40, "text": "Hana mid-stride"}],
                     "contacts": [{"who": "Hana", "part": "left foot", "start": 60, "end": 95, "note": "she plants it"}],
                     "acceptance": [{"id": "acc_1", "text": "Every frame is drawn", "kind": "measured", "check": {"type": "coverage"}, "status": "open"},
                                    {"id": "acc_2", "text": "Hana walks left to right", "kind": "measured",
                                     "check": {"type": "direction", "who": "Hana", "dir": "right"}, "status": "open"},
                                    {"id": "acc_3", "text": "Hana reads as surprised", "kind": "judged", "status": "open", "note": "Frame 70 has the wide eyes.",
                                     "note_by": "claude"},
                                    {"id": "acc_4", "text": "The pause feels long enough", "kind": "judged", "status": "pass", "by": "user", "ts": 1.0}]}}
    results = {"done": False, "summary": "2 of 4 pass, 1 fails, 1 waits for the person to judge.", "counts": {"pass": 2, "fail": 1, "unknown": 0, "open": 1},
               "criteria": [{"id": "acc_1", "text": "Every frame is drawn", "kind": "measured", "status": "fail", "why": "Hana: 96 frames with no drawing (frames 0–95).", "at": 7},
                            {"id": "acc_2", "text": "Hana walks left to right", "kind": "measured", "status": "pass", "why": "Hana travels 2.8 m left to right between frames 0 and 95."},
                            {"id": "acc_3", "text": "Hana reads as surprised", "kind": "judged", "status": "open", "why": "Waiting for the person to judge it."},
                            {"id": "acc_4", "text": "The pause feels long enough", "kind": "judged", "status": "pass", "why": "The person judged this passing.", "by": "user", "ts": 1.0}]}
    return {"shot": shot, "results": results, "scene": None}


@unittest.skipUnless(NODE, "node is not installed")
class PlanPanelTest(unittest.TestCase):
    def test_the_plan_section_shows_the_plan_and_sends_what_the_person_does(self):
        self.assertGreaterEqual(run_node(PANEL, spec_for_panel())["patches"], 19)


if __name__ == "__main__":
    unittest.main()
