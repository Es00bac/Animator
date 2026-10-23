"""The interface of scenes with several cameras and of the production focus, offline under node: which camera is live when, the
cameras of a shot in shot frames, every edit a cut list can take, the timeline's scene axis and its Cuts row (geometry, hit testing,
words), the viewport's list of cameras, playing a scene across its shots, and what the focus chip says. The browser itself is
looked at by hand (headless Firefox); everything that decides something is here."""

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
const SC = await load('scene-cams.js');
const TM = await load('timeline-model.js');
const VC = await load('viewport-camera.js');
const FO = await load('focus.js');
const { cameraAt } = await load('rig3d.js');
const near = (a, b, eps = 1e-9, msg = '') => assert.ok(Math.abs(a - b) < eps, `${msg} ${a} vs ${b}`);
const pos = (x, y = 1.5, z = 6) => ({ pos: [x, y, z], target: [0, 1, 0], fov: 35, roll: 0, ease: 'linear' });

// A scene of 96 frames: three cameras, three cuts; the open shot is the second cut (scene frames 32..69).
const scene = {
  id: 'scn_1', name: 'Chase', duration: 96, fps: 24,
  cameras: [
    { id: 'a', name: 'Camera A', keys: [{ f: 0, ...pos(0) }, { f: 95, ...pos(4) }] },
    { id: 'b', name: 'Side', keys: [{ f: 0, ...pos(7) }, { f: 60, ...pos(5, 1.2, -5) }] },
    { id: 'c', name: 'From above', keys: [{ f: 0, ...pos(0.5, 6.5, 2.5) }] },
  ],
  cuts: [{ camera_id: 'a', start: 0, end: 32, shot_id: 's1' }, { camera_id: 'b', start: 32, end: 70, shot_id: 's2' }, { camera_id: 'c', start: 70, end: 96, shot_id: 's3' }],
  shots: [{ id: 's1', name: 'Chase', camera_id: 'a', start: 0, duration: 32 }, { id: 's2', name: 'Chase · 2 (Side)', camera_id: 'b', start: 32, duration: 38 }, { id: 's3', name: 'Chase · 3 (From above)', camera_id: 'c', start: 70, duration: 26 }],
  aside: [],
};
const shiftOf = (keys, d) => keys.map((k) => ({ ...k, f: k.f + d }));
const mkShot = (id, name, cam, start, duration) => ({ id, name, fps: 24, width: 1920, height: 1080, duration, cast: [], objects: [], layers: [], camera: { keys: [] },
  scene: { id: 'scn_1', camera_id: cam, start }, camera3d: { keys: shiftOf(scene.cameras.find((c) => c.id === cam).keys, -start) } });
const shot2 = mkShot('s2', 'Chase · 2 (Side)', 'b', 32, 38);

// 1. Which camera is live: by the cut list, at a scene frame.
{
  const live = (sf) => SC.liveCameraId(scene, sf);
  assert.deepEqual([0, 31, 32, 69, 70, 95].map(live), ['a', 'a', 'b', 'b', 'c', 'c']);
  assert.equal(live(96), null); assert.equal(live(-1), null);
  const gap = { ...scene, cuts: [scene.cuts[0], scene.cuts[2]] };
  assert.equal(SC.liveCameraId(gap, 40), null, 'a gap of the edit has no live camera');
  assert.equal(SC.cutIndexAt(scene, 70), 2);
  assert.equal(SC.sceneFrame(shot2, 10), 42); assert.equal(SC.sceneStart({}), 0);
  assert.ok(SC.inScene(shot2, scene)); assert.ok(!SC.inScene(shot2, { ...scene, id: 'other' })); assert.ok(!SC.inScene({ id: 'x' }, scene));
}

