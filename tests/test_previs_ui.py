"""The previs approval gate in the interface, offline under node: the words of the banner for every state (shot and scene), the queue
summary, the frame strip's new state (legend, hover words, how a cell is painted), and the banner itself on a minimal stand-in for
the DOM: what it shows, what Play does, that Approve asks first when the animatic was not played and sends the staging it was shown,
and that the person's refusal or a staging that changed meanwhile is reported. The browser itself is looked at by hand (headless
Firefox); everything that decides something is here."""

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

// A very small DOM: enough for el() and the banner (children, text, attributes, listeners, hidden, innerHTML).
class Text { constructor(t) { this.data = String(t); } get textContent() { return this.data; } }
class Elem {
  constructor(tag) { Object.assign(this, { tag, children: [], attrs: {}, listeners: {}, style: {}, dataset: {}, className: '', hidden: false, disabled: false, title: '', innerHTML: '' }); }
  setAttribute(k, v) { this.attrs[k] = v; if (k === 'hidden') this.hidden = true; }
  addEventListener(n, fn) { (this.listeners[n] ||= []).push(fn); }
  append(...nodes) { for (const n of nodes) this.children.push(typeof n === 'string' ? new Text(n) : n); }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  get textContent() { return this.children.map((c) => c.textContent).join(''); }
  set textContent(t) { this.children = [new Text(t)]; }
  click() { for (const fn of this.listeners.click || []) fn({ target: this }); }
  find(pred) { for (const c of this.children) { if (c instanceof Elem) { if (pred(c)) return c; const r = c.find(pred); if (r) return r; } } return null; }
  byClass(cls) { return this.find((n) => n.className.split(/\s+/).includes(cls)); }
}
globalThis.Node = Object.assign(class Node {}, {});
Object.setPrototypeOf(Elem.prototype, globalThis.Node.prototype); Object.setPrototypeOf(Text.prototype, globalThis.Node.prototype);
globalThis.document = { createElement: (t) => new Elem(t), createTextNode: (t) => new Text(t) };

const P = await load('previs.js');
const fmt = (ts) => (ts ? 'Oct 22, 6:41 PM' : '');
const state = (over = {}) => ({ required: true, status: 'none', ok: false, signature: 'sig1', approved_at: null, by: null, changed: [], scope: 'shot', scene_id: null, cuts: 0, new_cut: false, held: 0, ...over });
const shotOf = (over) => ({ id: 's1', name: 'Leap', previs_state: state(over) });

