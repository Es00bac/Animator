// Vector layer shapes: browser twin of animator/vector.py (docs/design.md "Vector shapes").
// Drawn into the layer's own space: an implicit image the size of the frame, origin top-left, composition
// pixels, cropped to the frame. Defaults and rules match vector.py exactly:
//  * visible when from <= f < to (either may be null); `keys` animate any top-level field before drawing.
//  * rect, ellipse, polygon and text are filled white (fill null = no fill; text always shows a color);
//    line, polyline and path are stroked white (polyline/path only when they have no fill); stroke_width 4.
//  * text sits at (x, y): left/center/right by `align`, vertically centered; the outline is stroke_width
//    pixels thick outside the letters.
//  * speedlines: radial wedges re-randomized every cadence step with Python's random.Random(crc32("seed:step")).
//  * a shape with opacity < 1 is flattened first, then blended (overlapping fill and stroke do not double up).
import { track } from './rig3d.js';
import { crc32, pyRandom } from './stage-random.js';

const TAU = Math.PI * 2;
const FONT = '"DejaVu Sans", "Liberation Sans", Arial, sans-serif';
const clamp01 = (v) => (v < 0 ? 0 : v > 1 ? 1 : v);
const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k);

export const HEX = /^#[0-9a-fA-F]{6}$/;
export const SHAPE_TYPES = ['rect', 'ellipse', 'line', 'polyline', 'polygon', 'path', 'text', 'speedlines'];
const PATH_ARGS = { M: 2, L: 2, Q: 4, C: 6, Z: 0 };
const NUMERIC = ['x', 'y', 'w', 'h', 'radius', 'cx', 'cy', 'rx', 'ry', 'font_size', 'count', 'inner', 'outer',
  'width', 'seed', 'stroke_width', 'opacity'];

// Wedges [[tip], [outerA], [outerB]] of a speedlines shape. `n(name, default)` reads the animated numbers.
export function speedlineWedges(n, seedValue, stepIndex, W, H) {
  const cx = n('cx', W / 2), cy = n('cy', H / 2);
  const count = Math.max(1, Math.min(400, Math.trunc(n('count', 48))));
  const inner = n('inner', Math.min(W, H) * 0.25), outer = n('outer', Math.hypot(W, H) * 0.6), width = n('width', 6);
  const rng = pyRandom(crc32(`${seedValue}:${stepIndex}`));
  const out = [];
  for (let i = 0; i < count; i++) {
    const a = (TAU * (i + rng.random())) / count;
    const r0 = inner * rng.uniform(1.0, 1.4), r1 = outer * rng.uniform(0.75, 1.0);
    const hw = (width * rng.uniform(0.5, 1.5)) / 2;
    const ca = Math.cos(a), sa = Math.sin(a);
    out.push([[cx + r0 * ca, cy + r0 * sa], [cx + r1 * ca - hw * sa, cy + r1 * sa + hw * ca], [cx + r1 * ca + hw * sa, cy + r1 * sa - hw * ca]]);
  }
  return out;
}

function points(p) {
  if (!Array.isArray(p) || !p.length) return [];
  if (typeof p[0] === 'number') {
    const out = [];
    for (let i = 0; i + 1 < p.length; i += 2) out.push([p[i], p[i + 1]]);
    return out;
  }
  return p.map((q) => (Array.isArray(q) ? [Number(q[0]), Number(q[1])] : q && typeof q === 'object' ? [Number(q.x), Number(q.y)] : [NaN, NaN]))
    .filter((q) => Number.isFinite(q[0]) && Number.isFinite(q[1]));
}

function roundedRect(c, x, y, w, h, r) {
  r = Math.min(Math.max(r, 0), Math.abs(w) / 2, Math.abs(h) / 2);
  c.beginPath();
  if (r < 0.5) { c.rect(x, y, w, h); return; }
  c.moveTo(x + r, y);
  c.arcTo(x + w, y, x + w, y + h, r);
  c.arcTo(x + w, y + h, x, y + h, r);
  c.arcTo(x, y + h, x, y, r);
  c.arcTo(x, y, x + w, y, r);
  c.closePath();
}

function buildPath(c, commands) {
  c.beginPath();
  for (const cmd of commands || []) {
    const a = cmd.slice(1).map(Number);
    switch (String(cmd[0]).toUpperCase()) {
      case 'M': c.moveTo(a[0], a[1]); break;
      case 'L': c.lineTo(a[0], a[1]); break;
      case 'Q': c.quadraticCurveTo(a[0], a[1], a[2], a[3]); break;
      case 'C': c.bezierCurveTo(a[0], a[1], a[2], a[3], a[4], a[5]); break;
      case 'Z': c.closePath(); break;
      default: break;
    }
  }
}

