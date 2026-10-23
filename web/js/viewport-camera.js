// The shot camera as the editor views draw it: a camera body, the cone of what it sees (to the distance it is aimed at, with the
// shot frame's aspect), the floor it covers, the path it travels over the shot and where it looks; plus the guides drawn over
// the look-through view. Everything draws in "view space" like viewport-scene.js: a W x H pixel space shared with rig3d.project.
//
// The cameras of a shot. A plain shot has one staging camera (shot.camera3d); a shot that belongs to a scene shows every camera of the
// scene (scene-cams.js sceneCameras), each with its own keys in shot frames. Everything here works on a camera from shotCameras():
// {id, name, index (its color), keys, live (the cut list makes it live at the playhead), own (the shot's own camera), selected, at(f),
// deps}. The drawing below tells the live camera from the others and the picked one from the rest.
import { cameraAt, cameraBasis, project } from './rig3d.js';
import * as SC from './scene-cams.js';
import { clamp, depthOf, projPoly, projSeg, rad, v3 } from './viewport-math.js';

const LIGHT = v3.norm([-0.406, 0.767, 0.496]);   // the same light as the blocks and the pose guide
const rgba = (c, a = 1, k = 1) => `rgba(${Math.min(255, c[0] * k) | 0},${Math.min(255, c[1] * k) | 0},${Math.min(255, c[2] * k) | 0},${a})`;
const CORNERS = [[-1, 1], [1, 1], [1, -1], [-1, -1]];   // frame corners: top left, top right, bottom right, bottom left

export function shotCameras(shot, scene = null, opts = {}) {
  const cast = shot?.cast || [];
  const list = SC.sceneCameras(shot, scene, opts);
  // deps: what a camera's path depends on besides its keys. A chase or tracking key reads the cast's poses.
  const depsOf = (keys) => (keys.some((k) => k.follow || k.look_at) ? [keys, ...cast.flatMap((m) => [m.keys, m.body])] : [keys]);
  if (!list) {
    const keys = shot?.camera3d?.keys || [];
    return [{ id: 'main', name: 'Shot camera', index: 0, keys, live: true, own: true, selected: false, scene: false, at: (f) => cameraAt(shot, f), deps: depsOf(keys) }];
  }
  return list.map((c) => {
    const view = { camera3d: { keys: c.keys }, cast };
    return { ...c, at: (f) => cameraAt(view, f), deps: depsOf(c.keys) };
  });
}
export const liveCamera = (cams) => cams.find((c) => c.live) || cams[0] || null;
// The camera to look through: the picked one, else the shot's own (the one its drawings are made from).
export const lookCamera = (cams) => cams.find((c) => c.selected) || cams.find((c) => c.own) || liveCamera(cams);

// The camera's frame as points in the world: at(d, sx, sy) is the point d meters ahead of the lens, sx and sy in -1..1 across the
// frame. The field of view is vertical (docs/design.md "Staging camera projection"); `aspect` is the shot frame's width / height.
export function frameAt(cam, aspect) {
  const b = cameraBasis(cam), th = Math.tan(rad(cam.fov ?? 35) / 2);
  return { b, th, at: (d, sx, sy) => [0, 1, 2].map((i) => cam.pos[i] + b.fwd[i] * d + b.right[i] * sx * d * th * aspect + b.up[i] * sy * d * th) };
}

// How far the cone reaches: to the point the camera is aimed at, so its far end is the frame at the subject (3 to 24 m).
export const coneDepth = (cam) => clamp(v3.len(v3.sub(cam.target, cam.pos)), 3, 24);

// Sampling -----------------------------------------------------------------------------------------------
// Where the camera is over `duration` frames from frame `first` (the shot's, 0; a scene's trail starts before it, at minus the shot's
// start): every frame up to ~160 samples (every few frames beyond that), and always the keys.
export function sampleCamera(c, duration, first = 0) {
  const span = Math.max(0, duration - 1), last = first + span, step = Math.max(1, Math.ceil(span / 160));
  const frames = new Set([first, last]);
  for (let f = first; f <= last; f += step) frames.add(f);
  for (const k of c.keys) if (k.f >= first && k.f <= last) frames.add(k.f);
  return [...frames].sort((a, b) => a - b).map((f) => ({ f, ...c.at(f) }));
}

