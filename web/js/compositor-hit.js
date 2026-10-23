// Where each drawn layer landed on the composite, for clicking on the picture and for the transform gizmo (stage-gizmo.js).
// compositor.js calls recordPlacement() for every layer it draws; the entry of render()'s report then carries
//   M      the matrix the layer's picture was drawn with (picture pixels -> composition pixels: camera move, shake, the layer's
//          transform and carry, exactly as drawLayer built it),
//   quad   the four corners of the picture's box through M (top-left, top-right, bottom-right, bottom-left),
//   place  what the gizmo needs to turn a drag back into transform values (gizmo-math.js), and
//   hit(x, y, tol)  whether a composition point (with a click tolerance in composition pixels) lies on pixels of the layer:
//          the picture's alpha, read by painting the layer's own source into a few-pixel canvas, so it is the picture the
//          compositor draws (the drawing held for this frame, a placed window, the mannequin stand-in); for a vector layer the
//          shapes themselves; for a re-projected plate or a holdout its box.
// Nothing here draws on the composite.
import { numAt, points, fontCss, plainText, BASELINE_EM } from './stage-vector.js';

const ALPHA_MIN = 24;            // of 255: an anti-aliased edge counts, a faint haze does not
const MAX_PROBE = 10;            // largest click tolerance, in picture pixels
export const MIN_SEEN = 0.02;    // a layer fainter than this (layer opacity x keyed opacity) cannot be clicked
const hasOwn = (o, k) => Object.prototype.hasOwnProperty.call(o, k);

// ---- Affine matrices [a, b, c, d, e, f] (canvas order), as in compositor.js -------------------------------------------
export const applyM = (m, x, y) => [m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]];
export function invert(m) {
  const det = m[0] * m[3] - m[1] * m[2];
  if (!det || !Number.isFinite(det)) return null;
  const a = m[3] / det, b = -m[1] / det, c = -m[2] / det, d = m[0] / det;
  return [a, b, c, d, -(a * m[4] + c * m[5]), -(b * m[4] + d * m[5])];
}
export const boxCorners = ([x, y, w, h]) => [[x, y], [x + w, y], [x + w, y + h], [x, y + h]];
export const quadOf = (M, box) => boxCorners(box).map(([x, y]) => applyM(M, x, y));
// Composition pixels per picture pixel along the picture's x axis, for sizing a click tolerance.
const sizeOf = (M) => Math.sqrt(Math.abs(M[0] * M[3] - M[1] * M[2])) || 1;

// ---- Shapes of a vector layer -------------------------------------------------------------------------------------------
function distSeg2(px, py, ax, ay, bx, by) {
  const dx = bx - ax, dy = by - ay, len = dx * dx + dy * dy;
  const t = len ? Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / len)) : 0;
  const qx = ax + t * dx - px, qy = ay + t * dy - py;
  return qx * qx + qy * qy;
}
function nearLine(pts, px, py, d, closed) {
  const d2 = d * d;
  for (let i = 0; i + 1 < pts.length; i++) if (distSeg2(px, py, pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]) <= d2) return true;
  if (closed && pts.length > 2) { const a = pts[pts.length - 1], b = pts[0]; if (distSeg2(px, py, a[0], a[1], b[0], b[1]) <= d2) return true; }
  return false;
}
// Even-odd rule over any number of closed outlines.
export function inside(outlines, px, py) {
  let odd = false;
  for (const pts of outlines) {
    for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) {
      const [xi, yi] = pts[i], [xj, yj] = pts[j];
      if ((yi > py) !== (yj > py) && px < ((xj - xi) * (py - yi)) / (yj - yi) + xi) odd = !odd;
    }
  }
  return odd;
}
// The outlines of a path's commands, curves cut into short straight pieces.
function flatten(commands) {
  const subs = [];
  let cur = null, x = 0, y = 0;
  for (const cmd of commands || []) {
    const op = String(cmd[0]).toUpperCase(), a = cmd.slice(1).map(Number);
    if (op === 'M') { cur = [[a[0], a[1]]]; subs.push(cur); [x, y] = a; continue; }
    if (!cur) continue;
    if (op === 'L') { cur.push([a[0], a[1]]); [x, y] = a; }
    else if (op === 'Q') {
      for (let i = 1; i <= 10; i++) { const t = i / 10, u = 1 - t; cur.push([u * u * x + 2 * u * t * a[0] + t * t * a[2], u * u * y + 2 * u * t * a[1] + t * t * a[3]]); }
      x = a[2]; y = a[3];
    } else if (op === 'C') {
      for (let i = 1; i <= 12; i++) {
        const t = i / 12, u = 1 - t, b0 = u * u * u, b1 = 3 * u * u * t, b2 = 3 * u * t * t, b3 = t * t * t;
        cur.push([b0 * x + b1 * a[0] + b2 * a[2] + b3 * a[4], b0 * y + b1 * a[1] + b2 * a[3] + b3 * a[5]]);
      }
      x = a[4]; y = a[5];
    }
  }
  return subs.filter((p) => p.every((q) => Number.isFinite(q[0]) && Number.isFinite(q[1])));
}
let measureCtx = null;
function textBox(s, n) {
  const size = Math.max(1, Math.round(n('font_size', 48)));
  const align = ['left', 'center', 'right'].includes(s.align) ? s.align : 'left';
  const lines = String(s.text ?? '').split('\n');
  measureCtx = measureCtx || document.createElement('canvas').getContext('2d');
  measureCtx.font = fontCss(s, size);
  plainText(measureCtx);
  const w = Math.max(1, ...lines.map((l) => measureCtx.measureText(l).width)), h = lines.length * size * 1.2;
  const x = n('x', 0), y = n('y', 0) - (s.baseline ? size * BASELINE_EM : 0);   // the middle of a line that stands on its baseline
  return [align === 'center' ? x - w / 2 : align === 'right' ? x - w : x, y - h / 2, w, h];
}
const inBox = ([x, y, w, h], px, py, pad) => px >= Math.min(x, x + w) - pad && px <= Math.max(x, x + w) + pad && py >= Math.min(y, y + h) - pad && py <= Math.max(y, y + h) + pad;

