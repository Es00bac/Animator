"""The interface of the Motion tools, offline under node (web/js/motion-math.js, motion-draw.js, motion.js): what each tool asks the
studio for, the plain words a plan is described in, how a character is lined up to sit, where a click on the picture meets the floor,
and the controller itself (clicks only while a tool is active, Enter / Backspace / Esc, a plan that is stale cannot be applied, the
playhead goes to the start and the motion plays once). The plans it reads are the studio's own answers, made here. The browser is
looked at by hand (headless Firefox); everything that decides something is here."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from animator import rig, server

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")

SCRIPT = r"""
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';
const dir = process.env.JS + '/';
const load = (n) => import(pathToFileURL(dir + n).href);
const MM = await load('motion-math.js');
const MD = await load('motion-draw.js');
const { createMotion } = await load('motion.js');
const { apply, cameraBasis, project, rotY } = await load('rig3d.js');
const VM = await load('viewport-math.js');
const P = JSON.parse(process.env.PLANS);
const near = (a, b, eps = 1e-6, msg = '') => assert.ok(Math.abs(a - b) <= eps, `${msg} ${a} vs ${b}`);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let seed = 11;
const rnd = (lo, hi) => { seed = (seed * 16807) % 2147483647; return lo + ((hi - lo) * seed) / 2147483647; };

// 1. What each tool asks the studio for.
{
  const base = { shot: { id: 'sht_1' }, castId: 'cst_1', start: 12, fps: 24 };
  assert.equal(MM.walkRequest({ points: [] }, base).error, 'Click the floor in the 3D view to lay a path.');
  assert.match(MM.walkRequest({ points: [[0.1, 0.1]] }, { ...base, from: [0, 0] }).error, /too close to walk/);
  let r = MM.walkRequest({ points: [[1, 1], [3, 1.5]], style: 'tired', pace: 'brisk' }, { ...base, from: [0, 0] });
  assert.equal(r.url, '/api/shots/sht_1/cast/cst_1/walk');
  assert.deepEqual(r.body, { start: 12, to: [3, 1.5], via: [[1, 1]], style: 'tired', pace: 'brisk' });
  r = MM.walkRequest({ points: [[3, 1.5]], style: 'normal', pace: 'custom', seconds: 2.5 }, base);
  assert.deepEqual(r.body, { start: 12, to: [3, 1.5], via: [], style: 'normal', end: 72 }, 'a time of its own: an end frame, no pace');
  assert.deepEqual(MM.walkApply({ pace: 'run' }, { end: 70 }, r.body), { start: 12, end: 70, to: [3, 1.5], via: [], style: 'normal', run: true }, 'applying carries the preview’s end frame');
  assert.deepEqual(MM.walkApply({ pace: 'walk' }, { end: 70 }, r.body).run, false);

  assert.match(MM.turnRequest({ face: null }, { ...base, frames: 24 }).error, /Click a point/);
  assert.deepEqual(MM.turnRequest({ face: { toward: [2.004, 2] } }, { ...base, frames: 24 }).body, { start: 12, end: 36, toward: [2, 2] });
  assert.deepEqual(MM.turnRequest({ face: { yaw: 90.04 } }, { ...base, frames: 24 }).body, { start: 12, end: 36, yaw: 90 });
  assert.match(MM.jumpRequest({ land: null }, { ...base, frames: 20 }).error, /where the character lands/);
  assert.deepEqual(MM.jumpRequest({ land: [2, 0.5], height: 0.6, landing: 'crouch' }, { ...base, frames: 20 }).body, { start: 12, end: 32, to: [2, 0.5], height: 0.6, land: 'crouch' });
  assert.match(MM.sitRequest({ seat: null }, { ...base, frames: 30 }).error, /layout block/);
  let sit = MM.sitRequest({ seat: { kind: 'block', id: 'obj_1' } }, { ...base, frames: 30 });
  assert.deepEqual([sit.body, sit.holdFirst], [{ object_id: 'obj_1', start: 12, f: 42 }, null], 'on a block: the whole sitting down');
  sit = MM.sitRequest({ seat: { kind: 'floor' } }, { ...base, frames: 30 });
  assert.deepEqual([sit.body, sit.holdFirst], [{ seat: 0, f: 42 }, 12], 'on the floor: held as it stands first, then seated');
  sit = MM.sitRequest({ seat: { kind: 'floor' }, sitNow: true }, { ...base, frames: 30 });
  assert.deepEqual([sit.body, sit.holdFirst], [{ seat: 0, f: 12 }, undefined]);
  assert.deepEqual(MM.standRequest({ ...base, frames: 26 }).body, { start: 12, f: 38 });
  assert.match(MM.overrun(105, { duration: 100 }), /would end at frame 105, but the shot’s last frame is 99/);
  assert.equal(MM.overrun(99, { duration: 100 }), '');
}