// The samples are kept until the camera's keys (or the poses a tracking camera reads) are replaced.
const memo = new Map();
function sampled(c, duration, first = 0) {
  const hit = memo.get(c.id);
  if (hit && hit.duration === duration && hit.first === first && hit.deps.length === c.deps.length && hit.deps.every((d, i) => d === c.deps[i])) return hit.pts;
  const pts = sampleCamera(c, duration, first);
  memo.set(c.id, { deps: c.deps, duration, first, pts });
  return pts;
}

// The floor under the cone ------------------------------------------------------------------------------
function clipBy(poly, s) {   // the part of a convex polygon where s(p) >= 0
  const out = [];
  for (let i = 0; i < poly.length; i++) {
    const a = poly[i], b = poly[(i + 1) % poly.length], sa = s(a), sb = s(b);
    if (sa >= 0) out.push(a);
    if ((sa >= 0) !== (sb >= 0)) out.push(v3.lerp(a, b, sa / (sa - sb)));
  }
  return out;
}

// The part of the floor (y = 0) the camera sees within `far` meters: a big square of floor clipped by the four sides of the cone,
// its far plane and its near plane. Null when none of it reaches the floor.
export function floorFootprint(cam, aspect, far) {
  const b = cameraBasis(cam), th = Math.tan(rad(cam.fov ?? 35) / 2), tw = th * aspect;
  const X = (p) => v3.dot(v3.sub(p, cam.pos), b.right), Y = (p) => v3.dot(v3.sub(p, cam.pos), b.up), Z = (p) => v3.dot(v3.sub(p, cam.pos), b.fwd);
  const R = 60, cx = cam.pos[0], cz = cam.pos[2];
  let poly = [[cx - R, 0, cz - R], [cx + R, 0, cz - R], [cx + R, 0, cz + R], [cx - R, 0, cz + R]];
  for (const s of [(p) => Z(p) * tw - X(p), (p) => Z(p) * tw + X(p), (p) => Z(p) * th - Y(p), (p) => Z(p) * th + Y(p), (p) => far - Z(p), (p) => Z(p) - 0.05]) {
    poly = clipBy(poly, s);
    if (poly.length < 3) return null;
  }
  return poly;
}

// Drawing ----------------------------------------------------------------------------------------------------
// o: {px, rgb, color, halo, live, selected, dim, far, aspect, duration, first, offset, unit}: px is the size of one screen pixel in view
// space, rgb/color the camera's color, halo the color behind its small labels, far the cone's reach, unit the camera body's size in
// meters. A camera that is not the live one is drawn fainter (dim, default one half); the picked one gets a pale outline under its
// lines. duration and first: the frames its path covers (the shot's, or the whole scene's, which starts before the shot does);
// offset: added to a key's frame in its label (the shot's start in the scene, so the labels are scene frames).
const fade = (o) => (o.live ? 1 : o.dim ?? 0.5);
const fillPoly = (g, V, pts, fill) => {
  const sp = projPoly(V.cam, V.basis, pts, V.W, V.H);
  if (!sp) return;
  g.beginPath(); sp.forEach((p, i) => (i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1]))); g.closePath(); g.fillStyle = fill; g.fill();
};

// What the camera sees, lying under the figures: the floor it covers and a light wash on the cone with the frame at its far end.
export function drawConeWash(g, V, cam, o) {
  const k = fade(o), { at } = frameAt(cam, o.aspect), w = o.live && o.multi ? 1.8 : 1;   // among several cameras the live one's floor is the strongest
  g.save();
  const foot = floorFootprint(cam, o.aspect, o.far);
  const sp = foot && projPoly(V.cam, V.basis, foot.map((p) => [p[0], 0.003, p[2]]), V.W, V.H);
  if (sp) {
    g.beginPath(); sp.forEach((p, i) => (i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1]))); g.closePath();
    g.fillStyle = rgba(o.rgb, 0.12 * k * w); g.fill();
    g.strokeStyle = rgba(o.rgb, 0.55 * k); g.lineWidth = 1.2 * o.px; g.setLineDash([5 * o.px, 4 * o.px]); g.stroke();
  }
  const far = CORNERS.map(([sx, sy]) => at(o.far, sx, sy));
  for (let i = 0; i < 4; i++) fillPoly(g, V, [cam.pos, far[i], far[(i + 1) % 4]], rgba(o.rgb, 0.045 * k * w));
  fillPoly(g, V, far, rgba(o.rgb, 0.08 * k * w));
  g.restore();
}

