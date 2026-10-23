// Geometry of the lit look: the mannequin as smooth-shaded triangles with a material per part (docs/design.md "Lit look"), and the layout
// blocks as meshes. The twin of animator/lit_geom.py: it follows that file step for step, so change both together
// (tests/test_lit.py builds the same figures with both and compares every triangle).
//
// A figure is {tri, nrm, sph (Float64Array, T x 9: three vertices of three numbers), mat (Int32Array, T: a row of `table`), table
// (Float32Array, M x 12), pos, height}; the triangles are wound counter-clockwise seen from outside. A material row is
//   0-2 albedo (linear rgb)  3 emissive  4 specular strength  5 kind (0 surface, 1 head)  6-8 hair color (linear)  9 mouth shape code
//   10 eyes shut (1: a blink)  11 the hair's specular strength (head only)
import { apply, bodyShape, bones, evaluatePose, girthEnds, segment, solve } from './rig3d.js';
import { blockLook, lin, paletteOf, parse } from './lit-data.js';

export const SIDES = 8, HAND_SIDES = 6, SPHERE_LAT = 10, SPHERE_LON = 18, MAT_COLS = 12;
export const EYE_DIRS = [[-0.33, 0.14, 0.93], [0.33, 0.14, 0.93]];
export const MOUTH = { rest: 0, closed: 1, small: 2, wide: 3, round: 4, teeth: 5, ee: 6 };
const SPEC = { skin: 0.24, hair: 0.75, body: 0.14, accent: 0.6, shoe: 0.3, sole: 0.15 };
export const EYE_COLOR = [0.02, 0.015, 0.02];
const SHOE_DARK = 0.45, SOLE_COLOR = [0.012, 0.012, 0.016];
// (lateral, front-to-back) half-widths at the parent end and at the child end, in units of body height (guide_mesh.SEGMENTS)
const SEGMENTS = {
  spine: [[0.072, 0.050], [0.076, 0.050]], chest: [[0.076, 0.050], [0.086, 0.056]], neck: [[0.086, 0.056], [0.098, 0.048]],
  head: [[0.024, 0.024], [0.022, 0.022]], shoulder: [[0.036, 0.036], [0.036, 0.036]], elbow: [[0.034, 0.034], [0.027, 0.027]],
  wrist: [[0.027, 0.027], [0.020, 0.018]], hand: [[0.028, 0.011], [0.024, 0.010]], hip: [[0.040, 0.040], [0.058, 0.056]],
  knee: [[0.060, 0.058], [0.043, 0.043]], ankle: [[0.042, 0.042], [0.028, 0.028]], toe: [[0.030, 0.026], [0.028, 0.018]],
};
// rig.HAND_SHAPES
const HAND_SHAPES = {
  relaxed: { curl: [0.25, 0.25, 0.3, 0.35, 0.4], spread: 0.2 }, open: { curl: [0, 0, 0, 0, 0], spread: 1.0 }, flat: { curl: [0, 0, 0, 0, 0], spread: 0.0 },
  fist: { curl: [0.75, 1, 1, 1, 1], spread: 0.0 }, point: { curl: [0.7, 0, 1, 1, 1], spread: 0.0 }, grip: { curl: [0.55, 0.7, 0.72, 0.75, 0.78], spread: 0.1 },
  pinch: { curl: [0.45, 0.5, 0.75, 0.85, 0.9], spread: 0.0 }, claw: { curl: [0.4, 0.55, 0.55, 0.55, 0.55], spread: 0.9 }, peace: { curl: [0.7, 0, 0, 1, 1], spread: 0.6 },
};

