// Browser port of animator/rig.py and animator/timing.py. Keep the math identical to Python
// (docs/design.md): the pose guide the model sees and the mannequin the person sees must agree.

let RIG = null;
export async function loadRig(api) {
  if (!RIG) RIG = await api.get('/api/rig');
  return RIG;
}
export const rigDef = () => RIG;

// Timing ----------------------------------------------------------------------------------------
export function ease(name, t) {
  t = Math.min(1, Math.max(0, t));
  if (name === 'hold') return 0;
  if (name === 'ease_in') return t * t;
  if (name === 'ease_out') return 1 - (1 - t) * (1 - t);
  if (name === 'ease_in_out' || name === 'smooth') return t * t * (3 - 2 * t);
  return t;
}

export function lerp(a, b, t) {
  if (typeof a === 'number' && typeof b === 'number') return a + (b - a) * t;
  if (Array.isArray(a) && Array.isArray(b)) return a.map((x, i) => lerp(x, b[i], t));
  if (a && b && typeof a === 'object' && typeof b === 'object') {
    const out = {};
    for (const k of new Set([...Object.keys(a), ...Object.keys(b)])) {
      out[k] = k in a && k in b ? lerp(a[k], b[k], t) : (k in a ? a[k] : b[k]);
    }
    return out;
  }
  return t < 1 ? a : b;
}

// Returns [k0, k1, easedT]; k1 is null outside the keyed range.
export function segment(keys, f) {
  if (!keys || !keys.length) return [null, null, 0];
  let i = -1;
  for (let j = 0; j < keys.length; j++) if (keys[j].f <= f) i = j; else break;
  if (i < 0) return [keys[0], null, 0];
  if (i >= keys.length - 1) return [keys[keys.length - 1], null, 0];
  const k0 = keys[i], k1 = keys[i + 1];
  const span = k1.f - k0.f;
  const t = span ? (f - k0.f) / span : 1;
  return [k0, k1, ease(k0.ease || 'linear', t)];
}

export function track(keys, f, dflt = null, field = 'v') {
  const [k0, k1, t] = segment(keys, f);
  if (!k0) return dflt;
  if (!k1) return k0[field];
  return lerp(k0[field], k1[field], t);
}

export function keyed(keys, f, fields, defaults) {
  const [k0, k1, t] = segment(keys, f);
  const out = { ...defaults };
  if (!k0) return out;
  for (const name of fields) {
    const a = k0[name] ?? defaults[name];
    const b = k1 ? (k1[name] ?? a) : a;
    out[name] = k1 ? lerp(a, b, t) : a;
  }
  return out;
}

// Exposure: frame of the drawing shown at f (x-sheet hold), honoring a cycle.
export function exposure(frames, f, cycle) {
  for (const c of Array.isArray(cycle) ? cycle : cycle ? [cycle] : []) {   // a list: the first cycle that applies
    if (!(c.end > c.start)) continue;
    const until = c.until || Infinity, p = c.end - c.start;
    const back = c.from != null && f >= c.from && f < c.start;   // `from`: also before the cycle
    const lo = Math.max(c.end, c.after ?? c.end);                  // `after`: repeat only from there
    if ((f >= lo && f < until) || back) { f = c.start + ((((f - c.start) % p) + p) % p); break; }
  }
  let best = null;
  for (const x of frames) if (x <= f) best = x; else break;
  return best;
}

// Rig -------------------------------------------------------------------------------------------
const DOWN = new Set(['shoulder', 'elbow', 'wrist', 'hip']);
function signs(name) {
  const side = name.startsWith('l_') || name.startsWith('r_') ? name.slice(0, 2) : '';
  const part = side ? name.slice(2) : name;
  const sx = DOWN.has(part) ? -1 : 1;
  if (side === 'r_') return [sx, -1, -1];
  if (side === 'l_') return [sx, 1, 1];
  return [sx, 1, -1];
}

const rad = (d) => (d * Math.PI) / 180;
export const mul = (a, b) => a.map((row, i) => [0, 1, 2].map((j) => a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j]));
export const apply = (m, v) => [0, 1, 2].map((i) => m[i][0] * v[0] + m[i][1] * v[1] + m[i][2] * v[2]);
export const rotX = (d) => { const c = Math.cos(rad(d)), s = Math.sin(rad(d)); return [[1, 0, 0], [0, c, -s], [0, s, c]]; };
export const rotY = (d) => { const c = Math.cos(rad(d)), s = Math.sin(rad(d)); return [[c, 0, s], [0, 1, 0], [-s, 0, c]]; };
export const rotZ = (d) => { const c = Math.cos(rad(d)), s = Math.sin(rad(d)); return [[c, -s, 0], [s, c, 0], [0, 0, 1]]; };
const I3 = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];

export function localRotation(name, xyz) {
  const [sx, sy, sz] = signs(name);
  const [x, y, z] = xyz || [0, 0, 0];
  return mul(mul(rotY(sy * y), rotX(sx * x)), rotZ(sz * z));
}

export function blankPose() { return { root: { pos: [0, 0, 0], yaw: 0 }, joints: {}, expression: '' }; }

export function evaluatePose(keys, f) {
  if (!keys || !keys.length) return blankPose();
  const [k0, k1, t] = segment(keys, f);
  const r0 = k0.root || blankPose().root;
  if (!k1) return { root: r0, joints: k0.joints || {}, expression: k0.expression || '' };
  const r1 = k1.root || blankPose().root;
  const j0 = k0.joints || {}, j1 = k1.joints || {};
  const joints = {};
  for (const n of new Set([...Object.keys(j0), ...Object.keys(j1)])) joints[n] = lerp(j0[n] || [0, 0, 0], j1[n] || [0, 0, 0], t);
  return {
    root: {
      pos: lerp(r0.pos || [0, 0, 0], r1.pos || [0, 0, 0], t), yaw: lerp(r0.yaw || 0, r1.yaw || 0, t),
      pitch: lerp(r0.pitch || 0, r1.pitch || 0, t), roll: lerp(r0.roll || 0, r1.roll || 0, t),
    },
    joints,
    expression: t < 0.5 ? (k0.expression || '') : (k1.expression || ''),
    // Finger curls interpolate like joints (animator/rig.py evaluate); the guide draws them, the viewport keeps them.
    ...((k0.hands || k1.hands) ? { hands: Object.fromEntries(['l', 'r'].filter((sd) => (k0.hands || {})[sd] || (k1.hands || {})[sd]).map((sd) => {
      const a = (k0.hands || {})[sd] || (k1.hands || {})[sd], b = (k1.hands || {})[sd] || a;
      return [sd, { curl: (a.curl || []).map((c, i) => c + ((b.curl || [])[i] - c) * t), spread: (a.spread ?? 0) + ((b.spread ?? 0) - (a.spread ?? 0)) * t }];
    })) } : {}),
  };
}