// The path over the shot: the camera's position as a line with an arrowhead, a fainter dotted line for where it looks, a diamond and
// a frame label on every key, and a faint aim line from each key to what it looks at.
export function drawTrail(g, V, c, o) {
  const pts = sampled(c, o.duration, o.first || 0), first = pts[0];
  const roams = pts.some((p) => v3.len(v3.sub(p.pos, first.pos)) > 0.01), aims = pts.some((p) => v3.len(v3.sub(p.target, first.target)) > 0.01);
  if (!roams && !aims && c.keys.length < 2) return;
  const k = fade(o), px = o.px;
  const seg = (a, b) => projSeg(V.cam, V.basis, a, b, V.W, V.H);
  g.save(); g.lineJoin = 'round'; g.lineCap = 'round';
  const run = (pick, style) => {
    g.beginPath();
    let pen = false;
    for (let i = 1; i < pts.length; i++) {
      const s = seg(pick(pts[i - 1]), pick(pts[i]));
      if (s) { if (!pen) g.moveTo(s[0][0], s[0][1]); g.lineTo(s[1][0], s[1][1]); pen = true; } else pen = false;
    }
    Object.assign(g, style); g.stroke();
  };
  if (aims) { g.setLineDash([2 * px, 4 * px]); run((p) => p.target, { strokeStyle: rgba(o.rgb, 0.45 * k), lineWidth: 1.1 * px }); g.setLineDash([]); }
  for (const key of c.keys) {
    const e = pts.find((p) => p.f === key.f);
    const s = e && seg(e.pos, e.target);
    if (!s) continue;
    g.beginPath(); g.moveTo(s[0][0], s[0][1]); g.lineTo(s[1][0], s[1][1]); g.strokeStyle = rgba(o.rgb, 0.22 * k); g.lineWidth = px; g.stroke();
  }
  if (roams) {
    run((p) => p.pos, { strokeStyle: rgba(o.rgb, 0.85 * k), lineWidth: 1.5 * px });
    // Arrowhead where the camera ends up, along the last visible stretch.
    for (let i = pts.length - 1; i > 0; i--) {
      const s = seg(pts[i - 1].pos, pts[i].pos);
      if (!s || Math.hypot(s[1][0] - s[0][0], s[1][1] - s[0][1]) < 0.5) continue;
      const a = Math.atan2(s[1][1] - s[0][1], s[1][0] - s[0][0]), L = 9 * px, W = 4.5 * px, [x, y] = s[1];
      g.beginPath(); g.moveTo(x, y);
      g.lineTo(x - L * Math.cos(a) + W * Math.sin(a), y - L * Math.sin(a) - W * Math.cos(a));
      g.lineTo(x - L * Math.cos(a) - W * Math.sin(a), y - L * Math.sin(a) + W * Math.cos(a));
      g.closePath(); g.fillStyle = rgba(o.rgb, 0.9 * k); g.fill();
      break;
    }
  }
  g.font = `600 ${10 * px}px system-ui, sans-serif`; g.textAlign = 'left'; g.textBaseline = 'middle';
  for (const key of c.keys) {
    const e = pts.find((p) => p.f === key.f);
    const p = e && project(V.cam, e.pos, V.W, V.H, V.basis);
    if (!p) continue;
    const r = 4 * px;
    g.beginPath(); g.moveTo(p[0], p[1] - r); g.lineTo(p[0] + r, p[1]); g.lineTo(p[0], p[1] + r); g.lineTo(p[0] - r, p[1]); g.closePath();
    g.fillStyle = rgba(o.rgb, k); g.fill(); g.strokeStyle = '#fff'; g.lineWidth = 1.2 * px; g.stroke();
    if (c.keys.length > 1) {
      const tx = p[0] + r + 3 * px, ty = p[1] - 7 * px;
      const text = `f${key.f + (o.offset || 0)}`;
      g.lineWidth = 3 * px; g.strokeStyle = o.halo; g.strokeText(text, tx, ty);
      g.fillStyle = o.color; g.fillText(text, tx, ty);
    }
  }
  g.restore();
}