// Whether the point (px, py) of the layer's picture (frame pixels) is on shape `s` at frame f; `r` widens the shape by the click tolerance.
// Rain and speed lines are textures with no body to click on, so they are never hit (pick such a layer in the palette).
export function shapeHit(s, f, px, py, r, W = 1920, H = 1080) {
  const n = (name, d) => numAt(s, name, d, f);
  const stroke = hasOwn(s, 'stroke') ? s.stroke : (s.type === 'line' || ((s.type === 'polyline' || s.type === 'path') && !s.fill) ? '#ffffff' : null);
  const half = (stroke ? Math.max(0, n('stroke_width', 4)) : 0) / 2 + r;
  const filled = hasOwn(s, 'fill') ? !!s.fill : true;
  switch (s.type) {
    case 'rect': {
      const box = [n('x', 0), n('y', 0), n('w', 0), n('h', 0)];
      if (!inBox(box, px, py, half)) return false;
      if (filled) return true;
      const [x, y, w, h] = box;   // hollow: only the outline band
      return px < Math.min(x, x + w) + 2 * half || px > Math.max(x, x + w) - 2 * half || py < Math.min(y, y + h) + 2 * half || py > Math.max(y, y + h) - 2 * half;
    }
    case 'ellipse': {
      const cx = n('cx', 0), cy = n('cy', 0), rx = Math.abs(n('rx', 0)), ry = Math.abs(n('ry', 0));
      const d = (a, b) => (a > 0 && b > 0 ? ((px - cx) / a) ** 2 + ((py - cy) / b) ** 2 : Infinity);
      if (d(rx + half, ry + half) > 1) return false;
      return filled || d(rx - half, ry - half) >= 1;
    }
    case 'polygon': case 'line': case 'polyline': {
      const p = points(s.points);
      if (p.length < 2) return false;
      if (nearLine(p, px, py, half, s.type === 'polygon')) return true;
      const body = s.type === 'polygon' ? filled : s.type === 'polyline' && !!s.fill;
      return body && p.length >= 3 && inside([p], px, py);
    }
    case 'path': {
      const subs = flatten(s.commands);
      if (subs.some((p) => nearLine(p, px, py, half, false))) return true;
      return !!s.fill && inside(subs, px, py);
    }
    case 'text': return inBox(textBox(s, n), px, py, half);
    case 'glow': {
      const rr = n('r', Math.min(W, H) / 4), ry = n('ry', rr);   // the lit core, not the whole faint pool
      return rr > 0 && ry > 0 && ((px - n('cx', W / 2)) / (0.6 * rr + r)) ** 2 + ((py - n('cy', H / 2)) / (0.6 * ry + r)) ** 2 <= 1;
    }
    default: return false;
  }
}