// Human range of motion (rig.limits from /api/rig, the LIMITS table of animator/rig.py): every pose is clamped to it
// unless the body says limits: false.
export function limit(rig, name, xyz) {
  const part = name.startsWith('l_') || name.startsWith('r_') ? name.slice(2) : name;
  const lim = rig.limits?.[part];
  const v = [0, 1, 2].map((i) => (xyz || [])[i] || 0);
  return lim ? v.map((a, i) => Math.min(lim[i][1], Math.max(lim[i][0], a))) : v;
}

// Per-character skeleton (docs/design.md "Character proportions"): the same steps as animator/rig.py body_shape, from
// the tables /api/rig serves (joint length/girth keys, body_presets, stand_top). The human default is bit-identical.
const ONES = [1, 1, 1, 1];
const partName = (n) => (n.startsWith('l_') || n.startsWith('r_') ? n.slice(2) : n);
const girthValue = (v) => (Array.isArray(v) ? [0, 1, 2, 3].map((i) => +(v[i] ?? v[v.length - 1])) : [+v, +v, +v, +v]);
const jointMap = (rig) => rig._byName || (rig._byName = Object.fromEntries(rig.joints.map((j) => [j.name, j])));

export function offsetScale(rig, name, shape) {
  const keys = jointMap(rig)[name]?.length;
  return keys ? keys.map((k) => (k ? shape.length[k] : 1)) : [1, 1, 1];
}

// Girth multipliers (at the parent end, at the joint end) of the bone named by its child joint.
export function girthEnds(rig, name, shape) {
  const g = jointMap(rig)[name]?.girth;
  if (g == null) return [1, 1];
  if (typeof g === 'string') return [shape.girth[g], shape.girth[g]];
  return [shape.girth.torso[g[0]], shape.girth.torso[g[1]]];
}
export const girthOf = (rig, name, shape) => { const [a, b] = girthEnds(rig, name, shape); return (a + b) / 2; };

// Lowest point of the leg bones below the pelvis at rest (units of h): the pelvis puts it at rig.rest_lowest.
function legLow(rig, shape) {
  const byName = jointMap(rig), y = { pelvis: 0 };
  let low = Infinity;
  for (const name of ['l_hip', 'l_knee', 'l_ankle', 'l_toe']) {
    const j = byName[name];
    y[name] = y[j.parent] + j.offset[1] * offsetScale(rig, name, shape)[1];
    if (name !== 'l_hip') low = Math.min(low, Math.min(y[j.parent], y[name]) - j.radius * girthOf(rig, name, shape));
  }
  return low;
}

function restTop(rig, shape) {
  const byName = jointMap(rig);
  let y = shape.pelvis, name = 'head';
  while (name !== 'pelvis') {
    const j = byName[name];
    y += j.offset[1] * offsetScale(rig, name, shape)[1];
    name = j.parent;
  }
  const gy = shape.head[1];
  return y + rig.head.center[1] + (gy - 1) * rig.head.radii[1] + rig.head.radii[1] * gy;
}

// {h, build, head_scale, length, girth: {torso: [4 levels], arm, leg, foot, depth}, head: [x, y, z], pelvis, default}.
// depth (front-to-back torso) and ears only shape the guide mannequin (guide_mesh.py), not the interface diamonds.
export function bodyShape(rig, body) {
  body = body || {};
  const preset = (rig.body_presets || {})[body.preset || ''] || {};
  const length = Object.fromEntries((rig.body_keys?.proportions || []).map((k) => [k, 1]));
  const girth = { torso: ONES, arm: 1, leg: 1, foot: null, depth: 1 };
  let head = [1, 1, 1];
  for (const src of [preset, body]) {
    for (const [k, v] of Object.entries(src.proportions || {})) if (k in length) length[k] = +v;
    for (const [k, v] of Object.entries(src.girth || {})) {
      if (k === 'torso') girth.torso = girthValue(v);
      else if (k === 'head_radii') head = [0, 1, 2].map((i) => +(v[i] ?? 1));
      else if (k in girth) girth[k] = +(Array.isArray(v) ? v[0] : v);
    }
  }
  if (girth.foot == null) girth.foot = girth.leg;
  const h = +(body.height_m ?? 1.7);
  const isDefault = Object.values(length).every((v) => v === 1) && girth.torso.every((v) => v === 1)
    && head.every((v) => v === 1) && girth.arm === 1 && girth.leg === 1 && girth.foot === 1 && girth.depth === 1;
  const out = { h, build: +(body.build ?? 1), head_scale: +(body.head_scale ?? 1), length, girth, head, pelvis: rig.pelvis_height, default: isDefault };
  if (!isDefault) {
    out.pelvis = rig.rest_lowest - legLow(rig, out);
    out.h = h * rig.stand_top / restTop(rig, out);
  }
  return out;
}

// The head ellipsoid in the head joint's frame: [center, radii] in meters (animator/rig.py head_local).
export function headLocal(rig, shape) {
  const { h, head_scale: hs, head: g } = shape;
  const lift = (hs * g[1] - 1) * rig.head.radii[1] * h;
  return [[rig.head.center[0] * h, rig.head.center[1] * h + lift, rig.head.center[2] * h], rig.head.radii.map((r, i) => r * h * hs * g[i])];
}

export function solve(rig, pose, body = {}) {
  const shape = bodyShape(rig, body);
  const { h, build } = shape;
  const root = pose.root || {};
  const rpos = root.pos || [0, 0, 0];
  let joints = pose.joints || {};
  if ((body || {}).limits !== false) joints = Object.fromEntries(Object.entries(joints).map(([n, v]) => [n, limit(rig, n, v)]));
  const posable = new Set(rig.posable);
  const out = {};
  for (const { name, parent, offset } of rig.joints) {
    const local = posable.has(name) ? localRotation(name, joints[name]) : I3;
    const [sx, sy, sz] = offsetScale(rig, name, shape);   // multiplied last: x * 1 === x keeps the human bit-identical
    const off = [offset[0] * h * build * sx, offset[1] * h * sy, offset[2] * h * sz];
    if (!parent) {
      // Whole-body orientation: yaw (facing), then pitch (+ = forward, 360 = a front flip) and roll (+ = tipping toward
      // the character's own left), all about the pelvis (same as animator/rig.py solve).
      const base = mul(mul(rotY(root.yaw || 0), rotX(root.pitch || 0)), rotZ(-(root.roll || 0)));
      out[name] = { pos: [rpos[0], rpos[1] + shape.pelvis * h, rpos[2]], rot: mul(base, local) };
      continue;
    }
    const p = out[parent];
    const d = apply(p.rot, off);
    out[name] = { pos: [p.pos[0] + d[0], p.pos[1] + d[1], p.pos[2] + d[2]], rot: mul(p.rot, local) };
  }
  return out;
}

export const sideOf = (n) => (n.startsWith('l_') ? 'left' : n.startsWith('r_') ? 'right' : 'center');

