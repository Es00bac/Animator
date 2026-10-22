"""The Rig & staging viewport's editor-view math (web/js/viewport-fly.js, viewport-camera.js): offline, run under node."""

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
const { cameraAt, cameraBasis, project } = await load('rig3d.js');
const M = await load('viewport-math.js');
const F = await load('viewport-fly.js');
const C = await load('viewport-camera.js');
const near = (a, b, eps = 1e-9, msg = '') => assert.ok(Math.abs(a - b) < eps, `${msg} ${a} vs ${b}`);
const nearV = (a, b, eps = 1e-9, msg = '') => a.forEach((x, i) => near(x, b[i], eps, `${msg}[${i}]`));
let seed = 7;
const rnd = (lo, hi) => { seed = (seed * 16807) % 2147483647; return lo + ((hi - lo) * seed) / 2147483647; };

// 1. The cone drawn in the editor views is the shot frame: its corners project onto the corners of the frame
// (docs/design.md "Staging camera projection": the vertical field of view describes the shot frame).
for (let i = 0; i < 40; i++) {
  const cam = { pos: [rnd(-8, 8), rnd(0.3, 5), rnd(-8, 8)], target: [rnd(-3, 3), rnd(0, 2), rnd(-3, 3)], fov: rnd(12, 85), roll: i % 3 ? 0 : rnd(-30, 30) };
  const aspect = [16 / 9, 1, 4 / 3, 2.39][i % 4], H = 1080, W = aspect * H, d = rnd(1, 20);
  const { at } = C.frameAt(cam, aspect);
  for (const [sx, sy] of [[-1, 1], [1, 1], [1, -1], [-1, -1], [0, 0], [0.5, -0.25]]) {
    const p = project(cam, at(d, sx, sy), W, H);
    near(p[0], W / 2 + (sx * W) / 2, 1e-6, 'x'); near(p[1], H / 2 - (sy * H) / 2, 1e-6, 'y'); near(p[2], d, 1e-6 * d, 'depth');
  }
}

// 2. Fly conventions. The camera is orbitCamera(o): `dist` from `target`, looking at it.
for (let i = 0; i < 30; i++) {
  const o = { target: [rnd(-3, 3), rnd(3, 5), rnd(-3, 3)], dist: rnd(2, 8), az: rnd(-180, 180), el: rnd(-10, 50) };   // the eye well above the floor
  const cam = M.orbitCamera(o, 40), b = cameraBasis(cam);
  nearV(F.eyePos(o), cam.pos, 1e-9, 'eyePos');
  nearV(F.lookDir(o), b.fwd, 1e-9, 'lookDir');
  // Looking around keeps the eye where it is; positive yaw turns toward the camera's right, positive pitch looks up.
  const turned = { ...o, target: o.target.slice() };
  F.lookAround(turned, 10, 0);
  nearV(F.eyePos(turned), cam.pos, 1e-9, 'eye after yaw');
  assert.ok(M.v3.dot(F.lookDir(turned), b.right) > 0, 'yaw right');
  const up = { ...o, target: o.target.slice() };
  F.lookAround(up, 0, 10);
  nearV(F.eyePos(up), cam.pos, 1e-9, 'eye after pitch');
  assert.ok(F.lookDir(up)[1] > F.lookDir(o)[1], 'pitch up');
  // Moving slides the eye along the camera's own axes and keeps the look direction.
  for (const [axis, dir] of [['fwd', b.fwd], ['right', b.right], ['up', [0, 1, 0]]]) {
    const m = { ...o, target: o.target.slice() };
    F.moveEye(m, { [axis]: 2 });
    nearV(M.v3.sub(F.eyePos(m), cam.pos), dir.map((c) => c * 2), 1e-9, axis);
    nearV(F.lookDir(m), b.fwd, 1e-9, 'look direction kept');
  }
  // Seating Orbit's pivot after flying changes nothing on screen: same eye, same direction.
  const flown = { ...o, target: o.target.slice() };
  F.lookAround(flown, 33, -12); F.moveEye(flown, { fwd: 1.5, right: -2 });
  const before = M.orbitCamera(flown, 40), s = F.seat(flown, [rnd(-3, 3), 1, rnd(-3, 3)]);
  const seated = M.orbitCamera({ ...flown, ...s }, 40);
  nearV(seated.pos, before.pos, 1e-9, 'seat keeps the eye');
  nearV(M.v3.norm(M.v3.sub(seated.target, seated.pos)), M.v3.norm(M.v3.sub(before.target, before.pos)), 1e-9, 'seat keeps the direction');
  assert.ok(s.dist >= 1.5 && s.dist <= 40);
}

// 3. The eye never goes under the floor.
{
  const o = { target: [0, 1, 0], dist: 5, az: 20, el: 30 };
  F.moveEye(o, { up: -50 }); assert.ok(F.eyePos(o)[1] >= F.EYE_MIN - 1e-9, 'floor');
  F.lookAround(o, 0, -80); assert.ok(F.eyePos(o)[1] >= F.EYE_MIN - 1e-9, 'floor after looking');
  // Looking is stopped short of straight up or down, where rig3d.cameraBasis would switch its up vector and the picture flip.
  for (const dp of [500, -500]) {
    const p = { target: [0, 3, 0], dist: 5, az: 10, el: 20 };
    F.lookAround(p, 0, dp);
    assert.ok(Math.abs(F.lookDir(p)[1]) < 0.999, `pitch limit: ${p.el}`);
  }
}