// 2. The keys of any camera in the frames of the open shot.
{
  const own = SC.cameraKeys(shot2, scene, 'b');
  assert.equal(own, shot2.camera3d.keys, 'the shot reads its own camera from itself');
  const c = SC.cameraKeys(shot2, scene, 'a');
  assert.deepEqual(c.map((k) => k.f), [-32, 63]);
  assert.equal(SC.cameraKeys(shot2, scene, 'a'), c, 'the shifted copy is kept');
  // The shot with the picked camera's keys as its camera3d: the same object for its own camera, and the camera is the picked one.
  assert.equal(SC.withCamera(shot2, scene, 'b'), shot2); assert.equal(SC.withCamera(shot2, scene, null), shot2);
  const v = SC.withCamera(shot2, scene, 'c');
  assert.notEqual(v, shot2); assert.equal(SC.withCamera(shot2, scene, 'c'), v, 'kept while nothing changed');
  for (const f of [0, 10, 37]) assert.deepEqual(cameraAt(v, f), cameraAt({ camera3d: { keys: shiftOf(scene.cameras[2].keys, -32) } }, f));
  assert.equal(SC.activeCameraId(shot2, scene, 'zzz'), 'b', 'a camera the scene does not have is not picked');
  assert.equal(SC.activeCameraId(shot2, scene, 'a'), 'a'); assert.equal(SC.activeCameraId({ id: 'x' }, scene, 'a'), null);
  // A camera that changes (new keys) is not served from the old copy.
  const scene2 = { ...scene, cameras: scene.cameras.map((x) => (x.id === 'c' ? { ...x, keys: [{ f: 0, ...pos(9) }] } : x)) };
  assert.deepEqual(cameraAt(SC.withCamera(shot2, scene2, 'c'), 0).pos, [9, 1.5, 6]);
}

// 3. What the viewport draws: every camera, the live one by the cut list, the picked one, the shot's own.
{
  const cams = VC.shotCameras(shot2, scene, { frame: 5, selected: 'c' });
  assert.deepEqual(cams.map((c) => [c.id, c.live, c.own, c.selected, c.index]), [['a', false, false, false, 0], ['b', true, true, false, 1], ['c', false, false, true, 2]]);
  assert.equal(VC.liveCamera(cams).id, 'b'); assert.equal(VC.lookCamera(cams).id, 'c');
  assert.equal(VC.lookCamera(VC.shotCameras(shot2, scene, { frame: 5, selected: null })).id, 'b', 'with none picked: the shot’s own');
  assert.equal(VC.shotCameras(shot2, scene, { frame: 40 })[2].live, true, 'frame 40 of the shot is scene frame 72: the third cut');
  nearV(cams[0].at(0).pos, cameraAt({ camera3d: { keys: shiftOf(scene.cameras[0].keys, -32) } }, 0).pos);
  // A plain shot: its one staging camera, as before.
  const plain = { id: 'p', duration: 24, cast: [], camera3d: { keys: [{ f: 0, ...pos(1) }] } };
  const one = VC.shotCameras(plain);
  assert.equal(one.length, 1); assert.deepEqual([one[0].id, one[0].live, one[0].own, one[0].scene], ['main', true, true, false]);
  assert.equal(VC.shotCameras(plain, scene).length, 1, 'a scene that is not the shot’s own does not count');
  // The path over the whole scene: from before the shot (its first frame is scene frame 32) to after it.
  const pts = VC.sampleCamera(cams[0], 96, -32);
  assert.equal(pts[0].f, -32); assert.equal(pts[pts.length - 1].f, 63); assert.ok(pts.some((p) => p.f === 63) && pts.some((p) => p.f === -32));
  assert.ok(VC.sampleCamera(cams[0], 5000, -32).length < 200);
}
function nearV(a, b) { a.forEach((x, i) => near(x, b[i], 1e-9)); }