export function bones(rig, world, body = {}) {
  const shape = bodyShape(rig, body);
  const { h, build } = shape;
  const out = [];
  for (const { name, parent, radius } of rig.joints) {
    if (!parent || radius <= 0) continue;
    const g = girthOf(rig, name, shape);
    out.push({ kind: 'bone', joint: name, a: world[parent].pos, b: world[name].pos, rot: world[parent].rot, radius: radius * h * build * g, side: sideOf(name), ...(shape.default ? {} : { girth: g }) });
  }
  const head = world.head;
  const [centerLocal, radii] = headLocal(rig, shape);
  const c = apply(head.rot, centerLocal);
  out.push({
    kind: 'head', joint: 'head', center: head.pos.map((v, i) => v + c[i]), rot: head.rot,
    radii, side: 'center',
    facing: apply(head.rot, [0, 0, 1]), up: apply(head.rot, [0, 1, 0]),
  });
  return out;
}

// Staging camera ----------------------------------------------------------------------------------
export const CAMERA_DEFAULT = { pos: [0, 1.4, 6], target: [0, 1, 0], fov: 35 };

// World position of a cast member's joint at frame f plus an offset ({cast_id, joint, offset}). Needs loadRig().
function jointWorld(shot, rel, f) {
  const member = (shot.cast || []).find((c) => c.id === rel.cast_id);
  if (!member || !RIG) return null;
  const w = solve(RIG, evaluatePose(member.keys, f), member.body);
  const p = (w[rel.joint || 'chest'] || w.chest).pos, o = rel.offset || [0, 0, 0];
  return [p[0] + o[0], p[1] + o[1], p[2] + o[2]];
}

// A camera key's values at frame f: look_at aims it at a joint, follow carries it along (chase camera).
function cameraKeyAt(shot, key, f) {
  const out = { pos: [...(key.pos || CAMERA_DEFAULT.pos)], target: [...(key.target || CAMERA_DEFAULT.target)], fov: key.fov ?? CAMERA_DEFAULT.fov, roll: key.roll ?? 0 };
  if (key.follow) { const p = jointWorld(shot, key.follow, f); if (p) out.pos = p; }
  if (key.look_at) { const p = jointWorld(shot, key.look_at, f); if (p) out.target = p; }
  return out;
}

// The staging camera at frame f: {pos, target, fov, roll} (same rules as animator/rig.py camera_at).
export function cameraAt(shot, f) {
  const keys = shot?.camera3d?.keys || [];
  if (!keys.length) return { ...CAMERA_DEFAULT, roll: 0 };
  const [k0, k1, t] = segment(keys, f);
  const a = cameraKeyAt(shot, k0, f);
  return k1 ? lerp(a, cameraKeyAt(shot, k1, f), t) : a;
}

const norm = (v) => { const n = Math.hypot(...v) || 1; return v.map((c) => c / n); };
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];

export function cameraBasis(cam) {
  const fwd = norm(cam.target.map((t, i) => t - cam.pos[i]));
  const up0 = Math.abs(fwd[1]) < 0.999 ? [0, 1, 0] : [0, 0, -1];
  let right = norm(cross(fwd, up0));
  let up = cross(right, fwd);
  const roll = rad(cam.roll || 0);
  if (roll) {
    const c = Math.cos(roll), s = Math.sin(roll);
    [right, up] = [right.map((v, i) => v * c + up[i] * s), up.map((v, i) => v * c - right[i] * s)];
  }
  return { right, up, fwd };
}

// World point -> [screenX, screenY, depth] or null when behind the camera.
export function project(cam, p, W, H, basis = cameraBasis(cam)) {
  const d = [p[0] - cam.pos[0], p[1] - cam.pos[1], p[2] - cam.pos[2]];
  const x = d[0] * basis.right[0] + d[1] * basis.right[1] + d[2] * basis.right[2];
  const y = d[0] * basis.up[0] + d[1] * basis.up[1] + d[2] * basis.up[2];
  const z = d[0] * basis.fwd[0] + d[1] * basis.fwd[1] + d[2] * basis.fwd[2];
  if (z <= 1e-4) return null;
  const focal = (H / 2) / Math.tan(rad(cam.fov ?? 35) / 2);
  return [W / 2 + (x / z) * focal, H / 2 - (y / z) * focal, z];
}

export const focalPx = (cam, H) => (H / 2) / Math.tan(rad(cam.fov ?? 35) / 2);

// Face parts (docs/design.md "Face layers"): the eyes (with the brows) and the mouth are small flat patches of the head drawing,
// glued to the head drawing that shows (compositor-plate.js faceGlue); the 2D similarity from one face frame to another is the
// step that takes a part to the face of a new head drawing. The same steps as animator/rig.py face_geometry / face_view / face_similarity; the constants come from /api/rig
// (rig.face), so there is one copy of them.
// AGENT-CONTRACT: change this and rig.py together (tests/test_face_layers.py runs both under node).
export const isFacePart = (part) => part === 'eyes' || part === 'mouth';   // (rig.face.parts)
export function faceGeometry(rig, world, body, part) {
  const [c, r] = headLocal(rig, bodyShape(rig, body)), R = world.head.rot, hp = world.head.pos;
  const [x0, y0, x1, y1] = rig.face.spec[part];
  const ax = (x0 + x1) / 2, ay = (y0 + y1) / 2, az = Math.sqrt(Math.max(0.05, 1 - ax * ax - ay * ay));
  const at = (x, y, z) => { const d = apply(R, [c[0] + r[0] * x, c[1] + r[1] * y, c[2] + r[2] * z]); return [hp[0] + d[0], hp[1] + d[1], hp[2] + d[2]]; };
  return { anchor: at(ax, ay, az), corners: [at(x0, y0, az), at(x1, y0, az), at(x1, y1, az), at(x0, y1, az)],
    up: [R[0][1], R[1][1], R[2][1]], facing: [R[0][2], R[1][2], R[2][2]], center: at(0, 0, 0) };
}
const turnAngle = (a) => { const t = 2 * Math.PI; return ((((a + Math.PI) % t) + t) % t) - Math.PI; };   // -pi <= a < pi

