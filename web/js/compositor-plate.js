// Camera-mapped plates and carry for the browser compositor: the math of docs/design.md ("Camera-mapped plates",
// "Carry") exactly as animator/compose.py has it (plate_homography, _sees_plate, _blur_times, feather_bands,
// carry_matrix). 3x3 matrices are row-major arrays of 9; the carry matrix is a canvas affine [a, b, c, d, e, f].
import { cameraAt, cameraBasis, project, evaluatePose, solve, focalPx, objectsAt, blockMatrix, faceAt, faceSimilarity, exposure } from './rig3d.js';

const mul3 = (a, b) => {
  const o = new Array(9);
  for (let r = 0; r < 3; r++) for (let c = 0; c < 3; c++) o[r * 3 + c] = a[r * 3] * b[c] + a[r * 3 + 1] * b[3 + c] + a[r * 3 + 2] * b[6 + c];
  return o;
};
const transpose3 = (m) => [m[0], m[3], m[6], m[1], m[4], m[7], m[2], m[5], m[8]];
// Inverse by cofactors; null only when the matrix is exactly singular (where numpy raises LinAlgError).
export function inv3(m) {
  const [a, b, c, d, e, f, g, h, i] = m;
  const A = e * i - f * h, B = f * g - d * i, C = d * h - e * g;
  const det = a * A + b * B + c * C;
  if (!det || !Number.isFinite(det)) return null;
  return [A, c * h - b * i, b * f - c * e, B, a * i - c * g, c * d - a * f, C, b * g - a * h, a * e - b * d].map((v) => v / det);
}

// Rows right, up, fwd of a camera: world directions -> camera coordinates (rig.camera_basis).
const axes = (cam) => { const { right, up, fwd } = cameraBasis(cam); return [...right, ...up, ...fwd]; };
// Camera coordinates -> homogeneous shot-frame pixels, and its inverse (vertical fov over the frame height, y down).
const intrinsics = (cam, W, H) => { const F = focalPx(cam, H); return [F, 0, W / 2, 0, -F, H / 2, 0, 0, 1]; };
const intrinsicsInv = (cam, W, H) => { const F = focalPx(cam, H); return [1 / F, 0, -W / (2 * F), 0, -1 / F, H / (2 * F), 0, 0, 1]; };

// H taking homogeneous shot-frame pixels seen through the staging camera `cam` to pixels of a plate (iw x ih) that was
// painted through projection.camera for the window `rect` [x, y, w, h]. A frame pixel p sees the plate only where
// (H p).z > 0. depth (meters) puts the plate on a card that far in front of its camera; without it the plate is at
// infinity. null when the camera has passed through the card.
export function plateHomography(projection, rect, iw, ih, cam, W, H) {
  const pc = projection.camera, Rp = axes(pc), Rf = axes(cam);
  const D = Number(projection.depth) || 0;
  let M;
  if (D) {
    const d = [cam.pos[0] - pc.pos[0], cam.pos[1] - pc.pos[1], cam.pos[2] - pc.pos[2]];
    const fp = Rp.slice(6, 9);
    const e = d[0] * fp[0] + d[1] * fp[1] + d[2] * fp[2];
    if (D - e <= 1e-6) return null;
    const k = 1 - e / D;
    const inner = [d[0] * fp[0] / D + k, d[0] * fp[1] / D, d[0] * fp[2] / D,
      d[1] * fp[0] / D, d[1] * fp[1] / D + k, d[1] * fp[2] / D,
      d[2] * fp[0] / D, d[2] * fp[1] / D, d[2] * fp[2] / D + k];
    M = mul3(mul3(Rp, inner), transpose3(Rf));
  } else M = mul3(Rp, transpose3(Rf));
  const [x, y, w, h] = rect;
  const A = [iw / w, 0, -x * iw / w, 0, ih / h, -y * ih / h, 0, 0, 1];
  return mul3(mul3(mul3(A, intrinsics(pc, W, H)), M), intrinsicsInv(cam, W, H));
}

// Whether any of an n x n grid of frame pixels lands on the plate (compose._sees_plate).
export function seesPlate(Hm, iw, ih, W, H, n = 17) {
  for (let j = 0; j < n; j++) {
    for (let i = 0; i < n; i++) {
      const x = (W * i) / (n - 1), y = (H * j) / (n - 1);
      const z = Hm[6] * x + Hm[7] * y + Hm[8];
      if (!(z > 1e-9)) continue;
      const u = (Hm[0] * x + Hm[1] * y + Hm[2]) / z, v = (Hm[3] * x + Hm[4] * y + Hm[5]) / z;
      if (u >= 0 && u <= iw && v >= 0 && v <= ih) return true;
    }
  }
  return false;
}