// 4. The edits of a cut list.
{
  const cuts = scene.cuts;
  const key = (cs) => cs.map((c) => `${c.camera_id}${c.start}-${c.end}`).join(' ');
  assert.deepEqual(Object.keys(SC.cutsBody(cuts)[0]), ['camera_id', 'start', 'end'], 'shot_id is not sent back');
  // Cut at a frame inside a cut: the new cut is filmed by the camera chosen and runs to the end of that cut.
  let r = SC.splitCut(cuts, 50, 'c'); assert.equal(key(r.cuts), 'a0-32 b32-50 c50-70 c70-96');
  r = SC.splitCut(cuts, 50, 'b'); assert.equal(key(r.cuts), 'a0-32 b32-50 b50-70 c70-96');
  assert.match(SC.splitCut(cuts, 32, 'a').error, /first frame of cut 2/); assert.match(SC.splitCut(cuts, 120, 'a').error, /not in any cut/);
  // Move a cut point: whole frames, never past the next cut point or the previous one, and only where two cuts meet.
  r = SC.moveCutPoint(cuts, 0, 40); assert.equal(key(r.cuts), 'a0-40 b40-70 c70-96'); assert.equal(r.at, 40);
  assert.equal(key(SC.moveCutPoint(cuts, 0, 500).cuts), 'a0-69 b69-70 c70-96');
  assert.equal(key(SC.moveCutPoint(cuts, 1, -5).cuts), 'a0-32 b32-33 c33-96');
  assert.equal(SC.moveCutPoint(cuts, 0, 32).same, true); assert.equal(SC.moveCutPoint(cuts, 0, 32.4).same, true);
  assert.match(SC.moveCutPoint([{ camera_id: 'a', start: 0, end: 10 }, { camera_id: 'b', start: 20, end: 30 }], 0, 15).error, /does not meet/);
  assert.equal(SC.moveCutPoint([{ camera_id: 'a', start: 0, end: 1 }, { camera_id: 'b', start: 1, end: 2 }], 0, 7).same, true, 'two one-frame cuts have nowhere to move');
  assert.deepEqual(cuts[0], { camera_id: 'a', start: 0, end: 32, shot_id: 's1' }, 'the scene’s own list is not changed');
  // Another camera for a cut: next to a cut of that camera, the two become one.
  r = SC.setCutCamera(cuts, 1, 'c'); assert.equal(key(r.cuts), 'a0-32 c32-96'); assert.equal(r.joined, 1);
  r = SC.setCutCamera(cuts, 1, 'a'); assert.equal(key(r.cuts), 'a0-70 c70-96'); assert.equal(r.joined, 1);
  r = SC.setCutCamera(cuts, 1, 'b'); assert.equal(r.same, true);
  r = SC.setCutCamera([{ camera_id: 'a', start: 0, end: 10 }, { camera_id: 'b', start: 10, end: 20 }, { camera_id: 'a', start: 20, end: 30 }], 1, 'a'); assert.equal(key(r.cuts), 'a0-30'); assert.equal(r.joined, 2);
  assert.equal(key(SC.setCutCamera([{ camera_id: 'a', start: 0, end: 10 }, { camera_id: 'b', start: 20, end: 30 }], 1, 'a').cuts), 'a0-10 a20-30', 'cuts with a gap between them stay two');
  // Take away the cut point before a cut: the one before carries on.
  assert.equal(key(SC.removeCutPoint(cuts, 1).cuts), 'a0-70 c70-96'); assert.match(SC.removeCutPoint(cuts, 0).error, /does not follow/);
}

// 5. The words after an edit.
{
  const out = { created: ['s9'], scene: { shots: [{ id: 's9', name: 'Chase · 2 (Side)' }] }, aside: [{ id: 's2', name: 'Chase · 2 (Side)', drawings: 14 }, { id: 's7', name: 'Empty', drawings: 0 }] };
  const text = SC.reportCuts('Cut moved to scene frame 40.', out);
  assert.match(text, /^Cut moved to scene frame 40\. “Chase · 2 \(Side\)” is a new shot/);
  assert.match(text, /“Chase · 2 \(Side\)” \(14 drawings\) is kept aside and comes back if a cut starts at its camera and frame again\./);
  assert.ok(!text.includes('Empty'), 'a shot with no drawings left aside is not worth a warning');
  assert.equal(SC.reportCuts('Done.', { created: [], aside: [] }), 'Done.');
  assert.equal(SC.nextCameraName(scene), 'Camera B', 'Camera A is taken, B is free');
  assert.equal(SC.nextCameraName({ cameras: [{ name: 'camera a' }, { name: 'Camera B' }] }), 'Camera C');
  assert.equal(SC.camVar(9), 'var(--cam-1)'); assert.equal(SC.camColors((n, d) => d).length, 8);
  assert.equal(SC.framesText(0, 1), 'frame 0'); assert.equal(SC.framesText(24, 48), 'frames 24–47'); assert.equal(SC.secs(36, 24), '1.50 s');
}