// A face part as the camera sees it: {frame: [x, y, ppm, theta], yaw, pitch, seen, box} or null when its anchor is behind the camera.
export function faceView(rig, cam, world, body, part, W, H) {
  const g = faceGeometry(rig, world, body, part), F = rig.face;
  const pa = project(cam, g.anchor, W, H);
  if (!pa) return null;
  const ppm = focalPx(cam, H) / Math.max(pa[2], 1e-4);
  const pt = project(cam, g.anchor.map((v, i) => v + F.up * g.up[i]), W, H);
  let theta = 0;
  if (pt && Math.hypot(pt[0] - pa[0], pt[1] - pa[1]) > F.roll_min * F.up * ppm) theta = turnAngle(Math.atan2(pt[1] - pa[1], pt[0] - pa[0]) + Math.PI / 2);
  const { right, up, fwd } = cameraBasis({ pos: cam.pos, target: g.center, roll: cam.roll || 0 });
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const x = dot(g.facing, right), y = dot(g.facing, up), z = dot(g.facing, fwd);
  const pts = g.corners.map((c) => project(cam, c, W, H));
  const box = pts.some((p) => !p) ? null : [Math.min(...pts.map((p) => p[0])), Math.min(...pts.map((p) => p[1])), Math.max(...pts.map((p) => p[0])), Math.max(...pts.map((p) => p[1]))];
  return { frame: [pa[0], pa[1], ppm, theta], yaw: deg(Math.atan2(x, -z)), pitch: deg(Math.atan2(y, Math.hypot(x, z))), seen: -z, box };
}
export function faceAt(rig, shot, member, part, f, W, H) {
  const world = solve(rig, evaluatePose(member.keys || [], f), member.body || {});
  return faceView(rig, cameraAt(shot, f), world, member.body || {}, part, W, H);
}
// Whether two attitudes ({yaw, pitch} degrees) differ by more than a flat part can be carried over (rig.face_turned).
export const faceTurned = (rig, a, b) => Math.abs((((a.yaw - b.yaw + 180) % 360) + 360) % 360 - 180) > rig.face.yaw || Math.abs(a.pitch - b.pitch) > rig.face.pitch;
// The similarity (a canvas affine [a, b, c, d, e, f]) that takes a part drawn at face frame `a` onto face frame `b`
// (rig.face_similarity): T(b.xy) . R(theta_b - theta_a) . S(ppm_b / ppm_a, within 1/4 and 4) . T(-a.xy).
export function faceSimilarity(a, b) {
  const [x0, y0, p0, t0] = a, [x1, y1, p1, t1] = b;
  const k = Math.min(4, Math.max(0.25, p1 / p0)), th = turnAngle(t1 - t0);
  const c = Math.cos(th) * k, s = Math.sin(th) * k;
  return [c, s, -s, c, x1 - (c * x0 - s * y0), y1 - (s * x0 + c * y0)];
}

// Layout blocks that move --------------------------------------------------------------------------------------
// The same steps as animator/rig.py (docs/design.md "Props that move"): a block with `keys` ({f, pos, rot [x, y, z] degrees, ease})
// and/or `holds` ({cast_id, joint, from, to, offset, rot}: it follows that joint of that character from frame `from` to `to`) is
// somewhere at every frame, and objectAt says where. Needs loadRig() (a held block follows a joint).
// AGENT-CONTRACT: change this and rig.py's object_at together (tests/test_props.py runs both under node).
export const eulerMatrix = (rot) => { const [x, y, z] = [0, 1, 2].map((i) => (rot || [])[i] || 0); return mul(mul(rotY(y), rotX(x)), rotZ(z)); };
const deg = (r) => (r * 180) / Math.PI;
export function matrixEuler(m) {
  const s = Math.max(-1, Math.min(1, -m[1][2]));
  if (Math.abs(s) > 0.9999999) return [Math.sign(s) * 90, deg(Math.atan2(-m[2][0], m[0][0])), 0];
  return [deg(Math.asin(s)), deg(Math.atan2(m[0][2], m[2][2])), deg(Math.atan2(m[1][0], m[1][1]))];
}
export const isAnimated = (ob) => !!((ob.keys && ob.keys.length) || (ob.holds && ob.holds.length));
// The rotation a block is drawn with: its `rot` when it has one (a block from objectAt), else its rot_y.
export const blockMatrix = (ob) => (ob.rot ? eulerMatrix(ob.rot) : rotY(ob.rot_y || 0));

function heldPose(shot, hold, f) {
  const member = (shot.cast || []).find((c) => c.id === hold.cast_id);
  if (!member || !RIG || !RIG.joints.some((j) => j.name === hold.joint)) return null;
  const j = solve(RIG, evaluatePose(member.keys || [], f), member.body)[hold.joint];
  const d = apply(j.rot, hold.offset || [0, 0, 0]);
  return [[j.pos[0] + d[0], j.pos[1] + d[1], j.pos[2] + d[2]], matrixEuler(mul(j.rot, eulerMatrix(hold.rot)))];
}

// An angle difference turned into -180 <= d < 180: the short way round (rig.py _short).
const shortTurn = (d) => d - 360 * Math.floor((d + 180) / 360);

function keyRot(k, base) {
  if (k.rot) return [0, 1, 2].map((i) => +(k.rot[i] || 0));
  if (k.rot_y != null) return [0, +k.rot_y, 0];
  return [...base];
}

// A block that no hold has: its keys, one more key where each hold lets go (the pose in its `land` when it has one, else where
// the hand is), no motion towards where a hold takes it.
function freePose(shot, ob, f) {
  const basePos = [...(ob.pos || [0, 0, 0])], baseRot = [0, +(ob.rot_y || 0), 0];
  const holds = (ob.holds || []).filter((h) => heldPose(shot, h, h.from));
  const covered = (kf) => holds.some((h) => h.from <= kf && (h.to == null || kf <= h.to));
  const entries = [];   // kind 0: where a hold takes the block, 1: a key, 2: where a hold let go
  for (const k of ob.keys || []) {
    if (!covered(k.f)) entries.push({ f: k.f, pos: [...(k.pos || basePos)], rot: keyRot(k, baseRot), ease: k.ease || 'linear', kind: 1 });
  }
  for (const h of holds) {
    entries.push({ f: h.from, kind: 0 });
    if (h.to != null) {
      const [pos, rot] = h.land ? [h.land.pos.map(Number), h.land.rot.map(Number)] : heldPose(shot, h, h.to);
      entries.push({ f: h.to, pos, rot, ease: 'linear', kind: 2 });
    }
  }
  if (!entries.length) return [basePos, baseRot];
  entries.sort((a, b) => (a.f - b.f) || (a.kind - b.kind));
  if (entries[0].kind !== 1) entries.unshift({ f: -Infinity, pos: basePos, rot: baseRot, ease: 'linear', kind: 2 });
  let i = -1;
  entries.forEach((e, n) => { if (e.f <= f) i = n; });
  if (i < 0) return [[...entries[0].pos], [...entries[0].rot]];
  while (entries[i].kind === 0 && i > 0) i--;
  const a = entries[i], b = i + 1 < entries.length ? entries[i + 1] : null;
  if (!b || b.kind === 0 || a.f === -Infinity) return [[...a.pos], [...a.rot]];
  const span = b.f - a.f, t = ease(a.ease, span ? (f - a.f) / span : 1);
  // from where it was let go, the short way round to the key's turn
  const toRot = a.kind === 2 ? b.rot.map((c, i) => a.rot[i] + shortTurn(c - a.rot[i])) : [...b.rot];
  return [lerp([...a.pos], [...b.pos], t), lerp([...a.rot], toRot, t)];
}

// The block at frame f: itself when it never moves, else a copy with pos, rot, rot_y of that frame and `held` while held.
export function objectAt(shot, ob, f) {
  if (!isAnimated(ob)) return ob;
  const holds = [...(ob.holds || [])].sort((a, b) => b.from - a.from);   // the latest hold that covers f
  for (const h of holds) {
    if (h.from <= f && (h.to == null || f <= h.to)) {
      const pose = heldPose(shot, h, f);
      if (pose) return { ...ob, pos: pose[0], rot: pose[1], rot_y: pose[1][1], held: { cast_id: h.cast_id, joint: h.joint, from: h.from, to: h.to ?? null } };
    }
  }
  const [pos, rot] = freePose(shot, ob, f);
  return { ...ob, pos, rot, rot_y: rot[1] };
}