// 2. The words, from the studio's own plans.
{
  let w = MM.walkWords(P.walk, 'Bob');
  assert.match(w.lines[0], /^Bob walks \d+\.\d m in \d+ steps, \d+\.\d s \(frames 12–\d+\) at about \d\.\d m\/s\.$/);
  assert.deepEqual([w.warns, w.fix], [[], null]);
  w = MM.walkWords(P.fast, 'Bob');
  assert.match(w.lines[0], /^Bob runs /);
  assert.match(w.warns[0], /^That is too fast to walk, so Bob runs\. Give it \d+ more frames \(\d+\.\d s in all\) to keep it a walk\.$/);
  assert.equal(w.fix.frames, P.fast.frames + P.fast.walk_more_frames);
  assert.match(w.fix.label, /^Take \d+\.\d s and keep it a walk$/);
  w = MM.walkWords(P.skate, 'Bob');
  assert.match(w.warns[0], /^That is faster than Bob’s legs can run, so the feet may skate over the floor\. About \d+ more frames would fix it\.$/);
  assert.equal(w.fix.frames, P.skate.frames + P.skate.more_frames);
  w = MM.walkWords(P.capped, 'Pip');
  assert.match(w.warns[0], /^Pip’s legs cannot walk as fast as a brisk walk, so this is the fastest walk Pip can do\. Choose Run for faster\.$/);
  assert.match(w.lines[0], /^Pip walks /);
  assert.match(MM.walkWords(P.walk_seated, 'Bob').warns[0], /^Bob is sitting or crouching at frame 30, and a walk starts from standing, so Bob would pop up at the first frame\./);
  assert.match(MM.walkWords({ ...P.walk, style: 'waddle', replaces: 3 }, 'Pip').lines.join(' '), /feet are bigger than Pip’s legs, so Pip waddles.*replaces 3 pose keys/);

  w = MM.turnWordsPlan(P.turn, 'Bob');
  assert.match(w.lines[0], /^Bob turns 45° to the left \(an eighth of a turn\) in 3 steps, 1\.0 s \(frames 0–24\), and ends facing toward the camera and screen right\.$/);
  assert.match(MM.turnWordsPlan(P.turn_none, 'Bob').lines[0], /already faces that way, so there is nothing to turn/);
  assert.equal(MM.turnWords(-90), '90° to the right (a quarter turn)');
  assert.equal(MM.turnWords(180), '180° to the left (a half turn, round to face the other way)');
  assert.deepEqual([0, 90, -90, 180, 45, -135, 135].map(MM.facingWords), ['toward the camera', 'toward screen right', 'toward screen left', 'away from the camera',
    'toward the camera and screen right', 'away from the camera and screen left', 'away from the camera and screen right']);

  w = MM.jumpWords(P.jump, 'Bob');
  assert.match(w.lines[0], /^Bob jumps 2\.0 m and rises 0\.6 m, in the air \d\.\d s \(frames 0–24\)\.$/);
  assert.deepEqual(w.warns, []);
  assert.match(MM.jumpWords(P.jump_quick, 'Bob').warns[0], /quick for a jump this high.*snappy, like a cartoon/);
  assert.match(MM.jumpWords(P.jump_slow, 'Bob').warns[0], /slow for a jump this high.*floaty, like the moon/);

  w = MM.sitWords(P.sit_near, 'Bob');
  assert.equal(w.lines[0], 'Bob sits down on “Stool” over 1.3 s (frames 0–30).');
  assert.deepEqual(w.warns, []);
  w = MM.sitWords(P.sit_far, 'Bob');
  assert.equal(w.warns.length, 2);
  assert.match(w.warns[0], /“Table” is about 2\.4 m from where the hips would land.*right behind Bob/);
  assert.match(w.warns[1], /too high for these legs to sit on/);
  assert.match(MM.sitWords({ ...P.sit_near, on: 'the floor', frames: 0, start: 30, end: 30 }, 'Bob').lines[0], /^Bob is seated on the floor at frame 30\.$/);
  assert.equal(MM.standWords(P.stand_seated, 'Bob').lines[0], 'Bob stands up over 1.1 s (frames 30–56).');
  assert.deepEqual(MM.standWords(P.stand_seated, 'Bob').warns, []);
  assert.match(MM.standWords(P.stand_standing, 'Bob').warns[0], /Bob is not sitting at frame 0/);

  // errors, in words
  assert.equal(MM.plainError('Not applied: a change needs a reason.'), 'Nothing was changed: an edit needs a reason, and none was given.');
  assert.equal(MM.plainError('Failed to fetch'), 'The studio did not answer. Is it still running?');
  assert.equal(MM.plainError("bad request: 'to'"), 'The studio could not read that request. Try the clicks again.');
  assert.equal(MM.plainError('That is too close to walk: pick a point further away'), 'That is too close to walk: pick a point further away.');
  assert.equal(MM.plainError(''), 'Something went wrong.');
  // natural times
  assert.ok(MM.turnFrames(180) > MM.turnFrames(45) && MM.turnFrames(0) >= 12);
  assert.ok(MM.jumpFrames(1.5) > MM.jumpFrames(0.3) && MM.jumpFrames(0.6) >= 8);
  near(MM.hangSeconds(0.8), 2 * Math.sqrt((2 * 0.8) / 9.81));
  assert.equal(MM.secs(36, 24), '1.5 s');
  assert.equal(MM.plural(1, 'step'), '1 step');
  assert.equal(MM.plural(2, 'more frame'), '2 more frames');
}