// Camera-local boxes of the body, in units of u (+z is where the lens points; the lens front is z = 0, the apex of the cone).
const BODY = [
  { c: [0, 0, -0.36], h: [0.17, 0.17, 0.36], lens: true },   // lens barrel
  { c: [0, 0, -1.2], h: [0.38, 0.29, 0.48] },                // body
  { c: [0, 0.46, -1.1], h: [0.2, 0.17, 0.34] },              // film magazine on top: shows which way is up
  { c: [0, 0.02, -1.82], h: [0.11, 0.1, 0.14] },             // eyepiece
];
const BOX_FACES = [
  { n: [1, 0, 0], q: [[1, -1, -1], [1, -1, 1], [1, 1, 1], [1, 1, -1]] }, { n: [-1, 0, 0], q: [[-1, -1, 1], [-1, -1, -1], [-1, 1, -1], [-1, 1, 1]] },
  { n: [0, 1, 0], q: [[-1, 1, -1], [1, 1, -1], [1, 1, 1], [-1, 1, 1]] }, { n: [0, -1, 0], q: [[-1, -1, 1], [1, -1, 1], [1, -1, -1], [-1, -1, -1]] },
  { n: [0, 0, 1], q: [[-1, -1, 1], [1, -1, 1], [1, 1, 1], [-1, 1, 1]] }, { n: [0, 0, -1], q: [[1, -1, -1], [-1, -1, -1], [-1, 1, -1], [1, 1, -1]] },
];

// The camera itself and the edges of what it sees, over the figures: the cone's edges to the frame at the subject, the film gate near
// the lens with an up marker, the aim line and its cross, a drop line to the floor, and the body. Returns {label, box}: where to put
// the camera's name tag and the body's screen bounds, both in view space (for picking).
export function drawCone(g, V, cam, o) {
  const { b, at } = frameAt(cam, o.aspect);
  const px = o.px, k = fade(o), near = Math.min(1.1, o.far * 0.14);
  const far = CORNERS.map(([sx, sy]) => at(o.far, sx, sy)), gate = CORNERS.map(([sx, sy]) => at(near, sx, sy));
  const line = (a, c2) => { const s = projSeg(V.cam, V.basis, a, c2, V.W, V.H); if (s) { g.moveTo(s[0][0], s[0][1]); g.lineTo(s[1][0], s[1][1]); } };
  g.save(); g.lineJoin = 'round'; g.lineCap = 'round';
  if (o.selected) {   // the picked camera: a soft band of its color under its lines
    g.strokeStyle = rgba(o.rgb, 0.3 * k); g.lineWidth = 6 * px; g.beginPath();
    far.forEach((p, i) => { line(cam.pos, p); line(p, far[(i + 1) % 4]); });
    gate.forEach((p, i) => line(p, gate[(i + 1) % 4]));
    g.stroke();
  }
  g.strokeStyle = rgba(o.rgb, 0.9 * k); g.lineWidth = (o.selected ? 2 : 1.4) * px; g.beginPath();
  far.forEach((p, i) => { line(cam.pos, p); line(p, far[(i + 1) % 4]); });
  g.stroke();
  g.lineWidth = (o.selected ? 2.3 : 1.7) * px; g.beginPath();
  gate.forEach((p, i) => line(p, gate[(i + 1) % 4]));
  g.stroke();
  fillPoly(g, V, [at(near, -0.22, 1.08), at(near, 0.22, 1.08), at(near, 0, 1.36)], rgba(o.rgb, 0.95 * k));
  // Where it is aimed: a dotted line to the target with a cross on it.
  g.save(); g.setLineDash([3 * px, 4 * px]); g.globalAlpha = 0.65 * k; g.beginPath(); line(cam.pos, cam.target); g.stroke(); g.restore();
  const pt = project(V.cam, cam.target, V.W, V.H, V.basis);
  if (pt) { const r = 4.5 * px; g.strokeStyle = rgba(o.rgb, 0.95 * k); g.lineWidth = 1.5 * px; g.beginPath(); g.moveTo(pt[0] - r, pt[1]); g.lineTo(pt[0] + r, pt[1]); g.moveTo(pt[0], pt[1] - r); g.lineTo(pt[0], pt[1] + r); g.stroke(); }

  // A line down to the floor shows how high the camera stands and where.
  if (cam.pos[1] > 0.05) {
    const foot = [cam.pos[0], 0.003, cam.pos[2]];
    g.save(); g.strokeStyle = rgba(o.rgb, 0.5 * k); g.lineWidth = px; g.setLineDash([2 * px, 3 * px]); g.beginPath(); line(cam.pos, foot); g.stroke(); g.setLineDash([]);
    const ring = projPoly(V.cam, V.basis, Array.from({ length: 20 }, (_, i) => [foot[0] + 0.45 * o.unit * Math.cos((i / 20) * 6.2832), 0.003, foot[2] + 0.45 * o.unit * Math.sin((i / 20) * 6.2832)]), V.W, V.H);
    if (ring) { g.beginPath(); ring.forEach((p, i) => (i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1]))); g.closePath(); g.fillStyle = rgba(o.rgb, 0.18 * k); g.fill(); g.strokeStyle = rgba(o.rgb, 0.7 * k); g.stroke(); }
    g.restore();
  }

  // The body: boxes lit like the layout blocks, painted far to near, back faces left out.
  const u = o.unit, eye = V.cam.pos;
  const world = (l) => [0, 1, 2].map((i) => cam.pos[i] + (b.right[i] * l[0] + b.up[i] * l[1] + b.fwd[i] * l[2]) * u);
  const faces = [];
  for (const box of BODY) {
    for (const f of BOX_FACES) {
      const pts = f.q.map((q) => world([0, 1, 2].map((i) => box.c[i] + q[i] * box.h[i])));
      const n = [0, 1, 2].map((i) => b.right[i] * f.n[0] + b.up[i] * f.n[1] + b.fwd[i] * f.n[2]);
      const mid = v3.avg(pts);
      if (v3.dot(n, v3.sub(eye, mid)) <= 0) continue;
      faces.push({ pts, n, z: depthOf(V.cam, V.basis, mid), glass: box.lens && f.n[2] === 1 });
    }
  }
  faces.sort((p, q) => q.z - p.z);
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  g.strokeStyle = rgba(o.rgb, k, 0.4); g.lineWidth = 1.1 * px;
  for (const f of faces) {
    const sp = projPoly(V.cam, V.basis, f.pts, V.W, V.H);
    if (!sp) continue;
    g.beginPath(); sp.forEach((p, i) => (i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1]))); g.closePath();
    g.fillStyle = f.glass ? 'rgba(14,30,34,.92)' : rgba(o.rgb, k, 0.6 + 0.4 * Math.max(0, v3.dot(f.n, LIGHT))); g.fill(); g.stroke();
    for (const p of sp) { x0 = Math.min(x0, p[0]); y0 = Math.min(y0, p[1]); x1 = Math.max(x1, p[0]); y1 = Math.max(y1, p[1]); }
  }
  g.restore();
  const label = project(V.cam, [0, 1, 2].map((i) => cam.pos[i] + (b.up[i] * 1.05 - b.fwd[i]) * u), V.W, V.H, V.basis);
  return { label, box: x0 < x1 ? [x0, y0, x1, y1] : null };
}