// Sample times for a mapped plate's motion blur: enough that the plate moves at most ~4 px between samples
// (compose._blur_times). The browser caps n at `cap` (the spec allows 16) to keep playback smooth.
export function blurTimes(camAt, projection, rect, iw, ih, f, shutter, W, H, cap = 8) {
  const a = f - shutter / 2, b = f + shutter / 2;
  const Ha = plateHomography(projection, rect, iw, ih, camAt(a), W, H);
  const Hb = plateHomography(projection, rect, iw, ih, camAt(b), W, H);
  let n = 16;
  const Hbi = Ha && Hb ? inv3(Hb) : null;
  if (Hbi) {
    const G = mul3(Hbi, Ha); // frame pixel at time a -> frame pixel showing the same plate point at time b
    let moved = 0, ok = true;
    for (const [x, y] of [[0, 0], [W, 0], [W, H], [0, H], [W / 2, H / 2]]) {
      const z = G[6] * x + G[7] * y + G[8];
      if (!(z > 1e-9)) { ok = false; break; }
      moved = Math.max(moved, Math.hypot((G[0] * x + G[1] * y + G[2]) / z - x, (G[3] * x + G[4] * y + G[5]) / z - y));
    }
    if (ok) {
      if (moved < 1) return [f]; // the plate hardly moves: no blur needed
      n = Math.min(16, Math.max(2, Math.ceil(moved / 4)));
    }
  }
  n = Math.min(n, cap);
  return Array.from({ length: n }, (_, i) => a + ((b - a) * i) / (n - 1));
}

// [left, top, right, bottom] feather widths (fractions of the plate's shorter side) from a number or a list
// (compose.feather_bands).
export function featherBands(feather) {
  const v = (x) => Math.max(0, Number(x) || 0);
  if (Array.isArray(feather)) return [...feather, 0, 0, 0, 0].slice(0, 4).map(v);
  return [v(feather), v(feather), v(feather), v(feather)];
}

// What to draw for a mapped plate at frame f: one homography per blur sample (null where that instant shows nothing of the
// plate; those samples still count in the average), the feather bands in plate pixels (0 = that edge does not fade) and
// `live`, whether any sample shows the plate at all. camAt(t) = the staging camera at frame t (cached by the caller).
export function platePlan(camAt, layer, iw, ih, f, W, H, cap = 8) {
  const proj = layer.projection, rect = layer.placement || [0, 0, W, H];
  const shutter = Math.max(0, Number(layer.motion_blur) || 0);
  const times = shutter > 0 ? blurTimes(camAt, proj, rect, iw, ih, f, shutter, W, H, cap) : [f];
  const homs = times.map((t) => {
    const Hm = plateHomography(proj, rect, iw, ih, camAt(t), W, H);
    return Hm && seesPlate(Hm, iw, ih, W, H) ? Hm : null;
  });
  const short = Math.min(iw, ih);
  const band = featherBands(proj.feather).map((p) => (p > 0 ? Math.max(1, p * short) : 0));
  return { homs, band, live: homs.some(Boolean) };
}

// The layers in drawing order (compose.plate_order): within the run of background layers at the bottom of the stack, the
// camera-mapped plates painted for frame f (projection.cover = [a, b] holds f) are drawn after (over) the others, so the plate
// made for this moment wins where neighboring plates overlap. Everything else keeps its order (the sort is stable).
export function plateOrder(layers, f, shot = null, rig = null) {
  let n = 0;
  while (n < layers.length && layers[n].kind === 'background') n++;
  const now = (l) => { const c = l.projection && l.projection.cover; return Array.isArray(c) && c.length > 1 && c[0] <= f && f <= c[1] ? 1 : 0; };
  const out = [...layers.slice(0, n).sort((a, b) => now(a) - now(b)), ...layers.slice(n)];
  if (shot && shot.depth_sort && rig) {   // compose.plate_order: cast and set pieces re-stacked by camera depth each frame
    const keys = depthKeys(rig, shot, f);
    const slots = out.map((l, i) => (keys.has(l.id) ? i : -1)).filter((i) => i >= 0);
    const movers = slots.map((i) => out[i]).sort((a, b) => (keys.get(b.id)[0] - keys.get(a.id)[0]) || (keys.get(a.id)[1] - keys.get(b.id)[1]));
    slots.forEach((i, k) => { out[i] = movers[k]; });
  }
  return out;
}