// 4. Keys: an eased start, Shift faster, a diagonal no faster than straight, and a stop on release.
{
  const travel = (codes, fast, seconds = 1) => {
    const o = { target: [0, 1.5, 0], dist: 6, az: 0, el: 0 }, k = F.createFlyKeys(), start = F.eyePos(o);
    codes.forEach((c) => k.press(c)); k.setFast(fast);
    for (let t = 0; t < seconds; t += 1 / 60) k.step(o, 1 / 60);
    return M.v3.len(M.v3.sub(F.eyePos(o), start));
  };
  const w = travel(['KeyW'], false), shift = travel(['KeyW'], true), diag = travel(['KeyW', 'KeyD'], false);
  assert.ok(w > 0.85 * F.FLY_SPEED && w < F.FLY_SPEED, `W moves about ${F.FLY_SPEED} m in a second: ${w}`);
  near(shift / w, F.FLY_FAST, 0.05, 'Shift');
  near(diag / w, 1, 0.05, 'diagonal');
  assert.ok(F.isFlyKey('KeyQ') && F.isFlyKey('KeyE') && !F.isFlyKey('KeyX'));
  const o = { target: [0, 1.5, 0], dist: 6, az: 0, el: 0 }, k = F.createFlyKeys();
  k.press('KeyW'); for (let i = 0; i < 30; i++) k.step(o, 1 / 60);
  k.release('KeyW');
  let ticks = 0; while (k.step(o, 1 / 60) && ticks < 600) ticks++;
  assert.ok(ticks > 0 && ticks < 120, `coasts to a stop (${ticks} frames)`);
  k.press('KeyW'); k.step(o, 1 / 60); k.clear(); assert.equal(k.step(o, 1 / 60), false);
}

// 5. The shot camera as a list of cameras, its path and the floor it covers.
{
  const shot = { duration: 73, cast: [], camera3d: { keys: [
    { f: 0, pos: [0, 1.4, 6], target: [0, 1, 0], fov: 35, ease: 'linear' },
    { f: 40, pos: [4, 2, 4], target: [0, 1, 0], fov: 50, ease: 'linear' }] } };
  const cams = C.shotCameras(shot);
  assert.equal(cams.length, 1); assert.equal(C.liveCamera(cams), cams[0]); assert.ok(cams[0].live);
  assert.deepEqual(cams[0].at(20), cameraAt(shot, 20));
  const pts = C.sampleCamera(cams[0], shot.duration), fs = pts.map((p) => p.f);
  assert.deepEqual(fs, [...fs].sort((a, b) => a - b)); assert.equal(new Set(fs).size, fs.length);
  assert.ok(fs.includes(0) && fs.includes(40) && fs.includes(72));
  nearV(pts.find((p) => p.f === 40).pos, [4, 2, 4]);
  const long = C.sampleCamera(cams[0], 5000); assert.ok(long.length < 200, `bounded samples: ${long.length}`);
  const cam = cams[0].at(0), poly = C.floorFootprint(cam, 16 / 9, 6);
  assert.ok(poly && poly.length >= 3 && poly.every((p) => p[1] === 0));
  const b = cameraBasis(cam), th = Math.tan((cam.fov * Math.PI) / 360);
  for (const p of poly) {   // every corner of the footprint is inside the cone and within the far distance
    const d = M.v3.sub(p, cam.pos), x = M.v3.dot(d, b.right), y = M.v3.dot(d, b.up), z = M.v3.dot(d, b.fwd);
    assert.ok(z > 0 && z <= 6 + 1e-9 && Math.abs(x) <= z * th * (16 / 9) + 1e-9 && Math.abs(y) <= z * th + 1e-9, 'inside the cone');
  }
  assert.equal(C.floorFootprint({ pos: [0, 2, 5], target: [0, 8, 0], fov: 30 }, 16 / 9, 10), null, 'looking up sees no floor');
  near(C.coneDepth({ pos: [0, 0, 0], target: [0, 0, -10] }), 10); near(C.coneDepth({ pos: [0, 0, 0], target: [0, 0, -1] }), 3); near(C.coneDepth({ pos: [0, 0, 0], target: [0, 0, -99] }), 24);
}

// 6. "Set camera from view": a key made from the editor camera, evaluated by the studio's rule, gives that camera back.
{
  const o = { target: [1, 1.2, -2], dist: 7, az: 41, el: 17 }, cam = M.orbitCamera(o, 40);
  const shot = { camera3d: { keys: [{ f: 0, pos: cam.pos, target: cam.target, fov: 35, roll: 0 }] } };
  const got = cameraAt(shot, 0);
  nearV(got.pos, cam.pos); nearV(got.target, cam.target);
  nearV(cameraBasis(got).fwd, F.lookDir(o), 1e-9); nearV(cameraBasis(got).right, cameraBasis(cam).right);
}
console.log('ok');
"""


@unittest.skipUnless(NODE, "node is needed to run the browser modules")
class ViewportMathTest(unittest.TestCase):
    def test_editor_views_and_camera_frustum(self):
        env = dict(os.environ, JS=str(ROOT / "web" / "js"))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", SCRIPT], env=env, capture_output=True,
                             text=True, timeout=60)
        self.assertEqual(run.returncode, 0, (run.stderr or run.stdout)[-1500:])
        self.assertEqual(run.stdout.strip(), "ok")


if __name__ == "__main__":
    unittest.main()