// 1. The words of the banner for each state.
{
  assert.equal(P.describe({ id: 's1' }), null, 'a studio without previs says nothing');
  let d = P.describe(shotOf(), { held: 0, fmt });
  assert.deepEqual([d.kind, d.canApprove, d.canRevoke, d.approveLabel], ['none', true, false, 'Approve previs']);
  assert.equal(d.title, 'Watch the animatic, then approve it to start drawing');
  assert.match(d.lead, /Nothing is drawn for this shot until you have watched its 3D animatic \(the mannequins acting on the set, seen through the shot’s camera\) and approved it\. Their poses, the set, the cameras, the lights and the length are approved together/);
  assert.equal(d.heldWords, '');
  assert.equal(P.describe(shotOf(), { held: 1, fmt }).heldWords, '1 drawing is waiting for your approval');
  assert.equal(P.describe(shotOf(), { held: 12, fmt }).heldWords, '12 drawings are waiting for your approval');
  d = P.describe(shotOf({ status: 'approved', ok: true, approved_at: 1, by: 'user' }), { fmt });
  assert.deepEqual([d.kind, d.title, d.canApprove, d.canRevoke], ['approved', 'Previs approved', false, true]);
  assert.equal(d.short, 'Previs approved Oct 22, 6:41 PM'); assert.match(d.lead, /You approved this animatic on Oct 22, 6:41 PM\. Drawings of this shot can start\. If the staging changes, you will be asked again/);
  d = P.describe(shotOf({ status: 'changed', approved_at: 1, changed: ['cameras', 'poses'] }), { held: 2, fmt });
  assert.deepEqual([d.kind, d.title, d.changedWords, d.approveLabel, d.canApprove, d.canRevoke], ['changed', 'Previs changed since you approved it', 'cameras and poses', 'Approve again', true, true]);
  assert.match(d.lead, /The staging changed since you approved it on Oct 22, 6:41 PM: cameras and poses\. Watch the animatic again and approve it\. New drawings of this shot wait until you do; drawings already queued or being drawn carry on/);
  assert.match(d.short, /Previs changed since you approved it \(cameras and poses\)/);
  d = P.describe(shotOf({ required: false }), { fmt });
  assert.deepEqual([d.kind, d.title, d.canApprove, d.canRevoke], ['off', 'Previs approval is off', false, false]); assert.match(d.lead, /Turn it on in Settings/);
  // A scene: one approval for every cut.
  d = P.describe(shotOf({ scope: 'scene', cuts: 3 }), { fmt });
  assert.equal(d.approveLabel, 'Approve all 3 cuts'); assert.match(d.lead, /for this scene until .* Approving covers all 3 cuts of the scene as they stand now/);
  d = P.describe(shotOf({ scope: 'scene', cuts: 3, status: 'approved', ok: true, approved_at: 1 }), { fmt }); assert.match(d.lead, /the scene’s animatic \(3 cuts\)/);
  d = P.describe(shotOf({ scope: 'scene', cuts: 2, new_cut: true }), { fmt }); assert.match(d.lead, /This cut was added after you approved the scene’s previs/);
  assert.equal(P.describe(shotOf({ scope: 'scene', cuts: 1 }), { fmt }).approveLabel, 'Approve previs', 'a scene of one cut is approved like a shot');
  assert.equal(P.partsWords(['cameras', 'poses', 'set']), 'cameras, poses and set'); assert.equal(P.partsWords(['frames']), 'length or size'); assert.equal(P.partsWords([]), '');
}

// 2. How many drawings wait, and the queue summary.
{
  const overview = { previs: { required: true, held: 5, shots: { s1: 2, s2: 3 } } };
  assert.equal(P.heldCount(overview, shotOf()), 2);
  const scene = { cuts: [{ shot_id: 's1' }, { shot_id: 's2' }, { shot_id: null }] };
  assert.equal(P.heldCount(overview, shotOf({ scope: 'scene' }), scene), 5, 'a scene’s approval covers its cuts: their drawings are counted together');
  assert.equal(P.heldCount(null, shotOf({ held: 4 })), 4, 'before the overview arrives the shot’s own count is used');
  const counts = { running: 1, queued: 2, waiting: 5, review: 1 };
  assert.deepEqual(P.queueParts(counts, overview.previs), ['1 drawing', '2 queued', '5 waiting for previs approval', '1 to review'], 'all five waiting drawings are held: no plain “waiting” part');
  assert.deepEqual(P.queueParts({ waiting: 5, running: 1 }, { required: true, held: 3 }), ['1 drawing', '2 waiting', '3 waiting for previs approval']);
  assert.deepEqual(P.queueParts({ waiting: 5 }, { required: false, held: 3 }), ['5 waiting'], 'with the gate off nothing is held for it');
  assert.deepEqual(P.queueParts({ waiting: 2 }, { required: true, held: 9 }), ['2 waiting for previs approval'], 'never more held than waiting');
  assert.deepEqual(P.queueParts({}, null), []); assert.deepEqual(P.queueParts({ failed: 1, review: 2 }, { required: true, held: 0 }), ['2 to review', '1 failed']);
  assert.equal(P.heldNote(shotOf({ ok: true, status: 'approved' })), ''); assert.equal(P.heldNote({ id: 'x' }), '');
  assert.match(P.heldNote(shotOf()), /It waits: the previs of this shot is not approved yet\. Watch the animatic and approve it/);
  assert.match(P.heldNote(shotOf({ status: 'changed' })), /the staging changed since you approved the previs/);
}