// compose.depth_keys: layer id -> [camera depth, tie order]; a cel by its pelvis depth less 0.25 m, its head, eyes and mouth
// after its body in that order, a set piece's cut-out by its block's nearest corner.
export function depthKeys(rig, shot, f) {
  const cam = cameraAt(shot, f), { fwd: fw } = cameraBasis(cam);   // (cameraBasis returns {right, up, fwd}, not an array)
  const depth = (p) => (p[0] - cam.pos[0]) * fw[0] + (p[1] - cam.pos[1]) * fw[1] + (p[2] - cam.pos[2]) * fw[2];
  const cast = new Map((shot.cast || []).map((c) => [c.id, c]));
  const objs = new Map(objectsAt(shot, f).map((o) => [o.id, o]));   // (a block that moves, where it is at f)
  const out = new Map();
  for (const l of shot.layers || []) {
    if (l.kind === 'cel' && cast.has(l.cast_id)) {
      const m = cast.get(l.cast_id);
      const w = solve(rig, evaluatePose(m.keys || [], f), m.body || {});
      out.set(l.id, [depth(w.pelvis.pos) - 0.25, { head: 1, eyes: 2, mouth: 3 }[l.part] || 0]);   // a head after its body, then the eyes, then the mouth
    } else if (l.kind === 'image' && objs.has(l.object_id)) {
      const o = objs.get(l.object_id), [sx, sy, sz] = o.size, R = blockMatrix(o);
      let best = Infinity;
      for (const dx of [-sx / 2, sx / 2]) for (const dy of [0, sy]) for (const dz of [-sz / 2, sz / 2]) {
        best = Math.min(best, depth([0, 1, 2].map((i) => o.pos[i] + R[i][0] * dx + R[i][1] * dy + R[i][2] * dz)));
      }
      out.set(l.id, [best, 0]);
    }
  }
  return out;
}

// The torso of a cast member (the midpoint of its pelvis and neck) as the staging camera sees it at d and at f -> the
// similarity that carries a drawing made for frame d to frame f (compose.carry_matrix): the torso center moves to where it
// projects at f, the drawing scales with the change in pixels per meter at the torso's depth (focal length over depth) and
// turns with the projected spine, unless the spine is foreshortened at either frame (shorter than half its unforeshortened
// length), where its angle means little. Returns a canvas affine [a, b, c, d, e, f] or null (the torso is behind the camera).
export function carryMatrix(rig, shot, member, d, f, W, H) {
  if (!rig || !member) return null;
  const out = [];
  for (const t of [d, f]) {
    const cam = cameraAt(shot, t), basis = cameraBasis(cam);
    const world = solve(rig, evaluatePose(member.keys || [], t), member.body || {});
    if (!world.pelvis || !world.neck) return null;
    const a = world.pelvis.pos, b = world.neck.pos;
    const c = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2];
    const pc = project(cam, c, W, H, basis);
    if (!pc) return null;
    const pa = project(cam, a, W, H, basis), pb = project(cam, b, W, H, basis);
    const ppm = focalPx(cam, H) / Math.max(pc[2], 1e-4);   // pixels per meter at the torso's depth
    let spine = null;
    if (pa && pb) {
      const full = Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]) * ppm;
      const vx = pb[0] - pa[0], vy = pb[1] - pa[1];
      if (full > 1 && Math.hypot(vx, vy) >= 0.5 * full) spine = Math.atan2(vy, vx);
    }
    out.push([pc[0], pc[1], ppm, spine]);
  }
  const [[cx0, cy0, p0, s0], [cx1, cy1, p1, s1]] = out;
  const k = Math.min(4, Math.max(0.25, p1 / p0));
  const th = s0 !== null && s1 !== null ? s1 - s0 : 0;
  const c = Math.cos(th) * k, s = Math.sin(th) * k;
  // C = T(c_f) . [[c, -s], [s, c]] . T(-c_d)
  return [c, s, -s, c, cx1 - (c * cx0 - s * cy0), cy1 - (s * cx0 + c * cy0)];
}

// compose.face_matrix: the similarity (a canvas affine [a, b, c, d, e, f]) that carries a face part (eyes, mouth) drawn for frame d to
// frame f by the rig's head alone: from the part's face frame at d onto its face frame at f (rig3d.js faceSimilarity). Returns null
// when the part is behind the camera at d or f. (A part with a head or whole-figure layer under it is placed by faceGlue.)
export function faceMatrix(rig, shot, member, part, d, f, W, H) {
  const a = faceAt(rig, shot, member, part, d, W, H), b = faceAt(rig, shot, member, part, f, W, H);
  return a && b ? faceSimilarity(a.frame, b.frame) : null;
}

// Canvas affines [a, b, c, d, e, f]: the product p . q (q first) and the inverse.
const IDENT = [1, 0, 0, 1, 0, 0];
const mulA = (p, q) => [p[0] * q[0] + p[2] * q[1], p[1] * q[0] + p[3] * q[1], p[0] * q[2] + p[2] * q[3], p[1] * q[2] + p[3] * q[3],
  p[0] * q[4] + p[2] * q[5] + p[4], p[1] * q[4] + p[3] * q[5] + p[5]];