// 3. "Ask the director": the request in words, with what has been set so far.
{
  const t = MM.askWalk('Bob', { points: [[1, -1], [3, 1]], style: 'tired', pace: 'run' }, { start: 12, frames: 0, fps: 24, from: [0, 0] });
  assert.ok(t.includes('Have Bob run, tired, from where Bob stands (0.0, 0.0) through (1.0, -1.0) to (3.0, 1.0), starting at frame 12.'), t);
  assert.ok(MM.askWalk('Bob', { points: [[3, 1]], style: 'normal', pace: 'custom' }, { start: 0, frames: 72, fps: 24 }).includes('starting at frame 0 and taking about 3.0 s'));
  assert.ok(MM.askWalk('Bob', { points: [], pace: 'walk' }, { start: 0, fps: 24 }).includes('to … (tell me where)'));
  assert.ok(MM.askTurn('Bob', { face: { toward: [2, 2] } }, { start: 5, frames: 24, fps: 24 }).includes('to face the point (2.0, 2.0) on the floor, starting at frame 5 and taking about 1.0 s'));
  assert.ok(MM.askTurn('Bob', { face: { yaw: -90 } }, { start: 5, frames: 24, fps: 24 }).includes('to face toward screen left'));
  assert.ok(MM.askSit('Bob', { seat: { kind: 'block', id: 'x' } }, { start: 0, frames: 30, fps: 24, blockName: 'Stool' }).includes('sit down on “Stool”, starting at frame 0 and taking about 1.3 s'));
  assert.ok(MM.askSit('Bob', { seat: { kind: 'floor' }, sitNow: true }, { start: 7, frames: 30, fps: 24 }).includes('on the floor, seated at frame 7'));
  assert.ok(MM.askStand('Bob', { start: 30, frames: 26, fps: 24 }).includes('stand up from sitting, starting at frame 30 and taking about 1.1 s'));
  assert.ok(MM.askJump('Bob', { land: [2, 0.5], height: 0.6, landing: 'knee_slide' }, { start: 0, frames: 20, fps: 24 }).includes('jump to (2.0, 0.5) on the floor, rising about 0.6 m, starting at frame 0 and taking about 0.8 s, landing knee slide'));
}