// Every block of the shot at frame f (the shot's own list when none of them moves).
export function objectsAt(shot, f) {
  const objs = shot?.objects || [];
  return objs.some(isAnimated) ? objs.map((o) => objectAt(shot, o, f)) : objs;
}

// The middle of a block's volume in the world (a block as objectAt returns it), and its rotation's transpose (world -> block).
export function blockCenter(ob) {
  const d = apply(blockMatrix(ob), [0, ob.size[1] / 2, 0]);
  return [ob.pos[0] + d[0], ob.pos[1] + d[1], ob.pos[2] + d[2]];
}
export const transposeM = (m) => [[m[0][0], m[1][0], m[2][0]], [m[0][1], m[1][1], m[2][1]], [m[0][2], m[1][2], m[2][2]]];

// Drawing ---------------------------------------------------------------------------------------
// The mannequin look is specified in docs/design.md ("Mannequin look") and shared with animator/guide_mesh.py: every bone
// is an octahedron ("diamond") with a square cross-section close to its parent joint, the head is an ellipsoid with a
// face disc and a nose cone. Canvas 2D cannot interpolate vertex colors, so each facet gets a linear gradient. The
// color is (side color x face light) x depth factor, the face light is constant over a facet and the depth factor is
// affine across a flat facet, so one gradient along the factor's steepest direction reproduces the per-vertex shading.
export const COLORS = { center: [138, 143, 152], left: [59, 123, 217], right: [217, 72, 59] };
const FACE_RGB = [238, 236, 229], NOSE_RGB = [70, 70, 75], EDGE_GOLD = 'rgba(255,200,0,0.95)';
// The face: a disc (a 36-degree cap of the head around `facing`: its plane is cos 36 = 0.81 of the radius out and it is
// sin 36 = 0.59 wide), two small eyes on it (local directions, radius 0.085 of the head) and a nose cone from just inside
// the surface (0.93) out to 1.38 radii, 0.17 x the smaller head radius wide (guide_mesh.py draws the same).
const DISC_AT = 0.81, DISC_R = 0.59, NOSE_BASE = 0.93, NOSE_TIP = 1.38, NOSE_WIDE = 0.17, EYE_R = 0.085;
const SQUARE_AT = 0.22, SQUARE_MAX = 0.35;      // the square sits at 22 % of the bone; its half-width is at most 0.35 L
const LIGHT_BASE = 0.55, LIGHT_GAIN = 0.45;     // face light = 0.55 + 0.45 * max(0, n . l)
const K_NEAR = 1.18, K_SPAN = 0.5, K_MIN_RANGE = 0.6;   // k = 1.18 - 0.5 * clamp((z - zmin) / max(zmax - zmin, 0.6), 0, 1)
const EDGE = 0.55;                              // facet edges are 0.55 x the face color
const NEAR = 0.05;                              // meters: geometry closer to the camera plane than this is not drawn
const TAU = Math.PI * 2;

// The key light in camera space (right, up, toward the viewer): l = normalize(-fwd + 0.6 up - 0.35 right) is the same
// for every view. A ball lit by it is brightest up and to the left; HEAD_RAMP is its falloff along that diagonal.
const LIGHT_CAM = norm([-0.35, 0.6, -1]);
const LIGHT_SCREEN = Math.hypot(LIGHT_CAM[0], LIGHT_CAM[1]);
const LIGHT_ANGLE = Math.atan2(LIGHT_SCREEN, -LIGHT_CAM[2]);
const HEAD_REACH = LIGHT_SCREEN + Math.cos(LIGHT_ANGLE);   // radii from the highlight to where the light runs out
const HEAD_RAMP = Array.from({ length: 8 }, (_, i) => {
  const t = i / 7, s = Math.max(-1, Math.min(1, LIGHT_SCREEN - t * HEAD_REACH));
  return [t, LIGHT_BASE + LIGHT_GAIN * Math.max(0, Math.cos(Math.asin(s) - LIGHT_ANGLE))];
});

const EYES = [[-0.33, 0.14, 0.93], [0.33, 0.14, 0.93]].map(norm);

// The mouth, as guide_mesh.py draws it (_mouth_mask): a short dark mark on the face disc below the nose, whose center sits at -0.47
// (in units of the head's radius) and whose shape follows the lip sync of the line being spoken (animator/lipsync.py SHAPES; none, or
// `rest`, is the plain line). Each shape is a rectangle (half width, half height) or an ellipse (radii) at an offset above the
// resting line, in the same units; `teeth` adds a row of teeth over the lower lip. It is drawn in the plane of the face disc, so it
// foreshortens with the face.
const MOUTH_Y = -0.47;
const MOUTH = { rest: ['rect', 0.24, 0.045, 0], closed: ['rect', 0.2, 0.03, 0], small: ['ellipse', 0.12, 0.055, 0], wide: ['ellipse', 0.17, 0.10, 0.01],
  round: ['ellipse', 0.085, 0.095, 0.01], teeth: ['rect', 0.2, 0.04, 0], ee: ['rect', 0.3, 0.05, 0] };
function mouthOutline([kind, a, b, dy], steps = 5) {
  const out = [];
  if (kind === 'ellipse') for (let i = 0; i < 16; i++) out.push([a * Math.cos((i * TAU) / 16), dy + b * Math.sin((i * TAU) / 16)]);
  else {   // a rectangle with its edges cut up, so they bend over the head
    for (let i = 0; i < steps; i++) out.push([-a + (2 * a * i) / steps, -b]);
    for (let i = 0; i < 2; i++) out.push([a, -b + (2 * b * i) / 2]);
    for (let i = 0; i < steps; i++) out.push([a - (2 * a * i) / steps, b]);
    for (let i = 0; i < 2; i++) out.push([-a, b - (2 * b * i) / 2]);
  }
  return out;
}
const MOUTH_SHAPES = Object.fromEntries(Object.entries(MOUTH).map(([k, v]) => [k, mouthOutline(v)]));
const TEETH_SHAPE = mouthOutline(['rect', 0.17, 0.012, 0], 4);

const rgb = (c, k) => `rgb(${Math.min(255, c[0] * k) | 0},${Math.min(255, c[1] * k) | 0},${Math.min(255, c[2] * k) | 0})`;

// v made perpendicular to the unit vector d and normalized; null when v is (nearly) parallel to d.
function perpTo(v, d) {
  const t = v[0] * d[0] + v[1] * d[1] + v[2] * d[2];
  const p = [v[0] - t * d[0], v[1] - t * d[1], v[2] - t * d[2]];
  const n = Math.hypot(p[0], p[1], p[2]);
  return n < 1e-4 ? null : [p[0] / n, p[1] / n, p[2] / n];
}