// ---- small vector helpers (3-arrays) -------------------------------------------------------------------------------------------------
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const add = (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
const mul = (a, k) => [a[0] * k, a[1] * k, a[2] * k];
const len = (a) => Math.sqrt(dot(a, a));
const normed = (v) => { const n = Math.max(len(v), 1e-12); return [v[0] / n, v[1] / n, v[2] / n]; };
const col = (R, j) => [R[0][j], R[1][j], R[2][j]];

// hand shape from a name or {shape, curl, spread} (rig.hand_shape)
export function handShape(spec) {
  if (typeof spec === 'string') spec = { shape: spec };
  spec = spec || {};
  const base = HAND_SHAPES[spec.shape || 'relaxed'] || HAND_SHAPES.relaxed;
  const curl = (spec.curl && spec.curl.length ? [...spec.curl] : [...base.curl]).slice(0, 5);
  while (curl.length < 5) curl.push(base.curl[curl.length]);
  return { curl: curl.map((c) => Math.max(0, Math.min(1, +c))), spread: +(spec.spread ?? base.spread) };
}

// the pose of a cast member at frame f, with the hands (rig.evaluate: the interface's evaluatePose leaves them out of a held pose)
export function poseAt(keys, f) {
  const pose = evaluatePose(keys, f);
  delete pose.hands;
  const [k0, k1, t] = segment(keys || [], f);
  if (!k0) return pose;
  const hands = {};
  if (!k1) {
    for (const sd of Object.keys(k0.hands || {})) hands[sd] = handShape(k0.hands[sd]);
  } else {
    const h0 = k0.hands || {}, h1 = k1.hands || {};
    for (const sd of ['l', 'r']) {
      if (sd in h0 || sd in h1) {
        const a = handShape(h0[sd]), b = handShape(h1[sd]);
        hands[sd] = { curl: a.curl.map((x, i) => x + (b.curl[i] - x) * t), spread: a.spread + (b.spread - a.spread) * t };
      }
    }
  }
  if (Object.keys(hands).length) pose.hands = hands;
  return pose;
}

// lateral axis of a segment along unit direction d: the parent's x axis made perpendicular to d (its z axis when that degenerates, else the world up);
// the depth axis completes it toward the parent's front (guide_mesh.segment_mesh)
export function frameAxis(rot, d) {
  let a = null;
  for (const axis of [col(rot, 0), col(rot, 2), [0, 1, 0]]) {
    const t = sub(axis, mul(d, dot(axis, d)));
    const n = len(t);
    if (n > 1e-4) { a = mul(t, 1 / n); break; }
  }
  let b = cross(a, d);
  if (dot(b, col(rot, 2)) < -1e-9) b = mul(b, -1);   // (not for a depth axis square to the front: rounding must not choose)
  return [a, b];
}

// turn triangles whose geometric normal points against their vertex normals around, so all are counter-clockwise seen from outside
function wind(tris, nrm, sph) {
  for (let i = 0; i < tris.length; i++) {
    const t = tris[i], n = nrm[i];
    const g = cross(sub(t[1], t[0]), sub(t[2], t[0]));
    const s = [n[0][0] + n[1][0] + n[2][0], n[0][1] + n[1][1] + n[2][1], n[0][2] + n[1][2] + n[2][2]];
    if (dot(g, s) < 0) {
      tris[i] = [t[0], t[2], t[1]]; nrm[i] = [n[0], n[2], n[1]];
      if (sph) sph[i] = [sph[i][0], sph[i][2], sph[i][1]];
    }
  }
}

const PRISM = new Map();
function prismTables(sides, caps) {
  const key = `${sides}${caps[0]}${caps[1]}`;
  if (!PRISM.has(key)) {
    const ca = [], sa = [], tv = [], tn = [];
    for (let i = 0; i < sides; i++) { const ang = (2 * Math.PI * i) / sides + Math.PI / sides; ca.push(Math.cos(ang)); sa.push(Math.sin(ang)); }
    for (let i = 0; i < sides; i++) {
      const j = (i + 1) % sides;
      tv.push([i, sides + i, sides + j], [i, sides + j, j]);
      tn.push([i, sides + i, sides + j], [i, sides + j, j]);
    }
    if (caps[0]) for (let i = 0; i < sides; i++) { tv.push([2 * sides, (i + 1) % sides, i]); tn.push([2 * sides, 2 * sides, 2 * sides]); }
    if (caps[1]) for (let i = 0; i < sides; i++) { tv.push([2 * sides + 1, sides + i, sides + ((i + 1) % sides)]); tn.push([2 * sides + 1, 2 * sides + 1, 2 * sides + 1]); }
    PRISM.set(key, { ca, sa, tv, tn });
  }
  return PRISM.get(key);
}

// a tapered prism from p to c with elliptical sections (lateral half-width along unit a, depth along b): ra at p, rb at c, ext = (back, forward)
// lengthening it past its ends. Returns {tris, nrm}: smooth normals on the sides (an ellipse's, tilted by the taper), flat on the end caps.
export function prism(p, c, a, b, ra, rb, sides = SIDES, ext = [0, 0], caps = [true, true]) {
  const v = sub(c, p);
  const L = len(v);
  if (L < 1e-9) return null;
  const d = mul(v, 1 / L);
  const p0 = sub(p, mul(d, ext[0])), c0 = add(c, mul(d, ext[1]));
  const { ca, sa, tv, tn } = prismTables(sides, caps);
  const ring = (o, r) => ca.map((cc, i) => [0, 1, 2].map((k) => o[k] + r[0] * cc * a[k] + r[1] * sa[i] * b[k]));
  const ring0 = ring(p0, ra), ring1 = ring(c0, rb);
  const dd = sub(c0, p0);
  const slope = ((ra[0] + ra[1]) - (rb[0] + rb[1])) / 2 / Math.max(len(dd), 1e-9);
  const nring = (r) => ca.map((cc, i) => normed([0, 1, 2].map((k) => (cc / Math.max(r[0], 1e-6)) * a[k] + (sa[i] / Math.max(r[1], 1e-6)) * b[k] + slope * d[k])));
  const V = [...ring0, ...ring1, p0, c0];
  const N = [...nring(ra), ...nring(rb), mul(d, -1), d];
  const tris = tv.map((t) => [V[t[0]], V[t[1]], V[t[2]]]);
  const nrm = tn.map((t) => [N[t[0]], N[t[1]], N[t[2]]]);
  wind(tris, nrm);
  return { tris, nrm };
}

let UNIT_SPHERE = null;
export function unitSphere() {
  if (!UNIT_SPHERE) {
    const ring = [];
    for (let i = 0; i <= SPHERE_LAT; i++) {
      const phi = (Math.PI * i) / SPHERE_LAT;
      ring.push(Array.from({ length: SPHERE_LON }, (_, j) => [Math.sin(phi) * Math.sin((2 * Math.PI * j) / SPHERE_LON), Math.cos(phi), Math.sin(phi) * Math.cos((2 * Math.PI * j) / SPHERE_LON)]));
    }
    const tris = [];
    for (let i = 0; i < SPHERE_LAT; i++) {
      for (let j = 0; j < SPHERE_LON; j++) {
        const k = (j + 1) % SPHERE_LON;
        const a = ring[i][j], b = ring[i][k], c = ring[i + 1][k], d = ring[i + 1][j];
        if (i > 0) tris.push([a, b, d]);
        if (i < SPHERE_LAT - 1) tris.push([b, c, d]);
      }
    }
    UNIT_SPHERE = tris;
  }
  return UNIT_SPHERE;
}

// the sphere stretched to an ellipsoid (center, orientation matrix, radii): {tris, nrm, sph}, sph the unit-sphere direction of each vertex
export function ellipsoid(center, rot, radii) {
  const s = unitSphere();
  const tris = [], nrm = [], sph = [];
  for (const t of s) {
    tris.push(t.map((v) => { const q = apply(rot, [v[0] * radii[0], v[1] * radii[1], v[2] * radii[2]]); return [center[0] + q[0], center[1] + q[1], center[2] + q[2]]; }));
    nrm.push(t.map((v) => normed(apply(rot, [v[0] / radii[0], v[1] / radii[1], v[2] / radii[2]]))));
    sph.push(t.map((v) => [...v]));
  }
  wind(tris, nrm, sph);
  return { tris, nrm, sph };
}

// the nose: a cone from just inside the face (0.93 of the depth radius) to a point at 1.38 of it
function cone(center, rot, radii, sides = 8) {
  const ring = 0.17 * Math.min(radii[0], radii[1]);
  const base = Array.from({ length: sides }, (_, i) => {
    const ang = (2 * Math.PI * i) / sides;
    const q = apply(rot, [ring * Math.cos(ang), ring * Math.sin(ang), 0.93 * radii[2]]);
    return [center[0] + q[0], center[1] + q[1], center[2] + q[2]];
  });
  const ap = apply(rot, [0, 0, 1.38 * radii[2]]);
  const apex = [center[0] + ap[0], center[1] + ap[1], center[2] + ap[2]];
  const ins = apply(rot, [0, 0, 0.93 * radii[2]]);
  const inside = [center[0] + ins[0], center[1] + ins[1], center[2] + ins[2]];
  const tris = [], nrm = [];
  for (let i = 0; i < sides; i++) {
    let t = [apex, base[i], base[(i + 1) % sides]];
    let n = normed(cross(sub(t[1], t[0]), sub(t[2], t[0])));
    const mean = [0, 1, 2].map((k) => (t[0][k] + t[1][k] + t[2][k]) / 3 - inside[k]);
    if (dot(mean, n) < 0) { n = mul(n, -1); t = [t[0], t[2], t[1]]; }
    tris.push(t); nrm.push([n, n, n]);
  }
  return { tris, nrm };
}

const atLocal = (origin, rot, local) => { const q = apply(rot, local); return [origin[0] + q[0], origin[1] + q[1], origin[2] + q[2]]; };

let SOLES = new Map();
// rig.foot_sole: the mannequin's foot as the guide draws it
export function footSole(rig, body) {
  const key = JSON.stringify(body || {});
  if (!SOLES.has(key)) {
    if (SOLES.size > 64) SOLES = new Map();
    const shape = bodyShape(rig, body), h = shape.h, foot = shape.length.foot;
    const depth = solve(rig, { root: { pos: [0, 0, 0], yaw: 0 }, joints: {}, expression: '' }, body).l_ankle.pos[1];
    const toe = rig.joints.find((j) => j.name === 'l_toe');
    const k = (toe.length || [])[2];
    const tip = toe.offset[2] * h * (k ? shape.length[k] : 1) + 0.02 * h * foot;
    SOLES.set(key, { depth, heel: 0.045 * h * foot, ball: 0.7 * tip, tip });
  }
  return SOLES.get(key);
}

// One cast member posed at frame f as triangles with materials. index: its place in the cast (it picks the default colors); mouth: a lip-sync shape
// name or null; blink: its eyes are shut.
export function buildFigure(rig, member, f, index = 0, { mouth = null, blink = false } = {}) {
  const body = member.body || {};
  const height = +(body.height_m ?? 1.7);
  const pose = poseAt(member.keys || [], f);
  const world = solve(rig, pose, body);
  const shape = bodyShape(rig, body);
  const preset = (rig.body_presets || {})[body.preset || ''] || {};
  const ears = !!(body.ears ?? preset.ears ?? true);
  const pal = paletteOf(member, index);
  const rows = [];
  const material = (albedo, kind = 0, spec = 0, hair = [0, 0, 0], mouthCode = 0, shut = 0, hairSpec = 0) => {
    rows.push([albedo[0], albedo[1], albedo[2], 0, spec, kind, hair[0], hair[1], hair[2], mouthCode, shut, hairSpec]);
    return rows.length - 1;
  };
  const skin = material(pal.skin, 0, SPEC.skin);
  const bodyM = material(pal.body, 0, SPEC.body);
  const accent = pal.accent ? material(pal.accent, 0, SPEC.accent) : null;
  const shoe = material(pal.accent || pal.body.map((c) => c * SHOE_DARK), 0, SPEC.shoe);
  const sole = material(SOLE_COLOR, 0, SPEC.sole);
  const headM = material(pal.skin, 1, SPEC.skin, pal.hair, MOUTH[mouth || 'rest'] ?? 0, blink ? 1 : 0, SPEC.hair);
  const roles = { spine: bodyM, chest: bodyM, neck: bodyM, head: accent !== null ? accent : skin, shoulder: bodyM, elbow: bodyM, wrist: bodyM, hand: skin, hip: bodyM, knee: bodyM, ankle: bodyM, toe: shoe };
  const hands = pose.hands || null;
  const T = [], N = [], S = [], M = [];
  const addAll = (tris, nrm, mats, sph) => {
    for (let i = 0; i < tris.length; i++) { T.push(tris[i]); N.push(nrm[i]); S.push(sph ? sph[i] : [[0, 0, 0], [0, 0, 0], [0, 0, 0]]); M.push(Array.isArray(mats) ? mats[i] : mats); }
  };
  const handMesh = (sd) => {
    const hh = shape.h * shape.length.hand, thick = shape.girth.arm;
    const sdp = handShape((hands || {})[sd]);
    const R = world[`${sd}_wrist`].rot, wrist = world[`${sd}_wrist`].pos;
    const down = mul(col(R, 1), -1), front = col(R, 2), medial = mul(col(R, 0), sd === 'l' ? -1 : 1);
    const knuck = add(wrist, mul(down, 0.068 * hh));
    const piece = (p0, p1, a, b, r0, r1, sides = HAND_SIDES) => { const m = prism(p0, p1, a, b, r0, r1, sides); if (m) addAll(m.tris, m.nrm, skin); };
    piece(add(wrist, mul(down, 0.005 * hh)), knuck, front, medial, [0.026 * hh * thick, 0.010 * hh * thick], [0.030 * hh * thick, 0.009 * hh * thick]);
    const curl = sdp.curl.slice(1).reduce((x, y) => x + y, 0) / 4.0;
    let d = down, n = medial, p0 = knuck;
    for (const [frac, bend, w0, w1] of [[0.55, 85.0, 0.027, 0.024], [0.45, 100.0, 0.024, 0.019]]) {
      const th = ((bend * curl) * Math.PI) / 180;
      [d, n] = [add(mul(d, Math.cos(th)), mul(n, Math.sin(th))), sub(mul(n, Math.cos(th)), mul(d, Math.sin(th)))];
      const p1 = add(p0, mul(d, 0.05 * frac * hh));
      let a = cross(d, n); a = mul(a, 1 / Math.max(len(a), 1e-9));
      piece(p0, p1, a, n, [w0 * hh * thick, 0.0075 * hh * thick], [w1 * hh * thick, 0.0065 * hh * thick]);
      p0 = p1;
    }
    p0 = add(add(add(wrist, mul(down, 0.022 * hh)), mul(front, 0.024 * hh)), mul(medial, 0.006 * hh));
    d = normed(add(add(mul(down, 0.55), mul(front, 0.75)), mul(medial, 0.35)));
    n = normed(sub(medial, mul(d, dot(medial, d))));
    for (const [length, bend, r0, r1] of [[0.022, 35.0, 0.0068, 0.0064], [0.019, 45.0, 0.0064, 0.0058]]) {
      const th = ((bend * sdp.curl[0]) * Math.PI) / 180;
      [d, n] = [add(mul(d, Math.cos(th)), mul(n, Math.sin(th))), sub(mul(n, Math.cos(th)), mul(d, Math.sin(th)))];
      const p1 = add(p0, mul(d, length * hh));
      let a = cross(d, n); a = mul(a, 1 / Math.max(len(a), 1e-9));
      piece(p0, p1, a, n, [r0 * hh * thick, r0 * 0.85 * hh * thick], [r1 * hh * thick, r1 * 0.85 * hh * thick]);
      p0 = p1;
    }
  };
  for (const item of bones(rig, world, body)) {
    if (item.kind !== 'bone') {
      const e = ellipsoid(item.center, item.rot, item.radii);
      addAll(e.tris, e.nrm, headM, e.sph);
      if (ears) {
        const r = item.radii, R = item.rot, c = item.center;
        for (const sgn of [1, -1]) {
          const base = atLocal(c, R, [sgn * 0.9 * r[0], -0.05 * r[1], -0.05 * r[2]]);
          const tip = atLocal(c, R, [sgn * 1.12 * r[0], -0.05 * r[1], -0.08 * r[2]]);
          const d = normed(sub(tip, base));
          const [a, b] = frameAxis(R, d);
          const m = prism(base, tip, a, b, [0.22 * r[1], 0.12 * r[2]], [0.24 * r[1], 0.13 * r[2]], 6);
          if (m) addAll(m.tris, m.nrm, skin);
        }
      }
      const nose = cone(item.center, item.rot, item.radii);
      addAll(nose.tris, nose.nrm, skin);
      continue;
    }
    const joint = item.joint;
    const name = joint.startsWith('l_') || joint.startsWith('r_') ? joint.slice(2) : joint;
    const size = SEGMENTS[name];
    if (!size) continue;
    const parent = rig.joints.find((j) => j.name === joint).parent;
    const prot = world[parent].rot;
    if (name === 'hand') { handMesh(joint[0]); continue; }
    const [[la, da], [lb, db]] = size;
    const h = shape.h, build = shape.build;
    const [ga, gb] = girthEnds(rig, joint, shape);
    const dk = name === 'spine' || name === 'chest' || name === 'neck' ? shape.girth.depth : 1.0;
    let ra = [la * h * build * ga, da * h * ga * dk], rb = [lb * h * build * gb, db * h * gb * dk];
    let ext = [0, 0];
    let aPt = item.a, bPt = item.b;
    if (name === 'toe') {
      const sole0 = footSole(rig, body);
      const hd = sole0.depth / 2 / Math.cos(Math.PI / SIDES), td = Math.min(hd, rb[1]);
      ra = [ra[0], hd]; rb = [rb[0], td];
      aPt = atLocal(item.a, prot, [0, -sole0.depth + hd * Math.cos(Math.PI / SIDES), -sole0.heel]);
      bPt = atLocal(item.a, prot, [0, -sole0.depth + td * Math.cos(Math.PI / SIDES), sole0.tip]);
    }
    if (name === 'hip') ext = [0, 0.03 * h * shape.length.hip_width];
    const dv = sub(bPt, aPt);
    if (len(dv) < 1e-9) continue;
    const [aAxis, bAxis] = frameAxis(prot, mul(dv, 1 / len(dv)));
    const m = prism(aPt, bPt, aAxis, bAxis, ra, rb, SIDES, ext);
    if (!m) continue;
    if (name === 'toe') {   // the sole: the side facet that faces most downward
      const mats = m.tris.map(() => roles.toe);
      let best = 0, bestY = Infinity;
      for (let i = 0; i < SIDES; i++) {
        let y = 0;
        for (const t of [2 * i, 2 * i + 1]) for (const v of m.nrm[t]) y += v[1];
        if (y < bestY) { bestY = y; best = i; }
      }
      mats[2 * best] = sole; mats[2 * best + 1] = sole;
      addAll(m.tris, m.nrm, mats);
    } else addAll(m.tris, m.nrm, roles[name]);
  }
  for (const mk of member.markers || []) {
    const j = world[mk.joint];
    if (!j) continue;
    const k = shape.h / 1.7;
    const R = j.rot;
    const c = atLocal(j.pos, R, (mk.at || [0, 0, 0]).map((x) => x * k));
    let nrm = apply(R, mk.normal || [0, 0, 1]);
    const nl = len(nrm);
    if (nl < 1e-9) continue;
    nrm = mul(nrm, 1 / nl);
    const r = +(mk.size ?? 0.02) * k;
    const [a, b] = frameAxis(R, nrm);
    const m = prism(sub(c, mul(nrm, r * 0.3)), add(c, mul(nrm, r * 0.5)), a, b, [r, r], [r * 0.8, r * 0.8], 8);
    if (!m) continue;
    addAll(m.tris, m.nrm, material(lin(parse(mk.color, [1, 0, 1])), 0, SPEC.accent));
  }
  const n = T.length;
  const out = { tri: new Float64Array(n * 9), nrm: new Float64Array(n * 9), sph: new Float64Array(n * 9), mat: new Int32Array(n), table: Float32Array.from(rows.flat()), pos: world.pelvis.pos, height };
  for (let i = 0; i < n; i++) {
    for (let v = 0; v < 3; v++) for (let k = 0; k < 3; k++) { out.tri[i * 9 + v * 3 + k] = T[i][v][k]; out.nrm[i * 9 + v * 3 + k] = N[i][v][k]; out.sph[i * 9 + v * 3 + k] = S[i][v][k]; }
    out.mat[i] = M[i];
  }
  return out;
}

// ---- layout blocks as meshes (the browser draws them by triangles; animator/lit_render.py paints them as polygons and solves round ones exactly) ----
const SPHERE_BLOCK = { lat: 16, lon: 32 };
let SPHERE_MESH = null;
function sphereMesh() {
  if (!SPHERE_MESH) {
    const { lat, lon } = SPHERE_BLOCK, ring = [], tris = [];
    for (let i = 0; i <= lat; i++) {
      const phi = (Math.PI * i) / lat;
      ring.push(Array.from({ length: lon }, (_, j) => [Math.sin(phi) * Math.cos((2 * Math.PI * j) / lon), Math.cos(phi), Math.sin(phi) * Math.sin((2 * Math.PI * j) / lon)]));
    }
    for (let i = 0; i < lat; i++) for (let j = 0; j < lon; j++) {
      const k = (j + 1) % lon, a = ring[i][j], b = ring[i][k], c = ring[i + 1][k], d = ring[i + 1][j];
      if (i > 0) tris.push([a, d, b]);
      if (i < lat - 1) tris.push([b, d, c]);
    }
    SPHERE_MESH = tris;
  }
  return SPHERE_MESH;
}

// A block (a layout object at its frame) as {tri, nrm (Float64Array, T x 9), color (linear), emissive, opacity, spec, round}. boxes: flat faces; cylinders: a
// 40-sided prism, smooth sides, flat caps; spheres: an ellipsoid. rotM: the block's rotation matrix (rig3d blockMatrix).
export function buildBlock(ob, rotM) {
  const [w, h, d] = (ob.size || [1, 1, 1]).map((v) => Math.max(Math.abs(+v), 1e-3));
  const pos = ob.pos || [0, 0, 0];
  const look = blockLook(ob);
  const world = (p) => { const q = apply(rotM, p); return [pos[0] + q[0], pos[1] + q[1], pos[2] + q[2]]; };
  const nw = (n) => apply(rotM, n);
  const tris = [], nrm = [];
  const shape = ['cylinder', 'sphere'].includes(ob.shape) ? ob.shape : 'box';
  const quad = (a, b, c, e, n) => { tris.push([a, b, c], [a, c, e]); nrm.push([n, n, n], [n, n, n]); };
  if (shape === 'box') {
    const x = w / 2, z = d / 2;
    const c = [0, h].flatMap((y) => [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([sx, sz]) => world([sx * x, y, sz * z])));
    for (const [idx, n] of [[[0, 3, 2, 1], [0, -1, 0]], [[3, 2, 6, 7], [0, 0, 1]], [[0, 1, 5, 4], [0, 0, -1]], [[1, 2, 6, 5], [1, 0, 0]], [[0, 3, 7, 4], [-1, 0, 0]], [[4, 5, 6, 7], [0, 1, 0]]]) {
      quad(c[idx[0]], c[idx[1]], c[idx[2]], c[idx[3]], nw(n));
    }
  } else if (shape === 'cylinder') {
    const x = w / 2, z = d / 2, N = 40;
    const ang = (i) => (2 * Math.PI * i) / N;
    for (let i = 0; i < N; i++) {
      const j = (i + 1) % N;
      const lo = (k) => world([x * Math.cos(ang(k)), 0, z * Math.sin(ang(k))]), hi = (k) => world([x * Math.cos(ang(k)), h, z * Math.sin(ang(k))]);
      const nn = (k) => normed(nw([Math.cos(ang(k)) / x, 0, Math.sin(ang(k)) / z]));
      tris.push([lo(i), lo(j), hi(j)], [lo(i), hi(j), hi(i)]);
      nrm.push([nn(i), nn(j), nn(j)], [nn(i), nn(j), nn(i)]);
      const up = nw([0, 1, 0]), down = nw([0, -1, 0]);
      const c1 = world([0, h, 0]), c0 = world([0, 0, 0]);
      tris.push([c1, hi(j), hi(i)], [c0, lo(i), lo(j)]);
      nrm.push([up, up, up], [down, down, down]);
    }
  } else {
    const rx = w / 2, ry = h / 2, rz = d / 2;
    for (const t of sphereMesh()) {
      tris.push(t.map((v) => world([v[0] * rx, ry + v[1] * ry, v[2] * rz])));
      nrm.push(t.map((v) => normed(nw([v[0] / rx, v[1] / ry, v[2] / rz]))));
    }
  }
  wind(tris, nrm);
  const n = tris.length;
  const out = { tri: new Float64Array(n * 9), nrm: new Float64Array(n * 9), color: look.color, emissive: look.emissive, opacity: look.opacity, spec: shape === 'box' ? 0 : 0.28, round: shape !== 'box', shape, holder: ob.held?.cast_id ?? null };
  for (let i = 0; i < n; i++) for (let v = 0; v < 3; v++) for (let k = 0; k < 3; k++) { out.tri[i * 9 + v * 3 + k] = tris[i][v][k]; out.nrm[i * 9 + v * 3 + k] = nrm[i][v][k]; }
  return out;
}
