// Moving the editor view (never the shot camera). One editor camera serves both Orbit and Fly: S.orbit = {target, dist, az, el},
// the camera sits `dist` meters from `target` looking at it (viewport-math orbitCamera). Orbit turns it about the target.
// Fly turns it about itself (lookAround) and slides it along its own axes (keys, wheel, drag), carrying the target along, so in
// Fly the target is simply "the point `dist` ahead". Both modes keep the same four numbers, which is why switching between them
// never moves the picture.
import { clamp, rad, v3 } from './viewport-math.js';

export const LOOK_DEG_PER_PX = 0.25;   // right-drag / alt-drag turns the view this far per pixel
export const FLY_SPEED = 2.5;          // meters per second at scene scale 1 (a jog)
export const FLY_FAST = 3.5;           // Shift multiplies the speed by this
export const EYE_MIN = 0.05;           // the editor eye stays this far above the floor
const PITCH_MAX = 85;                  // never near straight up or down: rig3d.cameraBasis changes its up vector past 87.4 degrees

// The direction the camera looks along, and where its eye is.
export function lookDir(o) {
  const a = rad(o.az), e = rad(o.el);
  return [-Math.cos(e) * Math.sin(a), -Math.sin(e), -Math.cos(e) * Math.cos(a)];
}
export const eyePos = (o) => v3.sub(o.target, v3.mul(lookDir(o), o.dist));

// Lift the target with the eye when a move would take the eye below the floor.
function keepAboveFloor(o) {
  const y = eyePos(o)[1];
  if (y < EYE_MIN) o.target = [o.target[0], o.target[1] + EYE_MIN - y, o.target[2]];
}

// Turn about the camera: the eye stays where it is and the target swings. dyaw > 0 turns right, dpitch > 0 looks up (degrees).
export function lookAround(o, dyaw, dpitch) {
  const eye = eyePos(o);
  o.az -= dyaw;
  o.el = clamp(o.el - dpitch, -PITCH_MAX, PITCH_MAX);
  o.target = v3.add(eye, v3.mul(lookDir(o), o.dist));
  keepAboveFloor(o);
}

// Slide the camera, in meters: forward along where it looks, right level with the floor, up along the world's up.
export function moveEye(o, { fwd = 0, right = 0, up = 0 }) {
  const f = lookDir(o), a = rad(o.az);
  o.target = v3.add(o.target, [f[0] * fwd + Math.cos(a) * right, f[1] * fwd + up, f[2] * fwd - Math.sin(a) * right]);
  keepAboveFloor(o);
}
export const dolly = (o, meters) => moveEye(o, { fwd: meters });

// Drag the scene sideways: the camera slides along its own right and up axes, as if the point `dist` away (the scene's depth, not
// the pivot's) were held under the cursor. dx, dy in pixels of a view H pixels tall.
export function slide(o, fov, H, dx, dy, dist) {
  const f = lookDir(o), right = v3.norm([-f[2], 0, f[0]]), up = v3.cross(right, f);
  const k = (2 * dist * Math.tan(rad(fov) / 2)) / H;
  o.target = v3.add(o.target, v3.add(v3.mul(right, -dx * k), v3.mul(up, dy * k)));
  keepAboveFloor(o);
}

// The pivot Orbit should turn about after flying: on the view ray, at the depth of `center` (the middle of the staged scene) when
// that is ahead of the camera, else `dist` ahead. The eye does not move, so the picture does not either.
export function seat(o, center) {
  const eye = eyePos(o), f = lookDir(o);
  let t = o.dist;
  if (center) { const along = v3.dot(v3.sub(center, eye), f); if (along > 0.5) t = along; }
  t = clamp(t, 1.5, 40);
  return { target: v3.add(eye, v3.mul(f, t)), dist: t };
}

// Wheel notch -> meters of dolly. A step is a fraction of `focus`, the distance to the middle of the scene, so a far view moves fast
// and a close one slowly; Shift triples it. Scrolling up moves forward.
export function wheelMeters(e, focus) {
  const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 400 : 1;
  return -e.deltaY * unit * 0.0012 * clamp(focus, 1.5, 40) * (e.shiftKey ? 3 : 1);
}

// WASD + Q/E. Physical key positions (KeyboardEvent.code), so other layouts keep the same hand shape.
const AXES = { KeyW: ['fwd', 1], KeyS: ['fwd', -1], KeyD: ['right', 1], KeyA: ['right', -1], KeyE: ['up', 1], KeyQ: ['up', -1] };
export const isFlyKey = (code) => code in AXES;

export function createFlyKeys() {
  const down = new Set();
  const vel = { fwd: 0, right: 0, up: 0 };
  let fast = false;
  return {
    press(code) { if (isFlyKey(code)) down.add(code); },
    release(code) { down.delete(code); },
    setFast(on) { fast = !!on; },
    clear() { down.clear(); vel.fwd = vel.right = vel.up = 0; },
    get held() { return down.size > 0; },
    // Advance by dt seconds: ease the speed toward what the held keys ask for and move the camera. `scale` stretches the speed for
    // big scenes. True while the camera is still moving or a key is held (the caller keeps its loop running).
    step(o, dt, scale = 1) {
      const want = { fwd: 0, right: 0, up: 0 };
      for (const c of down) { const [axis, s] = AXES[c]; want[axis] += s; }
      const n = Math.hypot(want.fwd, want.right, want.up);
      const top = (FLY_SPEED * scale * (fast ? FLY_FAST : 1)) / Math.max(1, n);   // a diagonal is no faster
      const k = 1 - Math.exp(-dt * 12);
      let moving = false;
      for (const a of ['fwd', 'right', 'up']) {
        vel[a] += (want[a] * top - vel[a]) * k;
        if (!want[a] && Math.abs(vel[a]) < 0.02) vel[a] = 0;
        if (vel[a]) moving = true;
      }
      if (moving) moveEye(o, { fwd: vel.fwd * dt, right: vel.right * dt, up: vel.up * dt });
      return moving || down.size > 0;
    },
  };
}
