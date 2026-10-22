// The maths of the composite's transform gizmo (stage-gizmo.js; no DOM here). docs/design.md "Layer placement" and "Camera move":
//   final = T(shake) . M_cam . M_layer . C . (the picture)         M_layer = T(W/2 + x, H/2 + y) . A . T(-ax w, -ay h)
//   A     = R(rotation) . K(skew_x, skew_y) . S(scale_x fit, scale_y fit)
// Write u for a point of the picture after the carry C ("image space"), p for where the layer puts it, before the camera ("layer
// space"): p = (W/2 + x, H/2 + y) + A (u - a), a = (ax w, ay h). The camera move and shake `outer` = T(shake) . M_cam is the one
// matrix between layer space and the composition, so a pointer in the composition is taken into layer space by outer^-1 and
// every handle of the gizmo is dragged there. The camera's zoom, roll and the layer's parallax therefore never need a case of
// their own, and the handles are where the picture is drawn.
//
// A handle drag changes the transform values, and x and y with them, so that one chosen point of the picture stays where it
// was in layer space (the pivot): the opposite corner or edge for scale and skew, the center of the picture for rotate. That
// is how a layer scales or turns about its own corner or center without the layer's `anchor` being touched.
import { mul, R, K, S, apply } from './compositor.js';
import { invert } from './compositor-hit.js';

export const PROPS = ['x', 'y', 'scale_x', 'scale_y', 'rotation', 'skew_x', 'skew_y'];
export const MIN_SCALE = 0.02;   // a drag never squashes a layer below 2 % of its size, nor flips it
export const MAX_SKEW = 80;      // degrees
const DEG = 180 / Math.PI;
const lin = (m, x, y) => [m[0] * x + m[2] * y, m[1] * x + m[3] * y];
const linear = (v, fit) => mul(mul(R(v.rotation), K(v.skew_x, v.skew_y)), S(v.scale_x * fit, v.scale_y * fit));
const sub = (p, q) => [p[0] - q[0], p[1] - q[1]];
const OPPOSITE = { nw: 'se', n: 's', ne: 'sw', e: 'w', se: 'nw', s: 'n', sw: 'ne', w: 'e' };
export const CORNERS = ['nw', 'ne', 'se', 'sw'];
export const EDGES = ['n', 'e', 's', 'w'];

// The handles of a picture box as points of image space (the carry applied): corners, edge midpoints and the center `c`.
export function imagePoints(place) {
  const [bx, by, bw, bh] = place.box, C = place.carry;
  const at = (x, y) => (C ? apply(C, x, y) : [x, y]);
  const x1 = bx + bw, y1 = by + bh, xm = bx + bw / 2, ym = by + bh / 2;
  return { nw: at(bx, by), n: at(xm, by), ne: at(x1, by), e: at(x1, ym), se: at(x1, y1), s: at(xm, y1), sw: at(bx, y1), w: at(bx, ym), c: at(xm, ym) };
}

// Layer space and composition position of a point of image space, for the transform values v.
export function toLayer(place, v, u) {
  const d = lin(linear(v, place.fit), u[0] - place.anchor[0] * place.w, u[1] - place.anchor[1] * place.h);
  return [place.W / 2 + v.x + d[0], place.H / 2 + v.y + d[1]];
}
export const toComp = (place, v, u) => apply(place.outer, ...toLayer(place, v, u));

// Where the gizmo's parts are in composition pixels for values v (default: the values the layer was drawn with): the 8 handles and
// `c`, the quad (nw, ne, se, sw) and the rotate handle `rot`, `reach` composition pixels out from the middle of the top edge.
export function shape(place, v = place.v, reach = 0) {
  const pts = {};
  for (const [k, u] of Object.entries(imagePoints(place))) pts[k] = toComp(place, v, u);
  const out = sub(pts.n, pts.c), len = Math.hypot(out[0], out[1]) || 1;
  return { pts, quad: CORNERS.map((k) => pts[k]), rot: [pts.n[0] + (out[0] / len) * reach, pts.n[1] + (out[1] / len) * reach] };
}

// Keep the image point `u` at layer position `p` for values v1 by moving x and y.
function pin(place, v1, u, p) {
  const d = lin(linear(v1, place.fit), u[0] - place.anchor[0] * place.w, u[1] - place.anchor[1] * place.h);
  v1.x = p[0] - place.W / 2 - d[0];
  v1.y = p[1] - place.H / 2 - d[1];
  return v1;
}

// A drag begins at composition pixel `down` with the values the layer was drawn with. Returns the session the solvers below use.
export function begin(place, down) {
  const inv = invert(place.outer);
  if (!inv) return null;
  return { place, v0: { ...place.v }, inv, pts: imagePoints(place), downComp: down, down: apply(inv, down[0], down[1]), turn: 0, last: null };
}
const layerAt = (s, p) => apply(s.inv, p[0], p[1]);
// The layer-space position the grabbed handle should have: where it was, moved as far as the pointer has moved.
const follow = (s, handle, now) => {
  const h = toLayer(s.place, s.v0, s.pts[handle]), a = layerAt(s, now);
  return [h[0] + a[0] - s.down[0], h[1] + a[1] - s.down[1]];
};

// Move: x and y change by the pointer's travel, taken into layer space. `axis` (Shift) holds the move to the dominant direction on screen.
export function move(s, now, { axis = false } = {}) {
  let dx = now[0] - s.downComp[0], dy = now[1] - s.downComp[1];
  if (axis) { if (Math.abs(dx) >= Math.abs(dy)) dy = 0; else dx = 0; }
  const d = lin(s.inv, dx, dy);
  return { ...s.v0, x: s.v0.x + d[0], y: s.v0.y + d[1] };
}