// 6. The timeline's axis: the scene's, with this shot a stretch of it.
{
  const g = new TM.Geo();
  Object.assign(g, { ppf: 10, duration: 38, origin: 32, total: 96, viewW: 1000 });
  near(g.x(0), TM.PAD + 320); near(g.xs(32), g.x(0)); near(g.cx(0), g.x(0) + 5);
  assert.equal(g.frameAt(g.x(0) + 1), 0); assert.equal(g.frameAt(g.x(0) - 1), -1); assert.equal(g.axisAt(g.x(0) + 1), 32);
  assert.equal(g.frameAt(g.x(38) + 1), 38, 'one past the last frame of the shot: another shot’s stretch');
  assert.equal(g.clampFrame(-5), 0); assert.equal(g.clampFrame(500), 37);
  near(g.totalW, 2 * TM.PAD + 960); near(g.fitPpf, (1000 - 2 * TM.PAD) / 96);
  assert.deepEqual(g.visible(), [0, 37]); assert.deepEqual(g.visibleAxis(), [0, 95]);
  g.scrollX = 400; assert.equal(g.axisAt(0), Math.floor((400 - TM.PAD) / 10)); near(g.x(0), TM.PAD + 320 - 400);
  // Without a scene nothing changes: origin 0, and the axis is the shot.
  const p = new TM.Geo(); Object.assign(p, { ppf: 10, duration: 48, viewW: 1000 });
  near(p.x(7), TM.PAD + 70); assert.equal(p.frameAt(TM.PAD + 75), 7); near(p.totalW, 2 * TM.PAD + 480); assert.deepEqual(p.visibleAxis(), p.visible());
}

// 7. The model: a Cuts row above the rest, the camera row of the camera being worked on.
{
  const state = { shot: { ...shot2, layers: [] }, scene, selection: { cameraId: null }, jobs: [], drawings: [] };
  let M = TM.buildModel(state);
  assert.deepEqual(M.rows.map((r) => r.type).filter((t) => t !== 'sound'), ['cuts', 'cam2d', 'cam3d']);   // (the sound lanes come with every shot) assert.equal(M.origin, 32); assert.equal(M.span, 96); assert.equal(M.scene, scene);
  assert.equal(M.rows[0].cuts, scene.cuts); assert.equal(M.rows[0].openShotId, 's2'); assert.equal(M.rows[0].y, 0); assert.equal(M.rows[1].y, TM.ROW_H.cuts);
  assert.deepEqual(M.rows[2].camera, { id: 'b', name: 'Side', index: 1, own: true }); assert.equal(M.rows[2].keys, shot2.camera3d.keys);
  M = TM.buildModel({ ...state, selection: { cameraId: 'c' } });
  assert.deepEqual(M.rows[2].camera, { id: 'c', name: 'From above', index: 2, own: false }); assert.deepEqual(M.rows[2].keys.map((k) => k.f), [-32]);
  M = TM.buildModel({ ...state, scene: null });
  assert.deepEqual(M.rows.map((r) => r.type).filter((t) => t !== 'sound'), ['cam2d', 'cam3d']); assert.equal(M.origin, 0); assert.equal(M.rows[1].camera, null);
  M = TM.buildModel({ ...state, scene: { ...scene, id: 'elsewhere' } });
  assert.deepEqual(M.rows.map((r) => r.type).filter((t) => t !== 'sound'), ['cam2d', 'cam3d'], 'the scene of another shot is not this shot’s');
  assert.equal(TM.buildModel({ shot: null }).rows.length, 0);
}