// 4. Lining a character up with a block so that sitting down puts the hips on it.
{
  const inside = (b, p, tol) => {
    const a = (b.rot_y * Math.PI) / 180, dx = p[0] - b.pos[0], dz = p[1] - b.pos[2];
    const lx = Math.cos(a) * dx - Math.sin(a) * dz, lz = Math.sin(a) * dx + Math.cos(a) * dz, hw = b.size[0] / 2, hd = b.size[2] / 2;
    return b.shape === 'box' ? Math.abs(lx) <= hw + tol && Math.abs(lz) <= hd + tol : (lx / hw) ** 2 + (lz / hd) ** 2 <= (1 + tol) ** 2;
  };
  let kept = 0, moved = 0, turned = 0;
  for (let i = 0; i < 120; i++) {
    const block = { pos: [rnd(-4, 4), 0, rnd(-4, 4)], size: [rnd(0.4, 2.5), 0.45, rnd(0.4, 2)], rot_y: rnd(-180, 180), shape: i % 3 === 0 ? 'cylinder' : 'box' };
    const from = [block.pos[0] + rnd(-2.2, 2.2), block.pos[2] + rnd(-2.2, 2.2)], yaw = rnd(-180, 180);
    const fwd = [Math.sin((yaw * Math.PI) / 180), Math.cos((yaw * Math.PI) / 180)], back = rnd(0.1, 0.4);
    const hips = [-fwd[0] * back, -fwd[1] * back];                       // the hips go behind the feet, as sit_down_keys has them
    const to = MM.lineUpWith(block, from, yaw, hips);
    if (MM.overBlock(block, [from[0] + hips[0], from[1] + hips[1]])) {   // already sitting over it: nothing to do
      near(to.pos[0], from[0], 0.006); near(to.pos[1], from[1], 0.006); near(to.yaw, yaw, 0.06); kept++;
      continue;
    }
    moved++;
    const f2 = [Math.sin((to.yaw * Math.PI) / 180), Math.cos((to.yaw * Math.PI) / 180)];
    const landing = [to.pos[0] - f2[0] * back, to.pos[1] - f2[1] * back];   // the hips of the character where it stands now
    assert.ok(inside(block, landing, 0.02), `the hips land on the block: ${JSON.stringify({ block, from, yaw, to, landing })}`);
    assert.ok(MM.overBlock(block, landing) || inside(block, landing, 0.02));
    // it has its back to the block: it faces away from the way the block is
    const toward = [block.pos[0] - to.pos[0], block.pos[2] - to.pos[1]], n = Math.hypot(...toward);
    if (n > 1e-6) assert.ok(f2[0] * toward[0] / n + f2[1] * toward[1] / n < 0.75, 'its back is to the block');
    if (Math.abs(((to.yaw - yaw + 540) % 360) - 180) < 0.06) turned++;      // (the same way it faced)
  }
  assert.ok(kept > 3 && moved > 60, `${kept} kept, ${moved} moved`);
  assert.ok(turned > 5, 'a character who already has its back to the block keeps the way it faces');
  const blk = { pos: [0, 0, 0], size: [2, 0.45, 2], rot_y: 0, shape: 'box' };
  assert.equal(MM.overBlock(blk, [0.9, -0.9]), true); assert.equal(MM.overBlock(blk, [1.1, 0]), false);
  assert.equal(MM.overBlock({ ...blk, shape: 'cylinder' }, [0.9, -0.9]), false, 'the corner of a round block’s square is not on it');
  assert.equal(MM.overBlock({ ...blk, rot_y: 45, size: [2, 0.45, 0.2] }, [0.6, -0.6]), true, 'along a thin block turned 45 degrees (as the viewport turns it)');
  assert.equal(MM.overBlock({ ...blk, rot_y: 45, size: [2, 0.45, 0.2] }, [0.6, 0.6]), false, 'and across it');
}

// 5. Where a click on the picture meets the floor: the picture and the floor agree both ways.
{
  const W = 1600, H = 900;
  for (let i = 0; i < 50; i++) {
    const cam = VM.orbitCamera({ target: [rnd(-2, 2), 0.9, rnd(-2, 2)], dist: rnd(4, 12), az: rnd(-180, 180), el: rnd(20, 70) }, 40);
    const V = { cam, basis: cameraBasis(cam), W, H };
    const x = rnd(-4, 4), z = rnd(-4, 4), p = project(cam, [x, 0, z], W, H, V.basis);
    if (!p) continue;
    const got = MM.floorPoint(VM.floorHit, V, p[0], p[1]);
    assert.ok(got, 'a point on the floor in view is found');
    near(got[0], x, 0.006); near(got[1], z, 0.006);
  }
  const level = VM.orbitCamera({ target: [0, 1.5, 0], dist: 8, az: 0, el: 2 }, 40), V = { cam: level, basis: cameraBasis(level), W, H };
  assert.equal(MM.floorPoint(VM.floorHit, V, 800, 20), null, 'above the horizon there is no floor');
  assert.equal(MM.floorPoint(VM.floorHit, V, 800, 440, 3), null, 'nor floor further than the reach');
  assert.deepEqual(MM.addPoint([[0, 0]], [0.05, 0.05]), [[0, 0]], 'a double-click is one point');
  assert.deepEqual(MM.addPoint([[0, 0]], [1, 0]), [[0, 0], [1, 0]]);
  near(MM.pathLength([0, 0], [[3, 4], [3, 6]]), 7);
  assert.deepEqual([MM.yawToward([0, 0], [0, 5]), MM.yawToward([0, 0], [5, 0]), MM.yawToward([0, 0], [-5, 0])], [0, 90, -90]);
  assert.equal(MM.turnDelta(170, -170), 20);
  assert.equal(MM.turnDelta(-170, 170), -20);
}