// A scale that never flips and never collapses: keeps the sign of the old value.
function keepSide(next, old) {
  const side = old < 0 ? -1 : 1;
  return Math.sign(next) === side ? side * Math.max(Math.abs(next), MIN_SCALE) : side * MIN_SCALE;
}

// Scale by dragging `handle` to the pointer. A corner scales both axes by one factor (`free`, Shift: each axis on its own), an edge
// scales its own axis; the pivot is the opposite corner or edge, or the center with `center` (Alt).
export function scale(s, handle, now, { free = false, center = false } = {}) {
  const { place, v0 } = s;
  const hu = s.pts[handle], ou = center ? s.pts.c : s.pts[OPPOSITE[handle]];
  const po = toLayer(place, v0, ou);
  const t = sub(follow(s, handle, now), po);               // the handle's new offset from the pivot, in layer space
  const d0 = sub(hu, ou);                                  // ... and its old one in image space
  const v1 = { ...v0 };
  if (CORNERS.includes(handle) && !free) {
    const m0 = lin(linear(v0, place.fit), d0[0], d0[1]);
    const k = (m0[0] * t[0] + m0[1] * t[1]) / ((m0[0] * m0[0] + m0[1] * m0[1]) || 1);
    v1.scale_x = keepSide(v0.scale_x * k, v0.scale_x);
    v1.scale_y = keepSide(v0.scale_y * k, v0.scale_y);
  } else {
    const rk = invert(mul(R(v0.rotation), K(v0.skew_x, v0.skew_y)));
    if (!rk) return v1;
    const r = lin(rk, t[0], t[1]);                         // = (scale_x fit d0.x, scale_y fit d0.y) once the drag is applied
    const horizontal = !EDGES.includes(handle) || handle === 'e' || handle === 'w';
    const vertical = !EDGES.includes(handle) || handle === 'n' || handle === 's';
    if (horizontal && Math.abs(d0[0]) > 1e-9) v1.scale_x = keepSide(r[0] / (place.fit * d0[0]), v0.scale_x);
    if (vertical && Math.abs(d0[1]) > 1e-9) v1.scale_y = keepSide(r[1] / (place.fit * d0[1]), v0.scale_y);
  }
  return pin(place, v1, ou, po);
}

// Rotate about the center of the picture by the angle the pointer has turned about it (Shift: in steps of 15 degrees).
export function rotate(s, now, { snap = false } = {}) {
  const { place, v0 } = s;
  const pc = toLayer(place, v0, s.pts.c), p = layerAt(s, now);
  const a0 = Math.atan2(s.down[1] - pc[1], s.down[0] - pc[0]), a1 = Math.atan2(p[1] - pc[1], p[0] - pc[0]);
  // the turn is summed in small steps, so it can pass half a revolution
  let step = a1 - (s.last ?? a0);
  step -= Math.round(step / (2 * Math.PI)) * 2 * Math.PI;
  s.turn += step; s.last = a1;
  let rotation = v0.rotation + s.turn * DEG;
  if (snap) rotation = Math.round(rotation / 15) * 15;
  return pin(place, { ...v0, rotation }, s.pts.c, pc);
}

// Slant by dragging an edge sideways (Ctrl): the top and bottom edges change skew_x, the left and right edges skew_y; the opposite edge stays.
// With d0 the edge's offset from the pivot in image space, the drag asks for  R K S d0 = t,  so the offset with the rotation taken
// out is  r = (sx fit d0x + tan(skew_x) sy fit d0y,  tan(skew_y) sx fit d0x + sy fit d0y).
export function skew(s, handle, now) {
  const { place, v0 } = s;
  const hu = s.pts[handle], ou = s.pts[OPPOSITE[handle]], po = toLayer(place, v0, ou);
  const back = invert(R(v0.rotation)), t = sub(follow(s, handle, now), po);
  const r = lin(back, t[0], t[1]);
  const d0 = sub(hu, ou), sx = v0.scale_x * place.fit * d0[0], sy = v0.scale_y * place.fit * d0[1];
  const v1 = { ...v0 }, limit = Math.tan(MAX_SKEW / DEG);
  const slant = (num, den) => Math.atan(Math.max(-limit, Math.min(limit, num / den))) * DEG;
  if (handle === 'n' || handle === 's') {
    if (Math.abs(sy) > 1e-9) v1.skew_x = slant(r[0] - sx, sy);
  } else if (handle === 'e' || handle === 'w') {
    if (Math.abs(sx) > 1e-9) v1.skew_y = slant(r[1] - sy, sx);
  }
  return pin(place, v1, ou, po);
}

// ---- Values -----------------------------------------------------------------------------------------------------------------
const EPS = { x: 0.005, y: 0.005, scale_x: 5e-4, scale_y: 5e-4, rotation: 0.005, skew_x: 0.005, skew_y: 0.005 };
const DECIMALS = { x: 2, y: 2, scale_x: 3, scale_y: 3, rotation: 2, skew_x: 2, skew_y: 2 };
export const tidy = (prop, v) => { const k = 10 ** DECIMALS[prop]; return Math.round(v * k) / k + 0; };   // + 0: never -0

// The props a drag changed, as [prop, tidied value]: what goes to the studio as keys.
export function changed(v0, v1) {
  return PROPS.filter((p) => Math.abs(v1[p] - v0[p]) > EPS[p]).map((p) => [p, tidy(p, v1[p])]);
}
