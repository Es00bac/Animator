// Small 3D helpers for the rig viewport. The projection itself comes from rig3d.js (project,
// cameraBasis, focalPx); this file adds what a free orbit camera and picking need: orbit
// parameters, near-plane clipping and pixel rays.
import { cameraBasis, focalPx, project } from './rig3d.js';

export const rad = (d) => (d * Math.PI) / 180;
export const deg = (r) => (r * 180) / Math.PI;
export const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
export const v3 = {
  add: (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]],
  sub: (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]],
  mul: (a, k) => [a[0] * k, a[1] * k, a[2] * k],
  dot: (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2],
  cross: (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]],
  len: (a) => Math.hypot(a[0], a[1], a[2]),
  norm: (a) => { const n = Math.hypot(a[0], a[1], a[2]) || 1; return [a[0] / n, a[1] / n, a[2] / n]; },
  lerp: (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t],
  avg: (pts) => { const n = pts.length; return [0, 1, 2].map((i) => pts.reduce((s, p) => s + p[i], 0) / n); },
};

// Orbit camera: look at `target` from `dist` meters away. az 0 = camera on +Z (like the default
// staging camera), positive az swings it toward +X; el is degrees above the floor.
export function orbitCamera(o, fov = 40) {
  const az = rad(o.az), el = rad(o.el);
  const dir = [Math.cos(el) * Math.sin(az), Math.sin(el), Math.cos(el) * Math.cos(az)];
  return { pos: v3.add(o.target, v3.mul(dir, o.dist)), target: o.target.slice(), fov };
}

// Meters per pixel at the orbit target (for panning).
export function metersPerPixel(o, fov, H) { return (2 * o.dist * Math.tan(rad(fov) / 2)) / H; }

export function panOrbit(o, fov, H, dx, dy) {
  const cam = orbitCamera(o, fov);
  const b = cameraBasis(cam);
  const k = metersPerPixel(o, fov, H);
  o.target = v3.add(o.target, v3.add(v3.mul(b.right, -dx * k), v3.mul(b.up, dy * k)));
}

// Distance and target that keep a set of world points in view.
export function fitPoints(points, fov, aspect, margin = 0.95) {
  if (!points.length) return { target: [0, 0.9, 0], dist: 7 };
  const lo = [0, 1, 2].map((i) => Math.min(...points.map((p) => p[i])));
  const hi = [0, 1, 2].map((i) => Math.max(...points.map((p) => p[i])));
  const target = [0, 1, 2].map((i) => (lo[i] + hi[i]) / 2);
  const radius = Math.max(0.8, Math.hypot(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) / 2);
  const half = Math.min(rad(fov) / 2, Math.atan(Math.tan(rad(fov) / 2) * aspect));
  return { target, dist: clamp((radius * margin) / Math.sin(half), 2.5, 40) };
}

const depthOf = (cam, basis, p) => (p[0] - cam.pos[0]) * basis.fwd[0] + (p[1] - cam.pos[1]) * basis.fwd[1] + (p[2] - cam.pos[2]) * basis.fwd[2];
export { depthOf };

// Project a segment, clipping it to the camera's near plane first. Returns [[x,y,z],[x,y,z]] or null.
export function projSeg(cam, basis, a, b, W, H, near = 0.05) {
  const za = depthOf(cam, basis, a), zb = depthOf(cam, basis, b);
  if (za < near && zb < near) return null;
  let A = a, B = b;
  if (za < near) A = v3.lerp(a, b, (near - za) / (zb - za));
  else if (zb < near) B = v3.lerp(b, a, (near - zb) / (za - zb));
  const pa = project(cam, A, W, H, basis), pb = project(cam, B, W, H, basis);
  return pa && pb ? [pa, pb] : null;
}

// Clip a world-space polygon to the near plane (Sutherland-Hodgman against one plane).
export function clipPoly(cam, basis, pts, near = 0.05) {
  const out = [];
  for (let i = 0; i < pts.length; i++) {
    const a = pts[i], b = pts[(i + 1) % pts.length];
    const da = depthOf(cam, basis, a) - near, db = depthOf(cam, basis, b) - near;
    if (da >= 0) out.push(a);
    if ((da >= 0) !== (db >= 0)) out.push(v3.lerp(a, b, da / (da - db)));
  }
  return out;
}

export function projPoly(cam, basis, pts, W, H) {
  const clipped = clipPoly(cam, basis, pts);
  if (clipped.length < 3) return null;
  const out = clipped.map((p) => project(cam, p, W, H, basis));
  return out.every(Boolean) ? out : null;
}

// Ray through a pixel of a W x H view, and its hit with the horizontal plane y = `y`.
export function floorHit(cam, basis, px, py, W, H, y = 0) {
  const focal = focalPx(cam, H);
  const dx = (px - W / 2) / focal, dy = -(py - H / 2) / focal;
  const d = [0, 1, 2].map((i) => basis.right[i] * dx + basis.up[i] * dy + basis.fwd[i]);
  if (Math.abs(d[1]) < 1e-6) return null;
  const t = (y - cam.pos[1]) / d[1];
  if (t <= 0) return null;
  return [cam.pos[0] + d[0] * t, y, cam.pos[2] + d[2] * t];
}

// Convex hull (monotone chain) of 2D points, for picking blocks.
export function hull(points) {
  const p = points.slice().sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  if (p.length < 3) return p;
  const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
  const lower = [], upper = [];
  for (const q of p) { while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], q) <= 0) lower.pop(); lower.push(q); }
  for (const q of p.slice().reverse()) { while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], q) <= 0) upper.pop(); upper.push(q); }
  return lower.slice(0, -1).concat(upper.slice(0, -1));
}

export function inPoly(pt, poly) {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i], [xj, yj] = poly[j];
    if ((yi > pt[1]) !== (yj > pt[1]) && pt[0] < ((xj - xi) * (pt[1] - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

export function distToSegment(px, py, ax, ay, bx, by) {
  const dx = bx - ax, dy = by - ay;
  const t = dx || dy ? clamp(((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy), 0, 1) : 0;
  return Math.hypot(px - (ax + dx * t), py - (ay + dy * t));
}