// 3. The frame strip: the new state is in the legend, has words on hover, and is painted in its own colour.
{
  const TF = await load('timeline-frames.js'), TS = await load('timeline-strip.js'), TA = await load('timeline-actions.js');
  const entry = TF.FRAME_STATES.find(([k]) => k === 'previs');
  assert.deepEqual(entry.slice(0, 2), ['previs', 'Waiting for previs']); assert.match(entry[2], /on hold until you have watched the shot’s 3D animatic and approved it/);
  assert.ok(TF.FRAME_STATES.findIndex(([k]) => k === 'previs') === TF.FRAME_STATES.findIndex(([k]) => k === 'waiting') + 1);
  const row = { layer: { name: 'Mara' }, cast: { name: 'Mara' }, fs: { states: ['empty', 'previs', 'waiting'], jobs: { 1: 'job_1' } } };
  const tip = TF.stripTip(row, 1, { jobs: new Map([['job_1', { title: 'Mara · key f1' }]]) }, 24, null);
  assert.equal(TF.stateAt(row, 1), 'previs'); assert.ok(tip.lines.includes('State: Waiting for previs')); assert.ok(tip.lines.some((l) => l.startsWith('Waiting for previs approval: press Approve in the previs banner')));
  assert.ok(!TF.stripTip(row, 2, { jobs: new Map() }, 24, null).lines.some((l) => l.includes('previs banner')), 'plain waiting says nothing of the previs');
  // How a cell is painted: filled and outlined in the previs colour (dashed once wide enough), not in the grey of a drawing that waits for a neighbour.
  const T = { text: '#000', faint: '#999', st: { approved: '#0a0', stale: '#e70', previs: '#c98a12', waiting: '#bbb' } };
  const paint = (st) => {
    const sets = [], calls = [];
    const g = new Proxy({ getTransform: () => ({ a: 1 }) }, { get: (t, k) => (k in t ? t[k] : (...a) => { calls.push([k, ...a]); }), set: (t, k, v) => { t[k] = v; sets.push([k, v]); return true; } });
    const S = { geo: { duration: 3, ppf: 12, x: (f) => 10 + f * 12, visible: () => [0, 2], scrollX: 0 }, hover: null };
    TS.drawStrip(g, S, T, { id: 'r', fs: { states: ['empty', st, 'empty'] } }, 40, 8, 0);
    return { sets, calls };
  };
  let p = paint('previs');
  assert.ok(p.sets.some(([k, v]) => k === 'fillStyle' && v === '#c98a12') && p.sets.some(([k, v]) => k === 'strokeStyle' && v === '#c98a12'));
  assert.ok(p.calls.some(([k, a]) => k === 'setLineDash' && Array.isArray(a) && a.length === 2), 'a wide cell is dashed');
  p = paint('waiting'); assert.ok(!p.sets.some(([, v]) => v === '#c98a12'));
  // The legend lists it with the rest.
  const legend = TA.legendNode();
  const rows = []; (function walk(n) { for (const c of n.children || []) { if (c instanceof Elem) { if (c.className === 'tl-leg-row') rows.push(c.textContent); walk(c); } } })(legend);
  assert.ok(rows.includes('Waiting for previs') && rows.includes('Waiting'));
  assert.match(legend.textContent, /A dashed amber cell is a drawing on hold until you approve the shot’s previs/);
}