export function shapesHit(layer, f, px, py, r, W, H) {
  for (const s of layer.shapes || []) {
    if (!s || typeof s !== 'object') continue;
    if ((s.from != null && f < s.from) || (s.to != null && f >= s.to)) continue;
    try { if (numAt(s, 'opacity', 1, f) > 0 && shapeHit(s, f, px, py, r, W, H)) return true; } catch { /* a shape that cannot be evaluated is not drawn, so not hit */ }
  }
  return false;
}

// The box [x, y, w, h] around the visible shapes of a vector layer at frame f (frame pixels, strokes included), or null when none
// is visible. A vector layer's own picture is the whole frame, but its box in the gizmo should hug what is drawn.
export function shapeBounds(s, f, W, H) {
  const n = (name, d) => numAt(s, name, d, f);
  const stroke = hasOwn(s, 'stroke') ? s.stroke : (s.type === 'line' || ((s.type === 'polyline' || s.type === 'path') && !s.fill) ? '#ffffff' : null);
  const half = stroke ? Math.max(0, n('stroke_width', 4)) / 2 : 0;
  const around = (pts) => {
    const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
    return xs.length ? [Math.min(...xs) - half, Math.min(...ys) - half, Math.max(...xs) + half, Math.max(...ys) + half] : null;
  };
  switch (s.type) {
    case 'rect': { const x = n('x', 0), y = n('y', 0), w = n('w', 0), h = n('h', 0); return around([[x, y], [x + w, y + h]]); }
    case 'ellipse': { const cx = n('cx', 0), cy = n('cy', 0), rx = Math.abs(n('rx', 0)), ry = Math.abs(n('ry', 0)); return around([[cx - rx, cy - ry], [cx + rx, cy + ry]]); }
    case 'polygon': case 'line': case 'polyline': return around(points(s.points));
    case 'path': return around(flatten(s.commands).flat());
    case 'text': { const [x, y, w, h] = textBox(s, n); return around([[x, y], [x + w, y + h]]); }
    case 'glow': { const r = n('r', Math.min(W, H) / 4), ry = n('ry', r), cx = n('cx', W / 2), cy = n('cy', H / 2); return [cx - r, cy - ry, cx + r, cy + ry]; }
    case 'rain': { const x = n('x', 0), y = n('y', 0); return [x, y, x + n('w', W), y + n('h', H)]; }
    case 'speedlines': return [0, 0, W, H];
    default: return null;
  }
}
export function shapesBounds(layer, f, W, H) {
  let b = null;
  for (const s of layer.shapes || []) {
    if (!s || typeof s !== 'object') continue;
    if ((s.from != null && f < s.from) || (s.to != null && f >= s.to)) continue;
    let sb = null;
    try { if (numAt(s, 'opacity', 1, f) > 0) sb = shapeBounds(s, f, W, H); } catch { /* not drawn */ }
    if (!sb || !sb.every(Number.isFinite)) continue;
    b = b ? [Math.min(b[0], sb[0]), Math.min(b[1], sb[1]), Math.max(b[2], sb[2]), Math.max(b[3], sb[3])] : sb;
  }
  if (!b) return null;
  const pad = 4, w = Math.max(8, b[2] - b[0] + 2 * pad), h = Math.max(8, b[3] - b[1] + 2 * pad);   // a little air, and never a flat box
  return [(b[0] + b[2]) / 2 - w / 2, (b[1] + b[3]) / 2 - h / 2, w, h];
}

// ---- Pixels -------------------------------------------------------------------------------------------------------------------
let probe = null;
// Paint the layer's source into a tiny canvas centered on the picture point (u, v) and look at the alpha of what lands there.
function probeAlpha(src, u, v, r) {
  const R = Math.max(0, Math.min(MAX_PROBE, Math.round(r))), n = 2 * R + 1;
  probe = probe || document.createElement('canvas');
  if (probe.width !== n) { probe.width = n; probe.height = n; }
  const g = probe.getContext('2d', { willReadFrequently: true });
  g.setTransform(1, 0, 0, 1, 0, 0);
  g.globalAlpha = 1; g.globalCompositeOperation = 'source-over';
  g.clearRect(0, 0, n, n);
  g.imageSmoothingEnabled = true;
  g.setTransform(1, 0, 0, 1, R + 0.5 - u, R + 0.5 - v);   // the picture point falls on the middle pixel
  try { src.paint(g); } catch (e) { console.warn('hit test', e); return true; }
  g.setTransform(1, 0, 0, 1, 0, 0);
  const d = g.getImageData(0, 0, n, n).data;
  for (let i = 3; i < d.length; i += 4) if (d[i] >= ALPHA_MIN) return true;
  return false;
}