// 8. Under the pointer on the Cuts row, and what hovering says.
{
  const state = { shot: shot2, scene, selection: {}, jobs: [], drawings: [] }, M = TM.buildModel(state);
  const g = new TM.Geo(); Object.assign(g, { ppf: 10, duration: 38, origin: 32, total: 96, viewW: 1000, viewH: 300 });
  const at = (sf, dx = 5) => TM.PAD + sf * 10 + dx, y = TM.RULER_H + 10;
  let h = TM.hitTest(M, g, at(10), y);
  assert.equal(h.row.type, 'cuts'); assert.equal(h.cut.index, 0); assert.equal(h.axis, 10); assert.equal(h.outside, true, 'cut 1 is not the open shot’s stretch');
  h = TM.hitTest(M, g, at(50), y); assert.equal(h.cut.index, 1); assert.equal(h.outside, false);
  h = TM.hitTest(M, g, TM.PAD + 320 + 2, y); assert.equal(h.edge.index, 0); assert.equal(h.edge.at, 32); assert.equal(h.cut, undefined, 'the edge wins within a few pixels');
  h = TM.hitTest(M, g, TM.PAD + 320 - TM.EDGE_PX - 1, y); assert.equal(h.cut.index, 0);
  h = TM.hitTest(M, g, at(95), y); assert.equal(h.cut.index, 2);
  h = TM.hitTest(M, g, at(120), y); assert.equal(h.cut, undefined); assert.equal(h.gap, undefined, 'beyond the scene there is nothing');
  const gappy = { ...M, rows: [{ ...M.rows[0], cuts: [scene.cuts[0], { ...scene.cuts[2], start: 80 }] }, ...M.rows.slice(1)] };
  h = TM.hitTest(gappy, g, at(50), y); assert.deepEqual(h.gap, [32, 80]);
  h = TM.hitTest(M, g, at(15), TM.RULER_H - 10); assert.equal(h.area, 'ruler'); assert.equal(h.axis, 15);
  // The words.
  let d = TM.describe(TM.hitTest(M, g, at(50), y), M, state); assert.match(d.title, /^Cut 2 of 3 · Side$/); assert.ok(d.lines.some((l) => l.includes('“Chase · 2 (Side)” (open now)')));
  assert.ok(d.lines.some((l) => l.includes('Scene frames 32–69'))); assert.ok(d.lines.includes('Drag either of its edges to move the cut.'));
  assert.ok(TM.describe(TM.hitTest(M, g, at(10), y), M, state).lines.includes('Drag its right edge to move the cut.'));
  assert.ok(TM.describe(TM.hitTest(M, g, at(95), y), M, state).lines.includes('Drag its left edge to move the cut.'));
  const lone = { ...M, scene: { ...scene, cuts: [scene.cuts[0]] }, rows: [{ ...M.rows[0], cuts: [{ camera_id: 'a', start: 0, end: 96, shot_id: 's1' }] }, ...M.rows.slice(1)] };
  assert.ok(TM.describe(TM.hitTest(lone, g, at(10), y), lone, state).lines.includes('“Cut here” cuts to another camera at the playhead.'));
  d = TM.describe(TM.hitTest(M, g, TM.PAD + 322, y), M, state); assert.match(d.title, /^Cut point at scene frame 32/); assert.match(d.lines[0], /Camera A until here, Side from here/);
  d = TM.describe(TM.hitTest(gappy, g, at(50), y), gappy, state); assert.match(d.title, /^Not in the edit/);
  d = TM.describe({ area: 'ruler', frame: 5, axis: 40, note: null }, M, state); assert.match(d.title, /^Scene frame 40/); assert.match(d.lines[0], /Side is live here \(cut 2 of 3\)/);
  d = TM.describe({ area: 'ruler', frame: 5, axis: 80, note: null }, M, state); assert.match(d.lines[1], /Click to go to the shot “Chase · 3 \(From above\)”/);
  d = TM.describe({ area: 'row', row: M.rows[2], frame: 3, outside: false, diamond: { kind: 'cam3d', f: 3, key: { fov: 35, pos: [1, 2, 3] } } }, M, state);
  assert.match(d.title, /^Side key · frame 3 · 0\.13 s · scene frame 35$/);
  d = TM.describe({ area: 'row', row: M.rows[1], frame: 50, outside: true, axis: 82 }, M, state); assert.match(d.lines[0], /belongs to the shot “Chase · 3 \(From above\)”/);
}