// 6. What is drawn follows the same conventions as the rest of the viewport and the studio.
{
  for (const rot of [0, 30, 90, -45, 200]) {   // the top of a block, turned as the viewport turns its blocks
    const b = { pos: [1, 0.2, -2], size: [2, 0.5, 1], rot_y: rot, shape: 'box' }, top = MD.blockTop(b), R = rotY(rot);
    const want = [[-1, -0.5], [1, -0.5], [1, 0.5], [-1, 0.5]].map(([lx, lz]) => { const r = apply(R, [lx, 0, lz]); return [1 + r[0], 0.2 + 0.5 + 0.004, -2 + r[2]]; });
    top.forEach((q, i) => q.forEach((c, k) => near(c, want[i][k], 1e-9, `corner ${i} of a block turned ${rot}`)));
  }
  assert.equal(MD.blockTop({ pos: [0, 0, 0], size: [1, 1, 1], rot_y: 0, shape: 'cylinder' }).length, 28);
  // the arc of a jump is the studio's (animator/rig.py jump_arc)
  for (const [name, arc] of Object.entries(P.arcs)) {
    const [a, b, h, n] = P.arcArgs[name], mine = MD.jumpArc(a, b, h, n);
    assert.equal(mine.length, arc.length);
    mine.forEach((q, i) => q.forEach((c, k) => near(c, arc[i][k], 1e-4, `${name}[${i}][${k}]`)));
  }
  // a footprint runs from the heel to the toe tip along the way the foot points, and lies on the floor
  const st = { side: 'l', f: 10, x: 1, z: 2, yaw: 30 }, foot = { heel: 0.0765, tip: 0.187, width: 0.0189 }, poly = MD.footprint(st, foot);
  const f = [Math.sin(Math.PI / 6), Math.cos(Math.PI / 6)], l = [Math.cos(Math.PI / 6), -Math.sin(Math.PI / 6)];
  const us = poly.map((q) => (q[0] - 1) * f[0] + (q[2] - 2) * f[1]), vs = poly.map((q) => (q[0] - 1) * l[0] + (q[2] - 2) * l[1]);
  near(Math.min(...us), -foot.heel, 1e-9); near(Math.max(...us), foot.tip, 1e-9);
  assert.ok(Math.max(...vs.map(Math.abs)) <= 0.042 + 1e-9, 'wide enough to see, no wider than a foot');
  assert.ok(poly.every((q) => q[1] > 0 && q[1] < 0.02));
}

// 7. The controller, against a fake studio that answers with the real plans.
function world(opts = {}) {
  const handlers = {}, calls = [], toasts = [], asked = [], poses = [], panels = [];
  const shot = { id: 'sht_1', fps: 24, duration: opts.duration ?? 240,
    objects: [{ id: 'obj_stool', name: 'Stool', shape: 'box', pos: [0, 0, -0.3], size: [0.5, 0.45, 0.5], rot_y: 0 }],
    cast: opts.cast === undefined ? [{ id: 'cst_1', name: 'Bob', keys: [{ f: 0, root: { pos: [0, 0, 0], yaw: 0 }, joints: {} }] },
      { id: 'cst_2', name: 'Ann', keys: [{ f: 0, root: { pos: [4, 0, 1], yaw: 0 }, joints: {} }] }] : opts.cast };
  const ctx = {
    state: { shot, frame: 0, playing: false, scenePlay: false, selection: { castId: shot.cast[0]?.id || null } },
    on(n, fn) { (handlers[n] ||= []).push(fn); },
    emit(n, d) { for (const fn of handlers[n] || []) fn(d); },
    setFrame(f) { const v = Math.max(0, Math.min(shot.duration - 1, Math.round(f))); if (v === this.state.frame) return; this.state.frame = v; this.emit('frame', v); },
    select(kind, id) { this.state.selection[kind] = id; this.emit('select', { kind, id }); },
    toast(m, kind) { toasts.push([m, kind]); },
    async refresh(what) { calls.push(['refresh', what]); },
    askDirector(t) { asked.push(t); },
    api: { async post(url, body) { calls.push([url, body]); return opts.reply(url, body); } },
  };
  const H = { ctx, get member() { return shot.cast.find((c) => c.id === ctx.state.selection.castId) || null; },
    stopPlayback() { if (ctx.state.playing) { ctx.state.playing = false; ctx.emit('playing', false); } },
    redraw() {}, repaint() {}, showMotionPanel() { panels.push(1); }, act: { async setPose(id, f, patch) { poses.push([id, f, patch]); return { f }; } } };
  return { ctx, H, calls, toasts, asked, poses, panels, shot, mo: createMotion(H) };
}
const route = (url) => url.split('/').pop();
const previews = (W) => W.calls.filter(([u, b]) => b && b.preview === true);
const reply = (url, body) => {
  const r = route(url);
  if (!body.preview) return { keys: 30, start: body.start, end: body.end ?? body.f };
  if (r === 'walk') return body.end ? { ...P.walk, end: body.end, frames: body.end - body.start } : P.walk;
  if (r === 'turn') return body.yaw === 0 ? P.turn_none : P.turn;
  if (r === 'jump') return { ...P.jump, height: body.height, end: body.end, frames: body.end - body.start };
  if (r === 'sit') return body.object_id ? P.sit_near : { ...P.sit_near, on: 'the floor', object_id: null, over_block: null, start: body.f, frames: 0, end: body.f };
  if (r === 'stand') return P.stand_seated;
  throw new Error(`no such route ${url}`);
};