// Draw one shape (already visible at f).
function drawOne(c, s, f, step, W, H) {
  const n = (name, dflt) => {
    const ks = s.keys && s.keys[name];
    if (ks && ks.length) return Number(track(ks, f, has(s, name) ? s[name] : dflt));
    return has(s, name) ? (s[name] === null ? 0 : Number(s[name])) : dflt;
  };
  const kind = s.type;
  const stroke = has(s, 'stroke') ? s.stroke : (kind === 'line' || ((kind === 'polyline' || kind === 'path') && !s.fill) ? '#ffffff' : null);
  const width = Math.max(0, n('stroke_width', 4) || 0);
  const fill = has(s, 'fill') ? s.fill : '#ffffff';
  const strokeIt = (closed) => {
    if (!stroke || !(width > 0)) return;
    c.strokeStyle = stroke; c.lineWidth = Math.max(1, Math.round(width)); c.lineJoin = 'round'; c.lineCap = closed ? 'butt' : 'round';
    c.stroke();
  };
  switch (kind) {
    case 'rect':
      roundedRect(c, n('x', 0), n('y', 0), n('w', 0), n('h', 0), n('radius', 0));
      if (fill) { c.fillStyle = fill; c.fill(); }
      strokeIt(true);
      break;
    case 'ellipse':
      c.beginPath();
      c.ellipse(n('cx', 0), n('cy', 0), Math.abs(n('rx', 0)), Math.abs(n('ry', 0)), 0, 0, TAU);
      if (fill) { c.fillStyle = fill; c.fill(); }
      strokeIt(true);
      break;
    case 'polygon': case 'line': case 'polyline': {
      const p = points(s.points);
      if (p.length < 2) break;
      c.beginPath();
      c.moveTo(p[0][0], p[0][1]);
      for (let i = 1; i < p.length; i++) c.lineTo(p[i][0], p[i][1]);
      if (kind === 'polygon') c.closePath();
      const fillable = kind === 'polygon' ? p.length >= 3 : kind === 'polyline' && p.length >= 3;
      if (fillable && (kind === 'polygon' ? fill : s.fill)) { c.fillStyle = kind === 'polygon' ? fill : s.fill; c.fill(); }
      strokeIt(kind === 'polygon');
      break;
    }
    case 'path':
      buildPath(c, s.commands);
      if (s.fill) { c.fillStyle = s.fill; c.fill('evenodd'); }
      strokeIt(false);
      break;
    case 'text': {
      const size = Math.max(1, Math.round(n('font_size', 48)));
      const align = ['left', 'center', 'right'].includes(s.align) ? s.align : 'left';
      c.font = `${size}px ${FONT}`;
      c.textAlign = align; c.textBaseline = 'alphabetic'; c.lineJoin = 'round';
      // PIL's "middle" anchor is halfway between the font's ascender and descender.
      const met = c.measureText('Hg');
      const mid = Number.isFinite(met.fontBoundingBoxAscent) ? (met.fontBoundingBoxAscent - met.fontBoundingBoxDescent) / 2 : size * 0.346;
      const lines = String(s.text ?? '').split('\n');
      const x = n('x', 0), y0 = n('y', 0) - ((lines.length - 1) * size * 1.2) / 2 + mid;
      lines.forEach((line, i) => {
        const y = y0 + i * size * 1.2;
        if (stroke && width > 0) { c.strokeStyle = stroke; c.lineWidth = 2 * Math.round(width); c.strokeText(line, x, y); }
        c.fillStyle = fill || '#ffffff';
        c.fillText(line, x, y);
      });
      break;
    }
    case 'speedlines': {
      c.fillStyle = s.color || '#000000';
      for (const w of speedlineWedges(n, has(s, 'seed') ? s.seed : 0, Math.floor(Math.trunc(f) / step), W, H)) {
        c.beginPath();
        c.moveTo(w[0][0], w[0][1]);
        c.lineTo(w[1][0], w[1][1]);
        c.lineTo(w[2][0], w[2][1]);
        c.closePath();
        c.fill();
      }
      break;
    }
    default: break;
  }
}

