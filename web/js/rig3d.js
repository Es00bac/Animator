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
  if (cycle && cycle.end > cycle.start) {
    const until = cycle.until || Infinity;
    if (f >= cycle.end && f < until) f = cycle.start + ((f - cycle.start) % (cycle.end - cycle.start));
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
    root: { pos: lerp(r0.pos || [0, 0, 0], r1.pos || [0, 0, 0], t), yaw: lerp(r0.yaw || 0, r1.yaw || 0, t) },
    joints,
    expression: t < 0.5 ? (k0.expression || '') : (k1.expression || ''),
  };
}

export function solve(rig, pose, body = {}) {
  const h = body.height_m ?? 1.7, build = body.build ?? 1;
  const root = pose.root || {};
  const rpos = root.pos || [0, 0, 0];
  const joints = pose.joints || {};
  const posable = new Set(rig.posable);
  const out = {};
  for (const { name, parent, offset } of rig.joints) {
    const local = posable.has(name) ? localRotation(name, joints[name]) : I3;
    const off = [offset[0] * h * build, offset[1] * h, offset[2] * h];
    if (!parent) {
      out[name] = { pos: [rpos[0], rpos[1] + rig.pelvis_height * h, rpos[2]], rot: mul(rotY(root.yaw || 0), local) };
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
  const h = body.height_m ?? 1.7, build = body.build ?? 1, hs = body.head_scale ?? 1;
  const out = [];
  for (const { name, parent, radius } of rig.joints) {
    if (!parent || radius <= 0) continue;
    out.push({ kind: 'bone', joint: name, a: world[parent].pos, b: world[name].pos, radius: radius * h * build, side: sideOf(name) });
  }
  const head = world.head;
  const lift = (hs - 1) * rig.head.radii[1] * h;
  const c = apply(head.rot, [rig.head.center[0] * h, rig.head.center[1] * h + lift, rig.head.center[2] * h]);
  out.push({
    kind: 'head', joint: 'head', center: head.pos.map((v, i) => v + c[i]), rot: head.rot,
    radii: rig.head.radii.map((r) => r * h * hs), side: 'center',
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

// Drawing ---------------------------------------------------------------------------------------
export const COLORS = { center: [138, 143, 152], left: [59, 123, 217], right: [217, 72, 59] };

// Draw mannequins of the given cast ids (all when null) as seen from `cam` into a W×H area of a
// 2D canvas context. opts: {alpha=1, ghost=false, highlight=castId, frame=f override per cast,
// outline=edgeWidth (darker edge around every part, like the pose guide), interleave(sortedParts) ->
// [{at, draw(g)}] (extra drawables, e.g. layout blocks, painted after `at` parts so they can hide a figure)}.
export function drawMannequins(g, rig, shot, f, castIds, W, H, opts = {}) {
  const cam = opts.camera || cameraAt(shot, f);
  const basis = cameraBasis(cam);
  const focal = focalPx(cam, H);
  const items = [];
  for (const c of shot.cast || []) {
    if (castIds && !castIds.includes(c.id)) continue;
    const pose = evaluatePose(c.keys, f);
    const world = solve(rig, pose, c.body);
    for (const b of bones(rig, world, c.body)) items.push({ b, cast: c });
  }
  const drawn = [];
  for (const { b, cast } of items) {
    if (b.kind === 'bone') {
      const pa = project(cam, b.a, W, H, basis), pb = project(cam, b.b, W, H, basis);
      if (!pa || !pb) continue;
      const depth = (pa[2] + pb[2]) / 2;
      drawn.push({ depth, b, cast, pa, pb, r: (b.radius * focal) / depth });
    } else {
      const pc = project(cam, b.center, W, H, basis);
      if (!pc) continue;
      drawn.push({ depth: pc[2], b, cast, pc, r: (b.radii[0] * focal) / pc[2], ry: (b.radii[1] * focal) / pc[2] });
    }
  }
  drawn.sort((p, q) => q.depth - p.depth);
  const alpha = opts.alpha ?? 1;
  const extras = opts.interleave ? opts.interleave(drawn).slice().sort((p, q) => p.at - q.at) : [];
  let ex = 0;
  for (let i = 0; i <= drawn.length; i++) {
    while (ex < extras.length && (extras[ex].at <= i || i === drawn.length)) extras[ex++].draw(g);
    const d = drawn[i];
    if (!d) break;
    let [r, gr, bl] = COLORS[d.b.side];
    if (opts.ghost) { const m = (r + gr + bl) / 3; r = (r + m) / 2; gr = (gr + m) / 2; bl = (bl + m) / 2; }
    const shade = Math.max(0.75, Math.min(1.1, 1.25 - d.depth * 0.06));
    const hl = opts.highlight && d.cast.id === opts.highlight;
    const col = `rgba(${Math.min(255, r * shade) | 0},${Math.min(255, gr * shade) | 0},${Math.min(255, bl * shade) | 0},${alpha})`;
    const ew = opts.outline === true ? 1 : +opts.outline || 0;
    const edge = `rgba(${(r * shade * 0.55) | 0},${(gr * shade * 0.55) | 0},${(bl * shade * 0.55) | 0},${alpha})`;
    g.save();
    if (d.b.kind === 'bone') {
      if (ew) {
        g.strokeStyle = edge; g.lineCap = 'round'; g.lineWidth = Math.max(1.5, d.r * 2) + 2 * ew;
        g.beginPath(); g.moveTo(d.pa[0], d.pa[1]); g.lineTo(d.pb[0], d.pb[1]); g.stroke();
      }
      g.strokeStyle = col;
      g.lineCap = 'round';
      g.lineWidth = Math.max(1.5, d.r * 2);
      g.beginPath(); g.moveTo(d.pa[0], d.pa[1]); g.lineTo(d.pb[0], d.pb[1]); g.stroke();
      if (hl) { g.strokeStyle = `rgba(255,200,0,${0.5 * alpha})`; g.lineWidth = 1.5; g.stroke(); }
    } else {
      if (ew) {
        g.fillStyle = edge;
        g.beginPath(); g.ellipse(d.pc[0], d.pc[1], Math.max(2, d.r) + ew, Math.max(2, d.ry) + ew, 0, 0, Math.PI * 2); g.fill();
      }
      g.fillStyle = col;
      g.beginPath(); g.ellipse(d.pc[0], d.pc[1], Math.max(2, d.r), Math.max(2, d.ry), 0, 0, Math.PI * 2); g.fill();
      // Face disc and nose toward the facing direction.
      const tip = d.b.center.map((v, i) => v + d.b.facing[i] * d.b.radii[2] * 1.35);
      const face = d.b.center.map((v, i) => v + d.b.facing[i] * d.b.radii[2] * 0.75);
      const pt = project(cam, tip, W, H, basis), pf = project(cam, face, W, H, basis);
      if (pt && pf) {
        const toward = d.b.facing[0] * -basis.fwd[0] + d.b.facing[1] * -basis.fwd[1] + d.b.facing[2] * -basis.fwd[2];
        if (toward > -0.2) {
          g.fillStyle = `rgba(235,232,225,${alpha * Math.min(1, toward + 0.4)})`;
          g.beginPath(); g.ellipse(pf[0], pf[1], d.r * 0.55, d.ry * 0.55, 0, 0, Math.PI * 2); g.fill();
        }
        g.strokeStyle = `rgba(70,70,75,${alpha})`; g.lineWidth = Math.max(1.5, d.r * 0.22); g.lineCap = 'round';
        g.beginPath(); g.moveTo(pf[0], pf[1]); g.lineTo(pt[0], pt[1]); g.stroke();
      }
      if (hl) { g.strokeStyle = `rgba(255,200,0,${0.6 * alpha})`; g.lineWidth = 1.5; g.stroke(); }
    }
    g.restore();
  }
  return drawn;
}