// Where an ellipsoid (center, orientation `rot`, radii in meters) shows on the screen: the tangent cone from the eye cut by
// the image plane is an ellipse. Returns {x, y, r1, r2, rot} (view pixels; r1 lies along the canvas angle `rot`) or null.
function silhouette(center, rot, radii, eye, basis, focal, W, H) {
  const { right, up, fwd } = basis;
  const d = [center[0] - eye[0], center[1] - eye[1], center[2] - eye[2]];
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const cc = [dot(d, right), dot(d, up), dot(d, fwd)];
  const A = [[0, 0, 0], [0, 0, 0], [0, 0, 0]];   // the shape matrix in camera space: sum over the local axes of axis axis^T / r^2
  for (let j = 0; j < 3; j++) {
    const col = [rot[0][j], rot[1][j], rot[2][j]], ax = [dot(col, right), dot(col, up), dot(col, fwd)], k = 1 / (radii[j] * radii[j]);
    for (let r = 0; r < 3; r++) for (let c = 0; c < 3; c++) A[r][c] += k * ax[r] * ax[c];
  }
  const Ac = [0, 1, 2].map((r) => A[r][0] * cc[0] + A[r][1] * cc[1] + A[r][2] * cc[2]);
  const s = dot(cc, Ac) - 1;
  if (s <= 0) return null;                                    // the eye is inside the ellipsoid
  const M = (r, c) => Ac[r] * Ac[c] - s * A[r][c];            // rays (u, v, 1) that just graze it satisfy p^T M p = 0
  const a = M(0, 0), b = M(0, 1), c = M(1, 1), dd = M(0, 2), e = M(1, 2), f0 = M(2, 2);
  const det = a * c - b * b;
  if (Math.abs(det) < 1e-18) return null;
  const u0 = (e * b - dd * c) / det, v0 = (dd * b - e * a) / det;
  const k = f0 + dd * u0 + e * v0;
  const mid = (a + c) / 2, spread = Math.hypot((a - c) / 2, b), l1 = mid + spread, l2 = mid - spread;
  if (-k / l1 <= 0 || -k / l2 <= 0) return null;
  return { x: W / 2 + focal * u0, y: H / 2 - focal * v0, r1: focal * Math.sqrt(-k / l1), r2: focal * Math.sqrt(-k / l2), rot: -0.5 * Math.atan2(2 * b, a - c) };
}

// The diamond (octahedron) of one bone, in world space. Tips at the parent joint P and the joint C; the square
// cross-section is closer to the parent: center S = P + 0.22 L d (L = |C - P|, d = (C - P) / L), half-width
// w = min(radius, 0.35 L + radius (1 - 1 / girth)) (a thick reshaped body keeps its girth beyond the cap; girth 1 for the
// human). Axes: a = the parent joint's world x axis (rot . [1,0,0]) made perpendicular to d (rot . [0,0,1]
// if that degenerates), b = d x a, so the square follows the parent's rotation and shows twist. Corners
// Q = [S + w a, S + w b, S - w a, S - w b]. Its eight triangles are (P, Qi, Qi+1) and (C, Qi+1, Qi), i = 0..3.
export function diamond(P, C, radius, rot = I3, girth = 1) {
  const L = Math.hypot(C[0] - P[0], C[1] - P[1], C[2] - P[2]);
  if (L < 1e-6) return null;
  const d = [(C[0] - P[0]) / L, (C[1] - P[1]) / L, (C[2] - P[2]) / L];
  const w = Math.min(radius, SQUARE_MAX * L + (girth > 1 ? radius * (1 - 1 / girth) : 0));
  const a = perpTo([rot[0][0], rot[1][0], rot[2][0]], d) || perpTo([rot[0][2], rot[1][2], rot[2][2]], d)
    || perpTo(Math.abs(d[1]) < 0.9 ? [0, 1, 0] : [1, 0, 0], d);
  const b = cross(d, a);
  const S = [P[0] + SQUARE_AT * L * d[0], P[1] + SQUARE_AT * L * d[1], P[2] + SQUARE_AT * L * d[2]];
  const at = (u, k) => [S[0] + k * w * u[0], S[1] + k * w * u[1], S[2] + k * w * u[2]];
  return { P, C, S, w, L, Q: [at(a, 1), at(b, 1), at(a, -1), at(b, -1)] };
}