function hitAt(entry, src, layer, f, x, y, tol) {
  const inv = invert(entry.M);
  if (!inv) return false;
  const [u, v] = applyM(inv, x, y);                 // the point in the picture's own pixels
  const r = tol / sizeOf(entry.M);
  const [bx, by, bw, bh] = entry.place.box;
  if (u < bx - r || u > bx + bw + r || v < by - r || v > by + bh + r) return false;
  if (src.vector) return shapesHit(layer, f, u, v, r, entry.place.W, entry.place.H);
  if (src.plate || src.tag === 'holdout' || !src.paint) return true;   // pixels made on the GPU: its box
  return probeAlpha(src, u, v, r);
}

// ---- What compositor.js calls -----------------------------------------------------------------------------------------------
// `o`: {layer, src, M, outer, v, W, H, f, alpha}: the layer, its picture source, the final matrix, T(shake) . M_cam (composition
// <- layer space), the layer's values at f, the frame size, the frame and the layer's opacity.
// The box of the picture (and so `quad`) is worked out when first asked for, because most layers are never picked: the figures of a
// mannequin stand-in once they are painted (refit), the shapes of a vector layer, else the picture as the source gave it.
export function recordPlacement(entry, o) {
  const { layer, src, M, outer, v, W, H, f, alpha } = o;
  const whole = src.box || [0, 0, src.w, src.h];
  let box = null;
  entry.M = M;
  entry.parts = null;
  entry.place = {
    W, H, w: src.w, h: src.h, fit: src.fit, anchor: layer.anchor || [0.5, 0.5], v, outer, carry: src.carry || null,
    get box() { return box || (box = (entry.parts && partsBox(entry.parts)) || (src.vector && shapesBounds(layer, f, W, H)) || whole); },
    set box(b) { box = b; },
  };
  Object.defineProperty(entry, 'quad', { get: () => quadOf(M, entry.place.box), enumerable: true, configurable: true });
  entry.blank = !!src.blank;                         // nothing of it is in view (a plate or holdout off screen)
  entry.pickable = alpha >= MIN_SEEN && !src.blank && !layer.draft;   // a title preview (titles.js applyDraft) is not a layer to pick
  entry.hit = (x, y, tol = 0) => entry.pickable && hitAt(entry, src, layer, f, x, y, tol);
}

// The box [x, y, w, h] around the figures a stand-in painted (their boxes are in the picture's pixels), a little roomy.
function partsBox(parts) {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const p of parts || []) {
    if (!p.box || !p.box.every(Number.isFinite)) continue;
    x0 = Math.min(x0, p.box[0]); y0 = Math.min(y0, p.box[1]); x1 = Math.max(x1, p.box[2]); y1 = Math.max(y1, p.box[3]);
  }
  return x1 > x0 && y1 > y0 ? [x0 - 4, y0 - 4, x1 - x0 + 8, y1 - y0 + 8] : null;
}

// A mannequin stand-in is as big as the figures it drew: the compositor hands over the parts drawMannequins() returned.
export function refit(entry, parts) {
  entry.parts = parts;
  entry.place.box = null;
}

// Every layer of a report that has pixels at the composition point (x, y), topmost first; `skip(entry)` leaves some out (locked layers).
export function pickAll(report, x, y, tol = 0, skip = null) {
  const list = (report && report.layers) || [], out = [];
  for (let i = list.length - 1; i >= 0; i--) {
    const e = list[i];
    if (!e.hit || (skip && skip(e))) continue;
    if (e.hit(x, y, tol)) out.push(e);
  }
  return out;
}

// The topmost layer of a report that has pixels at the composition point (x, y), or null.
export function pickAt(report, x, y, tol = 0, skip = null) {
  const list = (report && report.layers) || [];
  for (let i = list.length - 1; i >= 0; i--) {
    const e = list[i];
    if (!e.hit || (skip && skip(e))) continue;
    if (e.hit(x, y, tol)) return e;
  }
  return null;
}