{
  // No tool, no clicks: the viewport is the viewport.
  let W = world({ reply });
  assert.equal(W.mo.tool, null);
  assert.equal(W.mo.click({ point: [1, 1], hit: null }), false);
  assert.equal(W.mo.key({ key: 'Escape' }), false);
  assert.equal(W.mo.key({ key: 'Backspace' }), false);
  await sleep(50); assert.equal(W.calls.length, 0, 'nothing is asked of the studio while no tool is active');
  // Nobody cast: the tools say so instead of doing nothing.
  const empty = world({ reply, cast: [] });
  empty.mo.setTool('walk');
  assert.equal(empty.mo.tool, null);
  assert.match(empty.toasts[0][0], /Cast a character first/);

  // Walk: clicks lay a path, the studio previews it, and what is applied is what was previewed.
  W.ctx.setFrame(12);
  W.mo.setTool('walk');
  assert.equal(W.mo.tool, 'walk'); assert.equal(W.panels.length, 1, 'the Motion panel is opened');
  assert.equal(W.mo.click({ point: [1, -1], hit: null }), true);
  assert.equal(W.mo.click({ point: [1.05, -1.02], hit: null }), true);
  assert.equal(W.mo.state.points.length, 1, 'a double-click is one point');
  W.mo.click({ point: [3, 1], hit: null });
  assert.equal(W.mo.click({ hit: { type: 'tag', id: 'cst_2' } }), false, 'name tags, cameras and joints keep their own clicks');
  assert.equal(W.mo.click({ hit: { type: 'cam', id: 'main' } }), false);
  assert.equal(W.mo.click({ hit: { type: 'ring' } }), true); assert.equal(W.mo.state.points.length, 2, 'the ring under the feet is for dragging');
  assert.equal(W.mo.click({ hit: { type: 'body', id: 'cst_2' } }), false, 'another character is picked, as before');
  assert.equal(W.mo.key({ key: 'Enter' }), true); assert.equal(W.mo.state.closed, true);
  assert.equal(W.mo.key({ key: 'Backspace' }), true); assert.deepEqual([W.mo.state.points.length, W.mo.state.closed], [1, false]);
  W.mo.click({ point: [3, 1], hit: null });
  assert.equal(W.mo.key({ key: 'q' }), false);
  assert.equal(W.mo.canApply(), false, 'no plan yet');
  await sleep(300);
  const asked = previews(W).at(-1);
  assert.equal(asked[0], '/api/shots/sht_1/cast/cst_1/walk');
  assert.deepEqual(asked[1], { start: 12, to: [3, 1], via: [[1, -1]], style: 'normal', pace: 'walk', preview: true });
  assert.equal(W.mo.run.plan.end, P.walk.end);
  assert.equal(W.mo.canApply(), true, W.mo.blocker());
  assert.match(W.mo.words().lines[0], /^Bob walks/);
  // A plan made for other settings cannot be applied before the studio has answered for the new ones.
  W.mo.set({ style: 'tired' });
  assert.equal(W.mo.canApply(), false);
  assert.equal(W.mo.blocker(), 'Working out the plan…');
  await sleep(300);
  assert.equal(W.mo.canApply(), true);
  assert.equal(previews(W).at(-1)[1].style, 'tired');
  const before = W.calls.length;
  await W.mo.apply();
  const after = W.calls.slice(before), posted = after.find(([u]) => typeof u === 'string' && u.endsWith('/walk'));
  assert.deepEqual(posted[1], { start: 12, end: P.walk.end, to: [3, 1], via: [[1, -1]], style: 'tired', run: false }, 'the studio is sent the very end frame it previewed, and no preview flag');
  assert.ok(after.findIndex((c) => c[0] === 'refresh') > after.indexOf(posted), 'the shot is reloaded after the walk');
  assert.match(W.toasts.at(-1)[0], /^Bob walks \d+\.\d m \(frames 12–\d+\)\.$/);
  assert.deepEqual([W.ctx.state.frame, W.ctx.state.playing], [12, true], 'the playhead is at the start and the motion plays');
  assert.equal(W.mo.state.points.length, 0, 'the clicks are done with; the tool is still there for the next motion');
  assert.equal(W.mo.tool, 'walk');
  for (let f = 13; f <= P.walk.end + 2 && W.ctx.state.playing; f++) W.ctx.setFrame(f);       // the clock runs
  assert.deepEqual([W.ctx.state.playing, W.ctx.state.frame], [false, P.walk.end], 'it plays once and stops where the character stands');
  assert.equal(W.mo.key({ key: 'Escape' }), true); assert.equal(W.mo.tool, null);
  assert.equal(W.mo.click({ point: [1, 1], hit: null }), false);

  // A refused edit (no reason given) says so in words, changes nothing in the tool, and can be tried again.
  W = world({ reply: (u, b) => { if (!b.preview) throw new Error('Not applied: a change needs a reason.'); return reply(u, b); } });
  W.ctx.setFrame(12); W.mo.setTool('walk'); W.mo.click({ point: [3, 1], hit: null });
  await sleep(300); await W.mo.apply();
  assert.equal(W.mo.run.error, 'Nothing was changed: an edit needs a reason, and none was given.');
  assert.equal(W.toasts.at(-1)[1], 'error'); assert.equal(W.mo.state.points.length, 1); assert.equal(W.ctx.state.playing, false); assert.equal(W.mo.run.applying, false);
  // A plan that does not fit in the shot is not applied.
  W = world({ reply, duration: 100 });
  W.ctx.setFrame(12); W.mo.setTool('walk'); W.mo.click({ point: [3, 1], hit: null });
  await sleep(300);
  assert.match(W.mo.blocker(), /would end at frame \d+, but the shot’s last frame is 99/);
  assert.equal(W.mo.canApply(), false);
  // A path to the character's own feet is a step, not a walk.
  W = world({ reply }); W.mo.setTool('walk'); W.mo.click({ point: [0.1, 0.1], hit: null });
  assert.match(W.mo.request().error, /too close to walk/);
  // Another character, another shot: the clicks belong to the one they were made for.
  W = world({ reply }); W.mo.setTool('walk'); W.mo.click({ point: [3, 1], hit: null });
  W.ctx.select('castId', 'cst_1'); assert.equal(W.mo.state.points.length, 1, 'picking the same character again changes nothing');
  W.ctx.select('castId', 'cst_2'); assert.equal(W.mo.state.points.length, 0);
  W.mo.click({ point: [3, 1], hit: null }); W.ctx.emit('shot', { id: 'sht_other', objects: [] }); assert.equal(W.mo.state.points.length, 0);
  // "Ask the director" puts the request, in words, in the message box.
  W = world({ reply }); W.ctx.setFrame(12); W.mo.setTool('walk'); W.mo.click({ point: [1, -1], hit: null }); W.mo.click({ point: [3, 1], hit: null });
  W.mo.ask();
  assert.ok(W.asked[0].startsWith('Have Bob walk from where Bob stands (0.0, 0.0) through (1.0, -1.0) to (3.0, 1.0), starting at frame 12.'), W.asked[0]);

  // Turn: a point, a block, another character or the dial; stepping around, not spinning.
  W = world({ reply }); W.mo.setTool('turn');
  assert.match(W.mo.request().error, /Click a point/);
  W.mo.click({ point: [2, 2], hit: null });
  assert.deepEqual(W.mo.request().body, { start: 0, end: W.mo.turnN(), toward: [2, 2] });
  W.mo.click({ hit: { type: 'block', id: 'obj_stool' } }); assert.deepEqual(W.mo.state.face, { toward: [0, -0.3] });
  W.mo.click({ hit: { type: 'body', id: 'cst_2' } }); assert.deepEqual(W.mo.state.face, { toward: [4, 1] }, 'a click on another character faces that character');
  W.mo.setFace({ yaw: 90 }); assert.deepEqual(W.mo.request().body, { start: 0, end: W.mo.turnN(), yaw: 90 });
  near(W.mo.turnAmount(), 90, 1e-9); assert.equal(W.mo.turnN(), MM.turnFrames(90, 24));
  await sleep(300); assert.equal(W.mo.canApply(), true, W.mo.blocker());
  W.mo.setFace({ yaw: 0 }); await sleep(300);
  assert.equal(W.mo.blocker(), 'The character already faces that way.');

  // Jump: the landing point and the height.
  W = world({ reply }); W.mo.setTool('jump');
  assert.match(W.mo.request().error, /where the character lands/);
  W.mo.click({ point: [2, 0.5], hit: null });
  assert.deepEqual(W.mo.request().body, { start: 0, end: MM.jumpFrames(0.6, 24), to: [2, 0.5], height: 0.6, land: 'crouch' });
  W.mo.set({ height: 1.2 }); assert.equal(W.mo.request().body.end, MM.jumpFrames(1.2, 24));
  W.mo.click({ hit: { type: 'block', id: 'obj_stool' } }); assert.match(W.toasts.at(-1)[0], /layout block, not the floor/);
  await sleep(300); assert.equal(W.mo.canApply(), true, W.mo.blocker());

  // Sit: a block gets the whole sitting down; the floor holds the standing pose first. Standing up has its own plan.
  W = world({ reply }); W.mo.setTool('sit');
  W.mo.click({ hit: { type: 'block', id: 'obj_stool' } });
  assert.deepEqual(W.mo.request().body, { object_id: 'obj_stool', start: 0, f: MM.sitFrames(24) });
  await sleep(300);
  assert.equal(W.mo.canApply(), true, W.mo.blocker());
  assert.ok(W.calls.some(([u, b]) => u.endsWith('/stand') && b.preview), 'standing up is previewed beside it');
  assert.match(W.mo.standWords().lines[0], /^Bob stands up/);
  let b4 = W.calls.length; await W.mo.apply();
  assert.deepEqual(W.calls.slice(b4).find(([u]) => u.endsWith('/sit'))[1], { object_id: 'obj_stool', start: 0, f: MM.sitFrames(24) });
  assert.equal(W.poses.length, 0, 'a block needs no held pose');
  assert.deepEqual([W.ctx.state.frame, W.ctx.state.playing], [0, true]);
  W.H.stopPlayback(); W.ctx.setFrame(0);                                           // (the clock stops; the playhead is back at the start)
  W.mo.click({ hit: { type: 'ring' } });                                            // the floor, by a click on the ring under the feet
  assert.deepEqual(W.mo.state.seat, { kind: 'floor' });
  await sleep(300);
  assert.equal(W.mo.canApply(), true, W.mo.blocker());
  assert.match(W.mo.words().lines[0], /^Bob sits down on the floor over 1\.3 s \(frames 0–30\)\.$/);
  b4 = W.calls.length; await W.mo.apply();
  assert.deepEqual(W.poses, [['cst_1', 0, {}]], 'the standing pose is kept at the first frame');
  assert.deepEqual(W.calls.slice(b4).find(([u]) => u.endsWith('/sit'))[1], { seat: 0, f: MM.sitFrames(24) });
}
console.log('ok');
"""


def make_plans(studio):
    s = studio
    sid = s.create_shot(s.create_project("P")["id"], "S", duration=240)["id"]
    cid = s.add_cast(sid, s.create_asset("character", "Bob", "")["id"], pos=[0, 0, 0])["id"]
    pip = s.add_cast(sid, s.create_asset("character", "Pip", "", body={"height_m": 0.9, "preset": "penguin"})["id"], pos=[0, 0, 0])
    stool = s.add_object(sid, "Stool", "box", [0.0, 0.0, -0.3], [0.5, 0.45, 0.5])
    table = s.add_object(sid, "Table", "box", [3.0, 0.0, -0.3], [1.2, 0.75, 0.6])
    plans = {
        "walk": s.walk(sid, cid, 12, None, [3, 1], pace="walk", via=[[1, -1]], preview=True),
        "fast": s.walk(sid, cid, 12, 22, [3, 1], via=[[1, -1]], preview=True),
        "skate": s.walk(sid, cid, 0, 12, [8, 1], run=True, preview=True),
        "capped": s.walk(sid, pip["id"], 0, None, [4, 1.5], pace="brisk", via=[[1.5, -1]], preview=True),
        "turn": s.turn(sid, cid, 0, 24, toward=[2, 2], preview=True),
        "turn_none": s.turn(sid, cid, 0, 24, yaw=0, preview=True),
        "jump": s.jump(sid, cid, 0, 24, [2, 0], height=0.6, preview=True),
        "jump_quick": s.jump(sid, cid, 0, 8, [2, 0], height=1.5, preview=True),
        "jump_slow": s.jump(sid, cid, 0, 70, [2, 0], height=0.3, preview=True),
        "sit_near": s.pose_sit(sid, cid, 30, object_id=stool["id"], start=0, preview=True),
        "sit_far": s.pose_sit(sid, cid, 30, object_id=table["id"], start=0, preview=True),
        "stand_standing": s.pose_stand(sid, cid, 0, 26, preview=True),
    }
    s.pose_sit(sid, cid, 30, object_id=stool["id"], start=0)                      # (for real: Bob sits on the stool)
    plans["stand_seated"] = s.pose_stand(sid, cid, 30, 56, preview=True)
    plans["walk_seated"] = s.walk(sid, cid, 30, None, [2, 1], pace="walk", preview=True)
    plans["arcArgs"] = {"a": [[0, 0], [2, 0], 0.8, 24], "b": [[1, -2], [-3, 4], 1.4, 10]}
    plans["arcs"] = {k: rig.jump_arc(*v) for k, v in plans["arcArgs"].items()}
    return plans


@unittest.skipUnless(NODE, "node is needed to run the browser modules")
class MotionUiTest(unittest.TestCase):
    def test_the_motion_tools_interface(self):
        with tempfile.TemporaryDirectory() as tmp:
            studio = server.build(Path(tmp) / "data", start_engine=False)
            try:
                plans = make_plans(studio)
            finally:
                studio.engine.stop()
        env = dict(os.environ, JS=str(ROOT / "web" / "js"), PLANS=json.dumps(plans))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", SCRIPT], env=env, capture_output=True, text=True,
                             timeout=120)
        self.assertEqual(run.returncode, 0, (run.stderr or run.stdout)[-3000:])
        self.assertEqual(run.stdout.strip(), "ok")


if __name__ == "__main__":
    unittest.main()