function invA(m) {
  const det = m[0] * m[3] - m[1] * m[2], a = m[3] / det, b = -m[1] / det, c = -m[2] / det, d = m[0] / det;
  return [a, b, c, d, -(a * m[4] + c * m[5]), -(b * m[4] + d * m[5])];
}

// compose.face_glue: where a face part's drawing goes at frame f, glued to the base drawing (the head layer's, else the whole figure's)
// that shows, not to the rig's head. h(x) is the frame of the base drawing shown at x (`hf` = h(f); `on` = h(d), the drawing the part was
// drawn on), C(h -> x) the transform that drawing gets at x (carryMatrix when the base layer carries, else the identity), FS the rig's face
// similarity between the face frames of two frames:  M(f) = C(h(f) -> f) . FS(face(h(d)) -> face(h(f))) . C(h(d) -> d)^-1.
// FS is the identity when h(f) = h(d): a head drawing that holds keeps the part where it was drawn on it. With no base drawing (null for
// `hf`, or for `on`) the rig's head stands in for it. Returns a canvas affine, or null when the part is behind the camera.
export function faceGlue(rig, shot, member, part, base, on, hf, d, f, W, H) {
  const ho = on == null ? d : on, hx = hf == null ? f : hf, carries = !!(base && base.carry);
  const carried = (h, x) => (!carries || h === x ? IDENT : carryMatrix(rig, shot, member, h, x, W, H) || IDENT);
  let FS = IDENT;
  if (ho !== hx) {
    const a = faceAt(rig, shot, member, part, ho, W, H), b = faceAt(rig, shot, member, part, hx, W, H);
    if (!a || !b) return null;
    FS = faceSimilarity(a.frame, b.frame);
  }
  return mulA(mulA(carried(hx, f), FS), invA(carried(ho, d)));
}

// compose.face_stand: what a face layer's drawing (made for frame d, on the base drawing of frame `on`, else the one that shows at d) does at frame f: null when the
// face is turned away from the lens (as the base drawing that shows has it, else as the rig's head); else {hf, matrix, clip}: the frame of the
// base drawing that shows, the glue, and the base layer the part is cut to (null when no drawing of it shows, it is hidden, or in the animatic
// where the mannequin stands in for a base drawing that strays from the rig). bframes: the sorted frames of the base layer with pixels.
export function faceStand(rig, shot, member, layer, base, bframes, d, on, f, W, H, animatic) {
  let hf = base ? exposure(bframes, f, base.cycle) : null;
  if (on == null && base) on = exposure(bframes, d, base.cycle);   // a drawing that does not say what it was drawn on: what shows at d
  if (hf != null && animatic && hf !== f && base.cast_id && isStale(rig, shot, member, base, hf, f, W, H)) hf = null;
  const v = faceAt(rig, shot, member, layer.part, hf == null ? f : hf, W, H);
  if (!v || v.seen < rig.face.seen) return null;
  const matrix = faceGlue(rig, shot, member, layer.part, base, on, hf, d, f, W, H);
  return matrix ? { hf, matrix, clip: hf != null && base.visible !== false ? base : null } : null;
}

// compose._stale: a held drawing whose joints (carried to f) stray from the rig's by more than STALE_POSE of the height
// those joints span at f is not shown in the animatic (the mannequin stands in while in-betweens are being drawn).
export const STALE_POSE = 0.12;
const STALE_JOINTS = ['head', 'l_wrist', 'r_wrist', 'l_elbow', 'r_elbow', 'l_knee', 'r_knee', 'l_ankle', 'r_ankle'];
export function isStale(rig, shot, member, layer, d, f, W, H) {
  if (!rig || !member) return false;
  const joints = (t) => {
    const cam = cameraAt(shot, t), basis = cameraBasis(cam);
    const w = solve(rig, evaluatePose(member.keys || [], t), member.body || {});
    const out = new Map();
    for (const j of STALE_JOINTS) { const p = w[j] && project(cam, w[j].pos, W, H, basis); if (p) out.set(j, [p[0], p[1]]); }
    return out;
  };
  const a = joints(d), b = joints(f);
  if (b.size < 2) return false;
  const C = layer.carry ? carryMatrix(rig, shot, member, d, f, W, H) : null;
  const ys = [...b.values()].map((p) => p[1]);
  const h = Math.max(1, Math.max(...ys) - Math.min(...ys));
  let err = 0;
  for (const [j, [x0, y0]] of a) {
    const q = b.get(j);
    if (!q) continue;
    let x = x0, y = y0;
    if (C) { x = C[0] * x0 + C[2] * y0 + C[4]; y = C[1] * x0 + C[3] * y0 + C[5]; }
    err = Math.max(err, Math.hypot(x - q[0], y - q[1]) / h);
  }
  return err > STALE_POSE;
}