// 4. The banner itself.
{
  const handlers = {}, events = [], calls = [];
  const wait = () => new Promise((r) => setTimeout(r, 0));
  let reply = () => ({ status: 200, ok: true, body: {} });
  globalThis.fetch = async (url, opts) => { calls.push([opts.method, url, opts.body && JSON.parse(opts.body)]); const r = reply(url, opts); return { status: r.status, ok: r.ok, text: async () => JSON.stringify(r.body) }; };
  globalThis.localStorage = { getItem: () => null, setItem() {} };
  let askAnswer = 'approve', asked = [];
  const ctx = {
    state: { shot: shotOf({ held: 3 }), overview: { previs: { required: true, held: 3, shots: { s1: 3 } } }, playing: false, scenePlay: false, frame: 7, jobs: [] },
    on: (n, fn) => { (handlers[n] ||= []).push(fn); }, emit: (n, d) => { events.push(n); (handlers[n] || []).forEach((fn) => fn(d)); },
    showTab: (...a) => { ctx.tabs.push(a); }, tabs: [], stage: { setMode: (m) => { ctx.mode = m; } }, sceneDoc: () => null,
    setFrame(f) { this.state.frame = f; }, toast: (m, k) => { ctx.toasts.push([k, m]); }, toasts: [],
    modal: async (title, body, buttons) => { asked.push([title, body.textContent, buttons.map((b) => b.label)]); return askAnswer; },
    refresh: async (what) => { ctx.refreshed.push(what); }, refreshed: [],
  };
  const bar = P.previsBanner(ctx, 'bar'), panel = P.previsBanner(ctx, 'panel');
  assert.equal(P.previsBanner(ctx, 'bar'), bar, 'built once, then reused when the Shot tab or the timeline draws itself again');
  const text = (n) => n.textContent.replace(/\s+/g, ' ').trim();
  // Not approved: the invitation, with Play and Approve, and how many drawings wait.
  assert.equal(panel.hidden, false); assert.equal(bar.hidden, false);
  assert.ok(panel.className.includes('pv-none')); assert.equal(panel.byClass('pv-title').textContent, 'Watch the animatic, then approve it to start drawing');
  assert.equal(panel.byClass('pv-held').textContent, '3 drawings are waiting for your approval.');
  assert.equal(text(bar.byClass('pv-text')), 'Watch the animatic, then approve it to start drawing'); assert.equal(bar.byClass('pv-held').textContent, ' · 3 drawings are waiting for your approval');
  const [bPlay, bApprove, bRevoke] = ['pv-play', 'pv-approve', 'pv-revoke'].map((c) => bar.byClass(c));
  assert.deepEqual([bPlay.hidden, bApprove.hidden, bRevoke.hidden], [false, false, true]); assert.equal(bApprove.textContent, 'Approve'); assert.equal(text(bPlay), 'Play');
  assert.equal(text(panel.byClass('pv-play')), 'Play animatic'); assert.equal(panel.byClass('pv-approve').textContent, 'Approve previs');
  // Play: the Composite tab in animatic mode, from the first frame, playing; the button becomes Pause.
  bPlay.click(); await wait();
  assert.deepEqual(ctx.tabs, [['center', 'stage']]); assert.equal(ctx.mode, 'animatic'); assert.deepEqual([ctx.state.playing, ctx.state.frame], [true, 0]);
  assert.ok(events.includes('playing')); assert.equal(text(bPlay), 'Pause'); assert.equal(text(panel.byClass('pv-play')), 'Pause');
  // Approve after playing it: no question, and the staging that was shown is what is sent.
  reply = (url) => (url.endsWith('/previs') ? { status: 200, ok: true, body: { status: 'approved' } } : { status: 200, ok: true, body: {} });
  bApprove.click(); await wait(); await wait();
  assert.equal(asked.length, 0, 'it was played, so nothing to ask');
  assert.deepEqual(calls.at(-1), ['POST', '/api/shots/s1/previs', { signature: 'sig1' }]);
  assert.ok(ctx.refreshed.includes('shot') && ctx.refreshed.includes('overview') && ctx.refreshed.includes('frames'));
  assert.match(ctx.toasts.at(-1)[1], /^Previs approved\. Drawings of “Leap” can start now \(3 drawings were waiting\)\.$/);
  // The studio now says approved: the banner follows, with when, Watch again and Take back.
  ctx.state.shot = shotOf({ status: 'approved', ok: true, approved_at: 5, by: 'user' }); ctx.state.overview = { previs: { required: true, held: 0, shots: {} } };
  ctx.state.playing = false; ctx.emit('shot', ctx.state.shot);
  assert.ok(bar.className.includes('pv-approved')); assert.equal(text(bar.byClass('pv-text')), `Previs approved ${P.whenText(5)}`); assert.match(P.whenText(5), /\d/); assert.equal(bar.byClass('pv-held').textContent, '');
  assert.deepEqual([bApprove.hidden, bRevoke.hidden], [true, false]); assert.equal(text(bPlay), 'Watch again');
  assert.equal(panel.byClass('pv-revoke').hidden, false); assert.equal(panel.byClass('pv-approve').hidden, true);
  // Taking it back asks first, then sends the request.
  askAnswer = false; calls.length = 0; bRevoke.click(); await wait(); await wait();
  assert.equal(asked.at(-1)[0], 'Take back the approval?'); assert.equal(calls.length, 0, 'kept when the person says keep it');
  askAnswer = true; bRevoke.click(); await wait(); await wait();
  assert.deepEqual(calls.at(-1), ['DELETE', '/api/shots/s1/previs', undefined]);
  // The staging changed meanwhile: the banner says what, and Approve asks first because this staging was never played.
  ctx.state.shot = shotOf({ status: 'changed', approved_at: 5, changed: ['cameras', 'poses'], signature: 'sig2', held: 1 }); ctx.state.overview = { previs: { required: true, held: 1, shots: { s1: 1 } } };
  ctx.emit('shot', ctx.state.shot);
  assert.ok(bar.className.includes('pv-changed')); assert.match(text(bar.byClass('pv-text')), /^Previs changed since you approved it \(cameras and poses\): watch it again, then approve$/);
  assert.equal(bApprove.textContent, 'Approve again'); assert.equal(bRevoke.hidden, true);
  askAnswer = null; calls.length = 0; bApprove.click(); await wait();
  assert.equal(asked.at(-1)[0], 'You have not played this animatic yet'); assert.deepEqual(asked.at(-1)[2], ['Cancel', 'Approve without playing', 'Play it first']); assert.equal(calls.length, 0, 'cancelled');
  askAnswer = 'play'; bApprove.click(); await wait(); await wait();
  assert.equal(ctx.state.playing, true, '“Play it first” plays it'); assert.equal(calls.length, 0);
  ctx.state.playing = false; ctx.emit('playing', false);
  askAnswer = 'approve'; bApprove.click(); await wait(); await wait();
  assert.deepEqual(calls.at(-1), ['POST', '/api/shots/s1/previs', { signature: 'sig2' }], 'approved without playing, when the person says so');
  // The studio refuses (the staging changed after it was shown, or the person is not the one asking): the message is shown, nothing is claimed.
  ctx.state.shot = shotOf({ signature: 'sig3' }); ctx.emit('shot', ctx.state.shot); ctx.state.playing = true; ctx.emit('playing', true); ctx.state.playing = false; ctx.emit('playing', false);
  reply = () => ({ status: 400, ok: false, body: { error: 'The staging changed after you last looked at it, so nothing was approved. Watch the animatic again, then approve it.' } });
  ctx.toasts.length = 0; bApprove.click(); await wait(); await wait();
  assert.deepEqual(ctx.toasts.at(-1), ['warn', 'The staging changed after you last looked at it, so nothing was approved. Watch the animatic again, then approve it.']);
  assert.ok(bar.className.includes('pv-none'), 'still not approved');
  // With the gate off the Shot tab says so and the timeline is quiet.
  ctx.state.shot = shotOf({ required: false }); ctx.emit('shot', ctx.state.shot);
  assert.equal(bar.hidden, true); assert.equal(panel.hidden, false); assert.equal(panel.byClass('pv-title').textContent, 'Previs approval is off'); assert.equal(panel.byClass('pv-play').hidden, true);
  ctx.state.shot = { id: 'old' }; ctx.emit('shot', ctx.state.shot); assert.equal(panel.hidden, true, 'a studio that does not know previs shows nothing');
}
console.log('ok');
"""


@unittest.skipUnless(NODE, "node is needed to run the browser modules")
class PrevisInterfaceTest(unittest.TestCase):
    def test_banner_words_strip_and_queue_summary(self):
        env = dict(os.environ, JS=str(ROOT / "web" / "js"))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", SCRIPT], env=env, capture_output=True,
                             text=True, timeout=120)
        self.assertEqual(run.returncode, 0, (run.stderr or run.stdout)[-3000:])
        self.assertEqual(run.stdout.strip(), "ok")


if __name__ == "__main__":
    unittest.main()