// Draw mannequins of the given cast ids (all when null) as seen from `cam` into a W x H area of a 2D canvas context.
// opts: {camera, alpha=1, ghost=false (desaturated, for onion skins), highlight=castId (gold edges), mouths={castId: lip-sync
// shape} (sound-math.js mouthsAt; a character not in it shows the resting mouth), eyes={castId: 'blink'} (faces.js eyesAt: the
// eyes of whoever is in it are shut, a short bar each), outline=width of
// the facet edges in context units (only honored above two device pixels; the default is a one-pixel hairline),
// interleave(sortedParts) -> [{at, draw(g)}] (extra drawables, e.g. layout blocks, painted after the first `at` parts
// so they can hide a figure)}.
// All facets of all figures are sorted far to near and painted together; the depth shading of a figure is relative to its
// own nearest and farthest vertex. Returns the parts (bones and heads) far to
// near for picking: {depth, b, cast, pa, pb, r, box} for a bone (pa/pb = projected joints [x, y, depth], r = projected
// bone radius) and {depth, b, cast, pc, r, ry, box} for a head (projected center, radii); box = [x0, y0, x1, y1] bounds
// everything painted for that part (before the line width).
export function drawMannequins(g, rig, shot, f, castIds, W, H, opts = {}) {
  const cam = opts.camera || cameraAt(shot, f);
  const basis = cameraBasis(cam);
  const { right, up, fwd } = basis;
  const focal = focalPx(cam, H);
  const eye = cam.pos;
  const light = norm([0, 1, 2].map((i) => -fwd[i] + 0.6 * up[i] - 0.35 * right[i]));
  // World point -> [screen x, screen y, depth]; the caller checks the depth against NEAR.
  const view = (p) => {
    const dx = p[0] - eye[0], dy = p[1] - eye[1], dz = p[2] - eye[2];
    const z = dx * fwd[0] + dy * fwd[1] + dz * fwd[2];
    const k = focal / Math.max(z, 1e-6);
    return [W / 2 + (dx * right[0] + dy * right[1] + dz * right[2]) * k, H / 2 - (dx * up[0] + dy * up[1] + dz * up[2]) * k, z];
  };

  // Gather the parts and the front-facing facets of every bone. Depth shading is relative to each figure's own range.
  const parts = [], stream = [];
  let fig = null;
  const note = (z) => { if (z < fig.zmin) fig.zmin = z; if (z > fig.zmax) fig.zmax = z; };
  const facet = (cast, side, D, wv, sv, i0, i1, i2) => {
    const A = wv[i0], B = wv[i1], C = wv[i2];
    let n = cross([B[0] - A[0], B[1] - A[1], B[2] - A[2]], [C[0] - A[0], C[1] - A[1], C[2] - A[2]]);
    const len = Math.hypot(n[0], n[1], n[2]);
    if (len < 1e-12) return;
    const cx = (A[0] + B[0] + C[0]) / 3, cy = (A[1] + B[1] + C[1]) / 3, cz = (A[2] + B[2] + C[2]) / 3;
    if ((cx - D.S[0]) * n[0] + (cy - D.S[1]) * n[1] + (cz - D.S[2]) * n[2] < 0) n = [-n[0], -n[1], -n[2]];   // outward
    if ((eye[0] - cx) * n[0] + (eye[1] - cy) * n[1] + (eye[2] - cz) * n[2] <= 0) return;                     // faces away
    const lit = Math.max(0, (n[0] * light[0] + n[1] * light[1] + n[2] * light[2]) / len);
    stream.push({ z: (sv[i0][2] + sv[i1][2] + sv[i2][2]) / 3, v: [sv[i0], sv[i1], sv[i2]], lf: LIGHT_BASE + LIGHT_GAIN * lit, side, cast, fig });
  };
  const dotv = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  for (const cast of shot.cast || []) {
    if (castIds && !castIds.includes(cast.id)) continue;
    fig = { zmin: Infinity, zmax: -Infinity };
    const world = solve(rig, evaluatePose(cast.keys, f), cast.body);
    for (const b of bones(rig, world, cast.body)) {
      if (b.kind === 'bone') {
        const D = diamond(b.a, b.b, b.radius, b.rot, b.girth);
        if (!D) continue;
        const wv = [D.P, D.C, ...D.Q], sv = wv.map(view);
        if (sv.some((v) => v[2] < NEAR)) continue;
        for (const v of sv) note(v[2]);
        const depth = (sv[0][2] + sv[1][2]) / 2;
        const box = [Math.min(...sv.map((v) => v[0])), Math.min(...sv.map((v) => v[1])), Math.max(...sv.map((v) => v[0])), Math.max(...sv.map((v) => v[1]))];
        parts.push({ depth, b, cast, pa: sv[0], pb: sv[1], r: (b.radius * focal) / depth, box });
        for (let i = 0; i < 4; i++) {
          const j = (i + 1) % 4;
          facet(cast, b.side, D, wv, sv, 0, 2 + i, 2 + j);   // (P, Qi, Qi+1)
          facet(cast, b.side, D, wv, sv, 1, 2 + j, 2 + i);   // (C, Qi+1, Qi)
        }
      } else {
        const pc = view(b.center);
        if (pc[2] < NEAR) continue;
        const R = b.radii, out = (k) => view([b.center[0] + b.facing[0] * k * R[2], b.center[1] + b.facing[1] * k * R[2], b.center[2] + b.facing[2] * k * R[2]]);
        const pf = out(DISC_AT), ps = out(1), pt = out(NOSE_TIP), pb = out(NOSE_BASE);
        note(pc[2]); note(pt[2]); note(pb[2]);   // the nose belongs to the figure's depth range like any other vertex
        const rx = (R[0] * focal) / pc[2], ry = (R[1] * focal) / pc[2], rb = (rx + ry) / 2;
        const sil = silhouette(b.center, b.rot, R, eye, basis, focal, W, H) || { x: pc[0], y: pc[1], r1: rx, r2: ry, rot: 0 };
        const toward = -dotv(b.facing, fwd);                                   // 1: the face looks at the lens
        const vx = pf[0] - sil.x, vy = pf[1] - sil.y;
        const phi = Math.hypot(vx, vy) > 0.5 ? Math.atan2(vy, vx) : 0;         // facing direction on the screen
        const ax = apply(b.rot, [1, 0, 0]), pc0 = view(b.center), pc1 = view([b.center[0] + ax[0], b.center[1] + ax[1], b.center[2] + ax[2]]);
        const hl = Math.hypot(pc1[0] - pc0[0], pc1[1] - pc0[1]), hang = hl > 1e-9 ? Math.atan2(pc1[1] - pc0[1], pc1[0] - pc0[0]) : 0;   // the face's horizontal on the screen
        const shut = opts.eyes?.[cast.id] === 'blink';
        const eyes = [];
        for (const e of EYES) {
          const at = [e[0] * R[0], e[1] * R[1], e[2] * R[2]], pe = apply(b.rot, at);
          const world = [b.center[0] + pe[0], b.center[1] + pe[1], b.center[2] + pe[2]];
          const nrm = norm(apply(b.rot, [e[0] / R[0], e[1] / R[1], e[2] / R[2]]));
          const cosv = dotv(nrm, norm([eye[0] - world[0], eye[1] - world[1], eye[2] - world[2]]));
          if (cosv > 0.08) eyes.push({ p: view(world), cosv });
        }
        const rr = Math.max(sil.r1, sil.r2, 2), nb = NOSE_WIDE * Math.min(rx, ry);
        const box = [Math.min(sil.x - rr, pt[0] - nb), Math.min(sil.y - rr, pt[1] - nb), Math.max(sil.x + rr, pt[0] + nb), Math.max(sil.y + rr, pt[1] + nb)];
        const faceLit = LIGHT_BASE + LIGHT_GAIN * Math.max(0, dotv(b.facing, light));
        // The mouth, drawn in the plane of the face disc: the mask's units are the disc's (its radius is 0.587 of them, 0.59 of the head's
        // mean radius here), so it sits as far down the face as guide_mesh.py puts it. opts.mouths[castId] is the lip-sync shape.
        const Rm = (R[0] + R[1]) / 2, shape = opts.mouths?.[cast.id] || 'rest';
        const onFace = ([u, v]) => {
          const pe = apply(b.rot, [u * Rm, (MOUTH_Y + v) * Rm, DISC_AT * R[2]]);
          return view([b.center[0] + pe[0], b.center[1] + pe[1], b.center[2] + pe[2]]);
        };
        const mouth = !opts.ghost && toward > 0.02 ? { pts: (MOUTH_SHAPES[shape] || MOUTH_SHAPES.rest).map(onFace), teeth: shape === 'teeth' ? TEETH_SHAPE.map(onFace) : null } : null;
        parts.push({ depth: pc[2], b, cast, pc, r: rx, ry, box });
        stream.push({ head: true, z: pc[2] - 0.5 * R[2], b, cast, pc, fig, sil, rb, pf, ps, pt, toward, phi, eyes, nb, faceLit, mouth, shut, hang });   // a little ahead of the neck it sits on
      }
    }
  }
  parts.sort((p, q) => q.depth - p.depth);
  stream.sort((p, q) => q.z - p.z);
  // Extra drawables are placed by part index; between facets that means the depth between those two parts.
  const extras = opts.interleave
    ? opts.interleave(parts).slice().sort((p, q) => p.at - q.at).map((e) => ({
      draw: e.draw, z: e.at <= 0 ? Infinity : e.at >= parts.length ? -Infinity : (parts[e.at - 1].depth + parts[e.at].depth) / 2,
    }))
    : [];

  const kOf = (z, fg) => K_NEAR - K_SPAN * Math.min(1, Math.max(0, (z - fg.zmin) / Math.max(fg.zmax - fg.zmin, K_MIN_RANGE)));
  const alpha = opts.alpha ?? 1, ga = g.globalAlpha;
  const tone = (c) => { if (!opts.ghost) return c; const m = (c[0] + c[1] + c[2]) / 3; return [(c[0] + m) / 2, (c[1] + m) / 2, (c[2] + m) / 2]; };
  const SIDE = { center: tone(COLORS.center), left: tone(COLORS.left), right: tone(COLORS.right) };
  // Facet edges are one device pixel wide: canvas draws such hairlines about four times faster than wider strokes.
  const tf = g.getTransform();
  const px = 1 / (Math.hypot(tf.a, tf.b) || 1);
  const ew = +opts.outline > 2 * px ? +opts.outline : px * 0.98;
  const hlId = opts.highlight || null;

  const paintFacet = (it) => {
    const [p0, p1, p2] = it.v;
    const k0 = kOf(p0[2], it.fig), k1 = kOf(p1[2], it.fig), k2 = kOf(p2[2], it.fig), c = SIDE[it.side], m = it.lf, kAvg = (k0 + k1 + k2) / 3;
    g.beginPath(); g.moveTo(p0[0], p0[1]); g.lineTo(p1[0], p1[1]); g.lineTo(p2[0], p2[1]); g.closePath();
    const e1x = p1[0] - p0[0], e1y = p1[1] - p0[1], e2x = p2[0] - p0[0], e2y = p2[1] - p0[1];
    const det = e1x * e2y - e2x * e1y;
    const lo = Math.min(k0, k1, k2), hi = Math.max(k0, k1, k2);
    // A gradient costs several times a flat fill, and the facet edges hide a small step to the next facet: skip it when it
    // would change the color by only a few of 255 levels (more on small facets).
    const area = Math.abs(det) / 2, levels = (hi - lo) * m * Math.max(c[0], c[1], c[2]);
    if (area < 4 || levels < (area < 150 ? 12 : area < 500 ? 8 : 5)) g.fillStyle = rgb(c, m * kAvg);
    else {
      // k(x, y) = k0 + gx (x - x0) + gy (y - y0) over the facet; run the gradient along (gx, gy) from the lowest to the highest k.
      const gx = ((k1 - k0) * e2y - (k2 - k0) * e1y) / det, gy = (e1x * (k2 - k0) - e2x * (k1 - k0)) / det;
      const sc = (hi - lo) / (gx * gx + gy * gy);
      const A = it.v[k0 <= k1 ? (k0 <= k2 ? 0 : 2) : (k1 <= k2 ? 1 : 2)];
      const grad = g.createLinearGradient(A[0], A[1], A[0] + gx * sc, A[1] + gy * sc);
      grad.addColorStop(0, rgb(c, m * lo)); grad.addColorStop(1, rgb(c, m * hi));
      g.fillStyle = grad;
    }
    g.fill();
    g.strokeStyle = hlId && it.cast.id === hlId ? EDGE_GOLD : rgb(c, m * kAvg * EDGE);
    g.stroke();
  };

  const paintHead = (it) => {
    const { sil, rb, pf, ps, pt, toward, phi, eyes, nb, faceLit, mouth, shut, hang } = it;
    const kc = kOf(it.pc[2], it.fig), c = SIDE.center;
    const squash = Math.max(Math.abs(toward), 0.12);                           // discs on the face foreshorten along its direction
    const nose = () => {   // a cone from the head's surface out to its tip
      const w = 0.84 * nb, sx = Math.sin(phi) * w, sy = Math.cos(phi) * w;
      g.fillStyle = rgb(NOSE_RGB, kc * 0.85);
      g.beginPath(); g.moveTo(ps[0] - sx, ps[1] + sy); g.lineTo(pt[0], pt[1]); g.lineTo(ps[0] + sx, ps[1] - sy); g.closePath(); g.fill();
      g.beginPath(); g.ellipse(ps[0], ps[1], w * squash, w, phi, 0, TAU); g.fill();
    };
    if (toward <= 0) nose();                                                   // pointing away: the head hides its base
    const hx = sil.x + LIGHT_CAM[0] * rb, hy = sil.y - LIGHT_CAM[1] * rb;
    const grad = g.createRadialGradient(hx, hy, 0, hx, hy, HEAD_REACH * rb);
    for (const [t, m] of HEAD_RAMP) grad.addColorStop(t, rgb(c, m * kc));
    g.beginPath(); g.ellipse(sil.x, sil.y, Math.max(2, sil.r1), Math.max(2, sil.r2), sil.rot, 0, TAU);
    g.fillStyle = grad; g.fill();
    if (toward > 0.02) {
      g.save(); g.clip();                                                      // face disc and eyes stay inside the head
      g.beginPath(); g.ellipse(pf[0], pf[1], DISC_R * rb * squash, DISC_R * rb, phi, 0, TAU);
      g.fillStyle = rgb(FACE_RGB, Math.min(1, (0.8 + 0.2 * faceLit) * kc)); g.fill();
      g.fillStyle = rgb(NOSE_RGB, Math.min(1, faceLit * kc));
      if (mouth) {
        const path = (pts) => { g.beginPath(); pts.forEach(([x, y], i) => (i ? g.lineTo(x, y) : g.moveTo(x, y))); g.closePath(); };
        path(mouth.pts); g.fill();
        if (mouth.teeth) { g.fillStyle = rgb(FACE_RGB, Math.min(1, (0.8 + 0.2 * faceLit) * kc)); path(mouth.teeth); g.fill(); g.fillStyle = rgb(NOSE_RGB, Math.min(1, faceLit * kc)); }
      }
      for (const e of eyes) {
        const dx = e.p[0] - sil.x, dy = e.p[1] - sil.y, ang = Math.hypot(dx, dy) > 0.5 ? Math.atan2(dy, dx) : 0;
        g.beginPath();
        if (shut) g.ellipse(e.p[0], e.p[1], EYE_R * rb * Math.max(e.cosv, 0.15), EYE_R * rb * 0.2, hang, 0, TAU);   // shut: a bar along the eye line
        else g.ellipse(e.p[0], e.p[1], EYE_R * rb * Math.max(e.cosv, 0.15), EYE_R * rb, ang, 0, TAU);
        g.fill();
      }
      g.restore();
    }
    g.beginPath(); g.ellipse(sil.x, sil.y, Math.max(2, sil.r1), Math.max(2, sil.r2), sil.rot, 0, TAU);
    g.strokeStyle = hlId && it.cast.id === hlId ? EDGE_GOLD : rgb(c, kc * EDGE * 0.9);
    g.stroke();
    if (toward > 0) nose();
  };

  g.save();
  g.lineJoin = 'round'; g.lineCap = 'round'; g.lineWidth = ew;
  g.globalAlpha = ga * alpha;
  let ex = 0;
  for (const it of stream) {
    while (ex < extras.length && it.z < extras[ex].z) { g.globalAlpha = ga; extras[ex++].draw(g); g.globalAlpha = ga * alpha; }
    if (it.head) paintHead(it); else paintFacet(it);
  }
  while (ex < extras.length) { g.globalAlpha = ga; extras[ex++].draw(g); }
  g.restore();
  return parts;
}