// Flatten a translucent shape on a scratch canvas, then blend it, so its own parts do not stack.
let scratch = null;
function drawGrouped(c, opacity, W, H, paint) {
  const m = c.getTransform();
  const sc = Math.min(Math.hypot(m.a, m.b) || 1, 4096 / Math.max(W, H));
  const px = Math.max(1, Math.round(W * sc)), py = Math.max(1, Math.round(H * sc));
  scratch = scratch || document.createElement('canvas');
  if (scratch.width !== px || scratch.height !== py) { scratch.width = px; scratch.height = py; }
  const g = scratch.getContext('2d');
  g.setTransform(1, 0, 0, 1, 0, 0);
  g.globalAlpha = 1; g.globalCompositeOperation = 'source-over';
  g.clearRect(0, 0, px, py);
  g.setTransform(px / W, 0, 0, py / H, 0, 0);
  paint(g);
  c.save();
  c.globalAlpha *= opacity;
  c.imageSmoothingEnabled = true;
  c.drawImage(scratch, 0, 0, px, py, 0, 0, W, H);
  c.restore();
}

// Draw every visible shape of a vector layer at frame f. Returns how many were drawn.
export function drawShapes(c, layer, f, W, H) {
  const step = Math.max(1, Math.trunc(layer.step || 1));
  let drawn = 0;
  c.save();
  c.beginPath(); c.rect(0, 0, W, H); c.clip(); // the layer's image is the frame: nothing outside shows
  for (const s of layer.shapes || []) {
    if (!s || typeof s !== 'object') continue;
    if ((s.from != null && f < s.from) || (s.to != null && f >= s.to)) continue;
    const ks = s.keys && s.keys.opacity;
    const opacity = clamp01(ks && ks.length ? Number(track(ks, f, s.opacity ?? 1)) : (s.opacity ?? 1));
    if (!(opacity > 0)) continue;
    const paint = (g) => { g.save(); try { drawOne(g, s, f, step, W, H); } catch (e) { console.warn('shape', s.type, e); } g.restore(); };
    if (opacity >= 0.999) paint(c); else drawGrouped(c, opacity, W, H, paint);
    drawn++;
  }
  c.restore();
  return drawn;
}

// Check a shapes array before saving it. Returns a list of plain-language problems (empty = fine).
export function validateShapes(shapes) {
  const errs = [];
  if (!Array.isArray(shapes)) return ['Shapes must be a list: [ {...}, {...} ]'];
  const num = (v) => typeof v === 'number' && Number.isFinite(v);
  shapes.forEach((s, i) => {
    const name = `Shape ${i + 1}`;
    if (!s || typeof s !== 'object' || Array.isArray(s)) { errs.push(`${name} must be an object`); return; }
    if (!SHAPE_TYPES.includes(s.type)) { errs.push(`${name}: type must be one of ${SHAPE_TYPES.join(', ')}`); return; }
    const at = `${name} (${s.type})`;
    for (const k of NUMERIC) if (s[k] !== undefined && !num(s[k])) errs.push(`${at}: ${k} must be a number`);
    for (const k of ['fill', 'stroke', 'color']) {
      if (s[k] !== undefined && s[k] !== null && !(typeof s[k] === 'string' && HEX.test(s[k]))) errs.push(`${at}: ${k} must be null or a color like #ff8800`);
    }
    for (const k of ['from', 'to']) if (s[k] !== undefined && s[k] !== null && !num(s[k])) errs.push(`${at}: ${k} must be a frame number or null`);
    if (['line', 'polyline', 'polygon'].includes(s.type) && points(s.points).length < 2) errs.push(`${at}: needs points: [[x, y], [x, y], ...]`);
    if (s.type === 'path') {
      if (!Array.isArray(s.commands) || !s.commands.length) errs.push(`${at}: needs commands like ["M", x, y], ["L", x, y], ["Z"]`);
      else {
        s.commands.forEach((cmd) => {
          const op = Array.isArray(cmd) ? String(cmd[0]).toUpperCase() : '';
          if (!(op in PATH_ARGS)) errs.push(`${at}: unknown path command ${JSON.stringify(cmd)}`);
          else if (cmd.length - 1 !== PATH_ARGS[op] || cmd.slice(1).some((v) => !num(v))) errs.push(`${at}: ${op} needs ${PATH_ARGS[op]} numbers`);
        });
      }
    }
    if (s.type === 'text' && typeof s.text !== 'string') errs.push(`${at}: text must be a string`);
    if (s.keys !== undefined) {
      if (!s.keys || typeof s.keys !== 'object' || Array.isArray(s.keys)) errs.push(`${at}: keys must look like {"opacity": [{"f": 0, "v": 1}]}`);
      else {
        for (const [field, list] of Object.entries(s.keys)) {
          if (!Array.isArray(list) || list.some((k) => !k || !num(k.f) || !num(k.v))) errs.push(`${at}: keys.${field} must be a list of {f, v} numbers`);
        }
      }
    }
  });
  return errs;
}