// Over the look-through view: rule-of-thirds lines, the centre, and the action-safe (90 %) and title-safe (80 %) areas of the frame
// at x, y, w, h. Two strokes (light under dark) so they read over any picture.
export function drawGuides(g, x, y, w, h, o) {
  g.save();
  const lines = (stroke, width) => {
    g.strokeStyle = stroke; g.lineWidth = width; g.beginPath();
    for (const t of [1 / 3, 2 / 3]) { g.moveTo(x + w * t, y); g.lineTo(x + w * t, y + h); g.moveTo(x, y + h * t); g.lineTo(x + w, y + h * t); }
    const c = 8; g.moveTo(x + w / 2 - c, y + h / 2); g.lineTo(x + w / 2 + c, y + h / 2); g.moveTo(x + w / 2, y + h / 2 - c); g.lineTo(x + w / 2, y + h / 2 + c);
    for (const m of [0.05, 0.1]) g.rect(x + w * m, y + h * m, w * (1 - 2 * m), h * (1 - 2 * m));
    g.stroke();
  };
  g.setLineDash([5, 4]); lines('rgba(255,255,255,.7)', 2.4); lines(o.color, 1);
  g.setLineDash([]); g.font = `600 10px ${o.font}`; g.textAlign = 'left'; g.textBaseline = 'bottom';
  for (const [m, text] of [[0.05, 'action safe'], [0.1, 'title safe']]) {
    const tx = x + w * m + 4, ty = y + h * m - 3;
    g.lineWidth = 3; g.strokeStyle = 'rgba(255,255,255,.85)'; g.strokeText(text, tx, ty); g.fillStyle = o.color; g.fillText(text, tx, ty);
  }
  g.restore();
}
