"""Outdated drawings and the Progress panel in the interface, offline under node: the new frame state (legend, hover words, how a cell and
a drawing are painted), the line above the timeline and what its button asks for, the redraw of a selection, the words and thresholds of
the Progress cards, the panel itself on a minimal stand-in for the DOM, and the Review tab's account of what a redraw waits for. The
browser is looked at by hand (headless Firefox); everything that decides something is here."""

import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")

SCRIPT = r"""
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';
const dir = process.env.JS + '/';
const load = (n) => import(pathToFileURL(dir + n).href);

// A very small DOM: enough for el(), the line above the timeline and the Progress panel.
class Text { constructor(t) { this.data = String(t); } get textContent() { return this.data; } }
class Elem {
  constructor(tag) { Object.assign(this, { tag, children: [], attrs: {}, listeners: {}, style: {}, dataset: {}, className: '', hidden: false, disabled: false, title: '', innerHTML: '', offsetParent: {}, classList: { add() {} } }); }
  setAttribute(k, v) { this.attrs[k] = v; if (k === 'hidden') this.hidden = true; }
  addEventListener(n, fn) { (this.listeners[n] ||= []).push(fn); }
  append(...nodes) { for (const n of nodes) this.children.push(n instanceof globalThis.Node ? n : new Text(n)); }   // (as a browser does: null becomes the text "null")
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  get textContent() { return this.children.map((c) => c.textContent).join(''); }
  set textContent(t) { this.children = [new Text(t)]; }
  click() { for (const fn of this.listeners.click || []) fn({ target: this }); }
  find(pred) { for (const c of this.children) { if (c instanceof Elem) { if (pred(c)) return c; const r = c.find(pred); if (r) return r; } } return null; }
  all(pred, out = []) { for (const c of this.children) { if (c instanceof Elem) { if (pred(c)) out.push(c); c.all(pred, out); } } return out; }
  byClass(cls) { return this.find((n) => n.className.split(/\s+/).includes(cls)); }
  allClass(cls) { return this.all((n) => n.className.split(/\s+/).includes(cls)); }
}
globalThis.Node = Object.assign(class Node {}, {});
Object.setPrototypeOf(Elem.prototype, globalThis.Node.prototype); Object.setPrototypeOf(Text.prototype, globalThis.Node.prototype);
globalThis.document = { createElement: (t) => new Elem(t), createTextNode: (t) => new Text(t), createElementNS: (_ns, t) => new Elem(t), hidden: false };
globalThis.location = { hash: '' };
globalThis.localStorage = { getItem: () => null, setItem() {} };
const wait = () => new Promise((r) => setTimeout(r, 0));
const calls = []; let reply = () => ({ status: 200, ok: true, body: {} });
globalThis.fetch = async (url, opts) => { calls.push([opts.method, url, opts.body && JSON.parse(opts.body)]); const r = reply(url, opts); return { status: r.status, ok: r.ok, text: async () => JSON.stringify(r.body) }; };
const intervals = []; globalThis.setInterval = (fn) => { intervals.push(fn); return intervals.length; };

const TF = await load('timeline-frames.js'), TS = await load('timeline-strip.js'), TA = await load('timeline-actions.js'), O = await load('outdated.js');

// A shot as GET /api/shots/{id}/frames describes it: Mara's frames 4 and 8 are out of date (4 has a redraw on its way), Tom's frame 2 too.
const frames = () => ({
  lyr_m: { name: 'Mara', states: ['drawn', 'held', 'held', 'held', 'review', 'held', 'held', 'held', 'outdated', 'held'], jobs: { 4: 'job_4' },
    outdated: { 4: { why: ['pose'], text: 'The pose at frame 4 changed after this was drawn.', redrawing: true },
      8: { why: ['pose', 'camera'], text: 'The pose at frame 8 changed after this was drawn. The camera at frame 8 changed after this was drawn.', redrawing: false } } },
  lyr_t: { name: 'Tom', states: ['drawn', 'drawn', 'outdated'], jobs: {}, outdated: { 2: { why: ['endpoint'], text: 'Drawn from Tom’s key at 0 before that key was redrawn.', redrawing: false } } },
  lyr_x: { name: 'Plain', states: ['drawn'], jobs: {} },
});

// 1. The frame strip: the state is in the legend, has words on hover, and is painted in its own colours.
{
  const entry = TF.FRAME_STATES.find(([k]) => k === 'outdated');
  assert.deepEqual(entry.slice(0, 2), ['outdated', 'Out of date']); assert.match(entry[2], /made from something that has since changed/);
  assert.equal(TF.FRAME_STATES.findIndex(([k]) => k === 'outdated'), TF.FRAME_STATES.findIndex(([k]) => k === 'drawn') + 1, 'next to drawn, which it is a kind of');
  assert.ok(TF.FRAME_STATES.some(([k]) => k === 'stale') && TF.FRAME_STATES.some(([k]) => k === 'outdated'), 'told apart from stale');
  const row = { layer: { name: 'Mara' }, cast: { name: 'Mara' }, fs: frames().lyr_m };
  const M = { jobs: new Map([['job_4', { title: 'Mara · key f4' }]]) };
  let tip = TF.stripTip(row, 8, M, 24, null);
  assert.ok(tip.lines.includes('State: Out of date'));
  assert.ok(tip.lines.includes('Why: The pose at frame 8 changed after this was drawn. The camera at frame 8 changed after this was drawn.'));
  assert.ok(tip.lines.some((l) => l.startsWith('Nothing is redrawn until you ask')));
  tip = TF.stripTip(row, 4, M, 24, null);   // a redraw is in review: the frame says so, and still says the drawing it replaces is out of date
  assert.ok(tip.lines.includes('State: In review')); assert.ok(tip.lines.some((l) => l.startsWith('The drawing this replaces is out of date: The pose at frame 4')));
  assert.ok(tip.lines.includes('A new attempt is on its way.'));
  assert.ok(!TF.stripTip(row, 1, M, 24, null).lines.some((l) => l.includes('out of date')), 'a frame that is right says nothing');
  // How a cell is painted: violet, with the green of an approved drawing along its foot; not the orange hatch of a stale one.
  const T = { text: '#000', faint: '#999', st: { approved: '#0a0', stale: '#e70', previs: '#c98a12', waiting: '#bbb', outdated: '#a448c8' } };
  const paint = (st) => {
    const sets = [], calls_ = [];
    const g = new Proxy({ getTransform: () => ({ a: 1 }) }, { get: (t, k) => (k in t ? t[k] : (...a) => { calls_.push([k, ...a]); }), set: (t, k, v) => { t[k] = v; sets.push([k, v]); return true; } });
    const S = { geo: { duration: 3, ppf: 12, x: (f) => 10 + f * 12, visible: () => [0, 2], scrollX: 0 }, hover: null };
    TS.drawStrip(g, S, T, { id: 'r', fs: { states: ['empty', st, 'empty'] } }, 40, 8, 0);
    return { sets, calls: calls_ };
  };
  let p = paint('outdated');
  const fills = p.sets.filter(([k]) => k === 'fillStyle').map(([, v]) => v);
  assert.ok(fills.includes('#a448c8') && fills.includes('#0a0'), 'violet and green');
  assert.ok(fills.indexOf('#a448c8') < fills.lastIndexOf('#0a0'), 'the green foot is laid over the violet cell');
  assert.ok(p.calls.some(([k, x, y, w, h]) => k === 'fillRect' && y > 40 && h < 8), 'a foot, not the whole cell');
  assert.ok(!p.sets.some(([, v]) => v === '#e70'), 'not the stale colour');
  p = paint('drawn'); assert.ok(!p.sets.some(([, v]) => v === '#a448c8'));
  // The legend lists it, with words.
  const legend = TA.legendNode();
  const rows = []; (function walk(n) { for (const c of n.children || []) { if (c instanceof Elem) { if (c.className === 'tl-leg-row') rows.push(c.textContent); walk(c); } } })(legend);
  assert.ok(rows.includes('Out of date') && rows.includes('Stale'));
  assert.match(legend.textContent, /A violet cell with a green foot .* is an approved drawing that is out of date: what it was drawn from has changed since/);
  assert.match(legend.textContent, /A dashed amber cell is a drawing on hold until you approve the shot’s previs/, 'the previs words are still there');
}

// 2. The words of the line above the timeline, and what the buttons ask for.
{
  const f = frames();
  const all = O.list(f);
  assert.deepEqual(all.map((d) => [d.layer, d.frame, d.redrawing]), [['Tom', 2, false], ['Mara', 4, true], ['Mara', 8, false]], 'in order of the frames');
  assert.deepEqual(O.list(f, { layerId: 'lyr_m' }).map((d) => d.frame), [4, 8]);
  assert.deepEqual(O.list(f, { start: 3, end: 8 }).map((d) => d.frame), [4, 8]);
  assert.deepEqual(O.list(f, { layerId: 'lyr_m', start: 5, end: 7 }), []);
  assert.deepEqual(O.list(null), []); assert.deepEqual(O.list({}), []);
  const d = O.describe(f);
  assert.deepEqual([d.count, d.todo, d.redrawing], [3, 2, 1]);
  assert.equal(d.title, '3 drawings are out of date');
  assert.equal(d.why, 'the pose changed (2), the camera changed (1) and a drawing they were drawn from was redrawn (1)');
  assert.match(d.detail, /; 1 is being redrawn$/);
  assert.match(d.hint, /Nothing is redrawn until you ask/);
  assert.equal(O.describe({ lyr_x: f.lyr_x }), null);
  const one = O.describe({ lyr_t: { name: 'Tom', states: [], outdated: f.lyr_t.outdated } });
  assert.equal(one.title, '1 drawing is out of date'); assert.equal(one.why, 'a drawing they were drawn from was redrawn'); assert.equal(one.detail, one.why);

  const handlers = {}, toasts = [], refreshed = [], asked = [], selected = [], frameSet = [];
  const ctx = {
    state: { shot: { id: 's1', name: 'Leap', previs_state: { ok: true } }, frames: f },
    on: (n, fn) => { (handlers[n] ||= []).push(fn); }, emit: (n, x) => (handlers[n] || []).forEach((fn) => fn(x)),
    toast: (m, k) => toasts.push([k, m]), refresh: async (w) => { refreshed.push(w); },
    modal: async (title, body, buttons) => { asked.push([title, body.textContent]); return true; },
    select: (k, v) => selected.push([k, v]), setFrame: (x) => frameSet.push(x),
  };
  // The whole shot: only what is not being redrawn already is asked for.
  reply = () => ({ status: 200, ok: true, body: { queued: [{ frame: 2 }, { frame: 8 }], skipped: [], held: 0, text: 'Queued 2 redraws of outdated drawings.' } });
  let res = await O.redrawOutdated(ctx);
  assert.deepEqual(calls.at(-1), ['POST', '/api/shots/s1/redraw-outdated', {}]);
  assert.deepEqual(toasts.at(-1), ['ok', 'Queued 2 redraws of outdated drawings.']);
  assert.ok(['jobs', 'drawings', 'frames', 'overview'].every((w) => refreshed.includes(w)));
  assert.equal(res.queued.length, 2);
  // One layer; and the frames of a selection (with the layer the range was made on, or all of them).
  await O.redrawOutdated(ctx, { layerId: 'lyr_m' });
  assert.deepEqual(calls.at(-1), ['POST', '/api/shots/s1/redraw-outdated', { layer_id: 'lyr_m' }]);
  await O.redrawOutdated(ctx, { layerId: 'lyr_m', start: 3, end: 9 });
  assert.deepEqual(calls.at(-1), ['POST', '/api/shots/s1/redraw-outdated', { layer_id: 'lyr_m', frames: [8] }], 'frame 4 is already being redrawn');
  await O.redrawOutdated(ctx, { start: 0, end: 9 });
  assert.deepEqual(calls.at(-1), ['POST', '/api/shots/s1/redraw-outdated', { frames: [2, 8] }]);
  // Nothing to ask for says so and sends nothing.
  const n = calls.length;
  assert.equal(await O.redrawOutdated(ctx, { layerId: 'lyr_x' }), null); assert.equal(calls.length, n); assert.match(toasts.at(-1)[1], /Nothing out of date to redraw here/);
  assert.equal(await O.redrawOutdated(ctx, { layerId: 'lyr_m', start: 5, end: 7 }), null); assert.equal(calls.length, n);
  // A great many asks first.
  const big = { lyr_b: { name: 'Big', states: [], outdated: Object.fromEntries(Array.from({ length: 20 }, (_, i) => [i, { why: ['pose'], text: 'x', redrawing: false }])) } };
  const ctx2 = { ...ctx, state: { ...ctx.state, frames: big }, modal: async (title, body) => { asked.push([title, body.textContent]); return false; } };
  assert.equal(await O.redrawOutdated(ctx2), null); assert.equal(calls.length, n); assert.equal(asked.at(-1)[0], 'Redraw many drawings?'); assert.match(asked.at(-1)[1], /This asks for 20 new drawings/);
  // The previs holds them: the toast says so. A refusal is shown, nothing is claimed.
  ctx.state.shot = { id: 's1', name: 'Leap', previs_state: { ok: false, status: 'none' } };
  reply = () => ({ status: 200, ok: true, body: { queued: [{ frame: 2 }], skipped: [], held: 1, text: 'Queued 1 redraw of outdated drawings; 1 wait for the previs to be approved.' } });
  await O.redrawOutdated(ctx, { layerId: 'lyr_t' });
  assert.equal(toasts.at(-1)[0], 'warn'); assert.match(toasts.at(-1)[1], /wait for the previs to be approved\. It waits: the previs of this shot is not approved yet/);
  reply = () => ({ status: 400, ok: false, body: { error: 'no layer with id lyr_t' } });
  assert.equal(await O.redrawOutdated(ctx, { layerId: 'lyr_t' }), null); assert.deepEqual(toasts.at(-1), ['error', 'Could not queue the redraws: no layer with id lyr_t']);
  ctx.state.shot = { id: 's1', name: 'Leap', previs_state: { ok: true } };
  reply = () => ({ status: 200, ok: true, body: { queued: [], skipped: [{ frame: 4, text: 'already being redrawn' }], held: 0, text: 'Nothing outdated to redraw.' } });
  await O.redrawOutdated(ctx, { layerId: 'lyr_t' }); assert.deepEqual(toasts.at(-1), ['info', 'Nothing outdated to redraw. (frame 4: already being redrawn)']);

  // The line itself: hidden while everything is right, then the count, the reasons and the button.
  ctx.state.frames = { lyr_x: f.lyr_x };
  const bar = O.outdatedBar(ctx);
  assert.equal(O.outdatedBar(ctx), bar, 'built once');
  assert.equal(bar.hidden, true);
  ctx.state.frames = f; ctx.emit('frames', f);
  const text = (x) => x.textContent.replace(/\s+/g, ' ').trim();
  assert.equal(bar.hidden, false);
  assert.equal(text(bar.byClass('od-msg')), '3 drawings are out of date: the pose changed (2), the camera changed (1) and a drawing they were drawn from was redrawn (1); 1 is being redrawn');
  const redo = bar.byClass('od-redraw'), show = bar.byClass('od-show');
  assert.equal(text(redo), 'Redraw 2 outdated'); assert.equal(redo.disabled, false);
  assert.match(bar.title, /Nothing is redrawn until you ask/);
  show.click(); assert.deepEqual([selected.at(-1), frameSet.at(-1)], [['layerId', 'lyr_t'], 2]);
  reply = () => ({ status: 200, ok: true, body: { queued: [{ frame: 2 }, { frame: 8 }], skipped: [], held: 0, text: 'Queued 2 redraws of outdated drawings.' } });
  calls.length = 0; redo.click(); await wait(); await wait();
  assert.deepEqual(calls[0], ['POST', '/api/shots/s1/redraw-outdated', {}]);
  // Everything already on its way: nothing to press.
  ctx.state.frames = { lyr_m: { name: 'Mara', states: [], outdated: { 4: f.lyr_m.outdated[4] } } }; ctx.emit('frames', ctx.state.frames);
  assert.equal(redo.disabled, true); assert.equal(text(redo), 'Redraw outdated drawings'); assert.match(redo.title, /already being redrawn/); assert.match(text(bar.byClass('od-msg')), /^1 drawing is out of date: the pose changed; all are being redrawn$/);
  ctx.state.frames = { lyr_x: f.lyr_x }; ctx.emit('frames', ctx.state.frames); assert.equal(bar.hidden, true);
}

// 3. The range action over the timeline offers it for the frames selected.
{
  const R = await load('timeline-range.js');
  const f = frames(), asks = [];
  const ctx = { state: { shot: { id: 's1' }, frames: f } };
  const S = { range: { start: 3, end: 9, primary: 5, layerId: 'lyr_m' }, geo: { x: () => 20, viewW: 800 } };
  const act = R.createRangeAction(ctx, S, { offsetWidth: 220 }, () => {}, () => {}, () => asks.push('redraw'));
  act.update();
  const redo = act.node.byClass('tl-range-redo');
  assert.equal(redo.hidden, false); assert.equal(redo.textContent, 'Redraw outdated (1)', 'frame 8 of Mara; frame 4 is already being redrawn');
  redo.click(); assert.deepEqual(asks, ['redraw']);
  S.range = { start: 0, end: 9, primary: 5, layerId: null }; act.update(); assert.equal(redo.textContent, 'Redraw outdated (2)', 'a range made on the ruler covers every layer');
  S.range = { start: 5, end: 7, primary: 5, layerId: 'lyr_m' }; act.update(); assert.equal(redo.hidden, true, 'nothing out of date in those frames');
  const plain = R.createRangeAction(ctx, S, { offsetWidth: 220 }, () => {}, () => {});
  plain.update(); assert.equal(plain.node.byClass('tl-range-redo').hidden, true);
}

// 4. The Progress cards: the words, and when a number is poor enough to say what to do.
{
  const P = await load('progress.js');
  const metrics = (over = {}) => ({
    since: 1, hours: 24, until: 2, drawings: { asked: 18, approved: 12, rejected: 2, redraws: 3, redone_for_changes: 1, redraws_per_approved: 0.25,
      first_pass: { decided: 10, approved: 8, rate: 0.8 }, by_class: {} },
    time: { machine_s: { median: 70.4, n: 12 }, review_wait_s: { median: 840, n: 9 } },
    screen: { accepted_seconds: 4.25, accepted_frames: 102, in_window_seconds: 2.1, per_hour: 0.9 }, waiting: { review: 3, longest_s: 7560 }, line: '', ...over });
  assert.deepEqual([P.duration(45), P.duration(80), P.duration(100), P.duration(9000), P.duration(null), P.duration(NaN), P.duration(120), P.duration(5400)], ['45 s', '80 s', '1.7 min', '2.5 h', '—', '—', '2 min', '1.5 h']);
  assert.deepEqual([P.percent(0.667), P.percent(1), P.percent(null)], ['67%', '100%', '—']);
  assert.deepEqual([P.splitUnit('23.3 min'), P.splitUnit('70 s'), P.splitUnit('2.5 h'), P.splitUnit('12'), P.splitUnit('67%'), P.splitUnit('—')],
    [['23.3', 'min'], ['70', 's'], ['2.5', 'h'], ['12', ''], ['67%', ''], ['—', '']]);
  assert.equal(P.metricsPath('day', 'prj_1'), '/api/metrics?hours=24&project=prj_1'); assert.equal(P.metricsPath('week', null), '/api/metrics?hours=168'); assert.equal(P.metricsPath('all', null), '/api/metrics');
  assert.equal(P.metricsPath('nonsense', null), '/api/metrics?hours=24', 'an unknown window is the day');
  assert.equal(P.waitingLine(metrics()), '3 drawings are waiting for review, the oldest for 2.1 h.');
  assert.equal(P.waitingLine(metrics({ waiting: { review: 1, longest_s: 90 } })), '1 drawing is waiting for review, the oldest for 1.5 min.');
  assert.equal(P.waitingLine(metrics({ waiting: { review: 0, longest_s: null } })), ''); assert.equal(P.waitingLine(null), '');
  const c = Object.fromEntries(P.cards(metrics()).map((x) => [x.key, x]));
  assert.deepEqual(Object.keys(c), ['approved', 'first', 'redraws', 'draw', 'wait', 'seconds', 'hour']);
  assert.deepEqual([c.approved.label, c.approved.value, c.approved.sub], ['Drawings accepted', '12', 'of 18 asked for']);
  assert.deepEqual([c.first.label, c.first.value, c.first.sub], ['Right the first time', '80%', '8 of 10 accepted at first sight']);
  assert.deepEqual([c.redraws.label, c.redraws.value, c.redraws.sub], ['Extra tries per drawing', '0.25', '3 redraws']);
  assert.deepEqual([c.draw.label, c.draw.value, c.draw.sub], ['Time to draw one', '70 s', 'typical of 12']);
  assert.deepEqual([c.wait.label, c.wait.value, c.wait.sub], ['Wait for a decision', '14 min', 'typical of 9']);
  assert.deepEqual([c.seconds.label, c.seconds.value, c.seconds.sub], ['Animation accepted', '4.3 s', '102 frames']);
  assert.deepEqual([c.hour.label, c.hour.value, c.hour.sub], ['Accepted per hour', '0.9 s', 'of animation for each hour']);
  assert.ok(Object.values(c).every((x) => x.hint.length > 20 && x.hint.endsWith('.')), 'every number says what it means');
  assert.match(c.redraws.hint, /Redraws made because something changed \(outdated drawings\) are not counted/);
  assert.match(c.seconds.hint, /two characters on screen for a second count as two/);
  assert.deepEqual(Object.values(c).filter((x) => x.poor), [], 'a good morning has nothing to fix');
  assert.ok(Object.values(c).every((x) => x.advice === ''));
  // Poor: each says what to do, in plain words, and only then.
  const poor = Object.fromEntries(P.cards(metrics({
    drawings: { asked: 20, approved: 6, rejected: 9, redraws: 12, redone_for_changes: 0, redraws_per_approved: 2, first_pass: { decided: 12, approved: 3, rate: 0.25 }, by_class: {} },
    time: { machine_s: { median: 400, n: 5 }, review_wait_s: { median: 3600, n: 5 } }, screen: { accepted_seconds: 1, accepted_frames: 24, in_window_seconds: 0.2, per_hour: 0.2 } })).map((x) => [x.key, x]));
  assert.deepEqual(Object.keys(poor).filter((k) => poor[k].poor), ['approved', 'first', 'redraws', 'draw', 'wait', 'hour']);
  assert.match(poor.approved.advice, /open Review and decide/); assert.match(poor.first.advice, /model sheet.*Rig & staging.*clearer directions/);
  assert.match(poor.redraws.advice, /fix the cause/); assert.match(poor.draw.advice, /more image workers/); assert.match(poor.wait.advice, /open Review.*director approve the in-betweens/);
  assert.match(poor.hour.advice, /holds, cycles, camera moves/); assert.equal(poor.seconds.advice, '');
  // A few samples are not enough to call anything poor.
  const few = P.cards(metrics({ drawings: { asked: 3, approved: 0, rejected: 2, redraws: 2, redone_for_changes: 0, redraws_per_approved: null,
    first_pass: { decided: 3, approved: 0, rate: 0 }, by_class: {} }, screen: { accepted_seconds: 0, accepted_frames: 0, in_window_seconds: 0, per_hour: 0 } }));
  assert.deepEqual(few.filter((x) => x.poor), []);
  assert.deepEqual(P.cards(metrics({ drawings: { asked: 0, approved: 0, rejected: 0, redraws: 0, redone_for_changes: 0, redraws_per_approved: null, first_pass: { decided: 0, approved: 0, rate: null }, by_class: {} },
    time: { machine_s: { median: null, n: 0 }, review_wait_s: { median: null, n: 0 } } })).map((x) => x.value).slice(0, 5), ['0', '—', '—', '—', '—']);
  assert.deepEqual(P.cards(null), []);
}

// 5. The panel on a minimal DOM: it asks for the window and the project, draws the cards, and follows the chips.
{
  const P = await load('progress.js');
  const handlers = {}, shown = [];
  const answer = { since: 1, hours: 24, until: 2, drawings: { asked: 18, approved: 12, rejected: 2, redraws: 3, redone_for_changes: 1, redraws_per_approved: 0.25, first_pass: { decided: 10, approved: 8, rate: 0.8 }, by_class: {} },
    time: { machine_s: { median: 70, n: 12 }, review_wait_s: { median: 840, n: 9 } }, screen: { accepted_seconds: 4.25, accepted_frames: 102, in_window_seconds: 2.1, per_hour: 0.9 }, waiting: { review: 3, longest_s: 7560 } };
  reply = () => ({ status: 200, ok: true, body: answer });
  const ctx = { state: { project: { id: 'prj_1', name: 'Pilot' } }, on: (n, fn) => { (handlers[n] ||= []).push(fn); }, emit: (n, d) => (handlers[n] || []).forEach((fn) => fn(d)), showTab: (...a) => shown.push(a), toast() {} };
  const pane = new Elem('section');
  calls.length = 0;
  await P.mount(pane, ctx);
  ctx.emit('tab', { area: 'right', tab: 'progress' }); await wait(); await wait();
  assert.deepEqual(calls.at(-1), ['GET', '/api/metrics?hours=24&project=prj_1', undefined]);
  const cardsOf = () => pane.allClass('pg-card');
  assert.equal(cardsOf().length, 7);
  assert.ok(!/null|undefined/.test(pane.textContent), 'nothing that is not there is written out as a word');
  const first = cardsOf()[0];
  assert.equal(first.byClass('pg-label').textContent, 'Drawings accepted'); assert.equal(first.byClass('pg-num').textContent, '12of 18 asked for');
  assert.match(first.byClass('p-hint').textContent, /Drawings you or a director accepted/);
  assert.equal(cardsOf()[3].byClass('pg-num').textContent, '70 stypical of 12', 'the unit sits beside the number'); assert.equal(cardsOf()[3].byClass('pg-num').find((n) => n.tag === 'small').textContent, ' s');
  assert.match(pane.byClass('pg-wait').textContent, /3 drawings are waiting for review, the oldest for 2\.1 h\. Open Review/);
  pane.byClass('pg-wait').find((n) => n.tag === 'button').click(); assert.deepEqual(shown.at(-1), ['right', 'review']);
  assert.equal(pane.allClass('pg-card').filter((c) => c.className.includes('poor')).length, 0);
  assert.match(pane.byClass('pg-foot').textContent, /18 drawings asked for, 2 turned down, 1 redrawn because something changed\. Only drawings of characters are counted/);
  // The chips: another window and every project.
  const chips = pane.allClass('p-chip');
  assert.deepEqual(chips.map((b) => b.textContent), ['Last 24 hours', 'Last 7 days', 'All time', 'This project: Pilot', 'Every project']);
  chips[1].click(); await wait(); await wait(); assert.deepEqual(calls.at(-1), ['GET', '/api/metrics?hours=168&project=prj_1', undefined]);
  pane.allClass('p-chip')[4].click(); await wait(); await wait(); assert.deepEqual(calls.at(-1), ['GET', '/api/metrics?hours=168', undefined]);
  pane.allClass('p-chip')[2].click(); await wait(); await wait(); assert.deepEqual(calls.at(-1), ['GET', '/api/metrics', undefined]);
  assert.ok(pane.allClass('p-chip')[2].className.includes('on') && pane.allClass('p-chip')[4].className.includes('on'));
  // The studio cannot say: the reason is shown, not a blank panel.
  reply = () => ({ status: 404, ok: false, body: { error: 'no project with id prj_1' } });
  pane.allClass('p-chip')[0].click(); await wait(); await wait();
  assert.match(pane.byClass('error').textContent, /no project with id prj_1/);
}

// 6. The Review tab says what a redraw is drawn from and waits for.
{
  const R = await load('review.js');
  const ctx = { state: { assets: [], drawings: [{ id: 'drw_12', frame: 12, blob: 'b' }, { id: 'drw_0', frame: 0, blob: 'b' }],
    jobs: [{ id: 'job_new', title: 'Bob · key f12', status: 'review', drawing_id: 'drw_12', created: 5 }, { id: 'job_old', title: 'Bob · key f12', status: 'approved', drawing_id: 'drw_12', created: 1 }] } };
  const job = { deps: [{ drawing: 'drw_0' }, { drawing: 'drw_12', after: 'job_new' }] };
  const w = R.jobWait(job, ctx);
  assert.deepEqual(w.map((x) => [x.text, x.status, x.phrase]), [['“Bob · key f12”', 'review', 'needs approval first']]);
  ctx.state.jobs[0].status = 'approved';
  assert.deepEqual(R.jobWait(job, ctx), [], 'decided: nothing to wait for');
  assert.deepEqual(R.jobWait({ deps: [{ drawing: 'drw_12' }] }, ctx), [], 'a plain dependency on a drawing that has pixels never waits');
}
console.log('ok');
"""


@unittest.skipUnless(NODE, "node is needed to run the browser modules")
class OutdatedInterfaceTest(unittest.TestCase):
    def test_strip_bar_range_cards_and_panel(self):
        env = dict(os.environ, JS=str(ROOT / "web" / "js"))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", SCRIPT], env=env, capture_output=True,
                             text=True, timeout=120)
        self.assertEqual(run.returncode, 0, (run.stderr or run.stdout)[-3000:])
        self.assertEqual(run.stdout.strip(), "ok")


if __name__ == "__main__":
    unittest.main()