// 9. The focus chip says which shot is in production, and what the queue holds for each.
{
  const project = { shot_docs: [{ id: 's1', name: 'Chase' }, { id: 's2', name: 'Chase · 2 (Side)' }], focus_shot_id: 's2' };
  let w = FO.chipWords(project); assert.deepEqual([w.on, w.label], [true, 'Drawing now: Chase · 2 (Side)']); assert.match(w.title, /library sheets .* still run, and the other shots wait/);
  w = FO.chipWords({ ...project, focus_shot_id: null }); assert.deepEqual([w.on, w.label], [false, 'All shots']);
  assert.equal(FO.chipWords({ ...project, focus_shot_id: 'gone' }).label, 'All shots', 'a focus on a shot that is not there says nothing');
  const jobs = [{ shot_id: 's1', status: 'running' }, { shot_id: 's1', status: 'queued' }, { shot_id: 's1', status: 'waiting' }, { shot_id: 's1', status: 'review' }, { shot_id: 's2', status: 'approved' }, { shot_id: null, status: 'running' }];
  assert.equal(FO.queueWords(jobs, 's1'), '1 drawing now · 2 waiting · 1 to review'); assert.equal(FO.queueWords(jobs, 's2'), null);
}

// 10. Playing a scene: the playhead crosses the cuts, switching shots; gaps are skipped; the end loops or stops.
{
  const SP = await load('scene-play.js'), EDIT = await load('scene-edit.js');
  const shots = Object.fromEntries(scene.shots.map((s) => [s.id, mkShot(s.id, s.name, s.camera_id, s.start, s.duration)]));
  const calls = [];
  globalThis.fetch = async (url) => {
    calls.push(url);
    const m = url.match(/^\/api\/shots\/(\w+)(\/drawings)?$/);
    return { status: 200, ok: true, text: async () => JSON.stringify(m[2] ? [{ id: `d_${m[1]}`, layer_id: 'l', frame: 0, blob: null }] : shots[m[1]]) };
  };
  const events = [];
  const handlers = {};
  const ctx = {
    state: { shot: shots.s1, scene, drawings: [], notes: [], frames: {}, frame: 30, playing: false, scenePlay: false, loop: true, selection: { castId: null, layerId: null, cameraId: null }, project: { shots: ['s1', 's2', 's3'] } },
    on: (n, fn) => { (handlers[n] ||= []).push(fn); }, emit: (n, d) => events.push([n, d]), toast: () => {}, refresh: async () => {}, select(k, v) { this.state.selection[k] = v; },
    setFrame(f) { this.state.frame = f; }, showTab() {}, stage: null,
  };
  EDIT.initScene(ctx);
  assert.equal(ctx.sceneDoc(), scene); assert.equal(ctx.sceneNow(), 30); assert.equal(ctx.liveCameraId(), 'a'); assert.equal(ctx.activeCameraId(), 'a');
  assert.deepEqual(ctx.cameraTarget().kind, 'shot'); ctx.selectCamera('c'); assert.equal(ctx.cameraTarget().kind, 'scene'); assert.equal(ctx.cameraTarget().start, 0);
  assert.equal(ctx.cameraShot().camera3d.keys[0].pos[1], 6.5); ctx.selectCamera(null);
  const player = ctx.scenePlayer;
  assert.equal(await player.start(), true);
  assert.deepEqual([ctx.state.scenePlay, ctx.state.playing, player.active], [true, true, true]);
  assert.ok(calls.includes('/api/shots/s2') && calls.includes('/api/shots/s3') && !calls.includes('/api/shots/s1'), `every other shot is loaded once: ${calls}`);
  const where = () => [ctx.state.shot.id, ctx.state.frame, ctx.sceneNow()];
  assert.deepEqual(where(), ['s1', 30, 30]);
  player.step(); assert.deepEqual(where(), ['s1', 31, 31]);
  player.step(); assert.deepEqual(where(), ['s2', 0, 32], 'across the cut: the next shot, its first frame');
  assert.ok(events.some(([n, d]) => n === 'shot' && d.id === 's2'));
  const run = (n) => { for (let i = 0; i < n; i++) player.step(); };
  run(37);
  assert.deepEqual(where(), ['s2', 37, 69]); player.step(); assert.deepEqual(where(), ['s3', 0, 70]);
  assert.equal(ctx.state.drawings[0].id, 'd_s3', 'the drawings of the shot come with it');
  run(25);
  assert.deepEqual(where(), ['s3', 25, 95]); player.step(); assert.deepEqual(where(), ['s1', 0, 0], 'the end of the scene loops');
  ctx.state.loop = false; run(95);
  assert.deepEqual(where(), ['s3', 25, 95]); assert.equal(ctx.state.playing, true); player.step();
  assert.deepEqual([ctx.state.playing, ctx.state.scenePlay], [false, false], 'without loop it stops on the last frame');
  assert.deepEqual(where(), ['s3', 25, 95]);
  // A gap in the edit is skipped over.
  const holey = { ...scene, cuts: [scene.cuts[0], { ...scene.cuts[2], start: 80 }] };
  ctx.state.scene = holey; ctx.state.shot = shots.s1; ctx.state.frame = 31; ctx.state.loop = true; assert.equal(await player.start(), true);
  player.step(); assert.deepEqual(where(), ['s3', 10, 80], 'frame 32 is in no cut: the next cut begins');
  player.stop(); assert.equal(ctx.state.playing, false);
  // Edits: what is sent to the studio.
  ctx.state.scene = scene; ctx.state.shot = shots.s2; ctx.state.frame = 5; ctx.state.scenePlay = false;
  const sent = [];
  globalThis.fetch = async (url, opts) => {
    sent.push([opts.method, url, opts.body && JSON.parse(opts.body)]);
    const next = SC.moveCutPoint(scene.cuts, 0, 40).cuts.map((c, i) => ({ ...c, shot_id: ['s1', 's9', 's3'][i] }));
    return { status: 200, ok: true, text: async () => JSON.stringify({ scene: { ...scene, cuts: next, shots: scene.shots, aside: [] }, shots: ['s1', 's9', 's3'], created: ['s9'], aside: [] }) };
  };
  const opened = [];
  ctx.openShot = async (id, o) => { opened.push([id, o]); };
  ctx.refresh = async () => {};
  await ctx.sceneOps.moveCut(0, 40);
  assert.deepEqual(sent, [['PUT', '/api/scenes/scn_1/cuts', { cuts: [{ camera_id: 'a', start: 0, end: 40 }, { camera_id: 'b', start: 40, end: 70 }, { camera_id: 'c', start: 70, end: 96 }] }]]);
  assert.deepEqual(opened, [['s1', { frame: 37, keep: true }]], 'the open shot was cut away: scene frame 37 is now in cut 1, which is shot s1');
}
console.log('ok');
"""


@unittest.skipUnless(NODE, "node is needed to run the browser modules")
class SceneInterfaceTest(unittest.TestCase):
    def test_scene_cameras_cuts_timeline_and_focus(self):
        env = dict(os.environ, JS=str(ROOT / "web" / "js"))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", SCRIPT], env=env, capture_output=True,
                             text=True, timeout=120)
        self.assertEqual(run.returncode, 0, (run.stderr or run.stdout)[-2500:])
        self.assertEqual(run.stdout.strip(), "ok")


if __name__ == "__main__":
    unittest.main()
