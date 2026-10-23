// Vector layer shapes: browser twin of animator/vector.py (docs/design.md "Vector shapes").
// Drawn into the layer's own space: an implicit image the size of the frame, origin top-left, composition
// pixels, cropped to the frame. Defaults and rules match vector.py exactly:
//  * visible when from <= f < to (either may be null); `keys` animate any top-level field before drawing.
//  * rect, ellipse, polygon and text are filled white (fill null = no fill; text always shows a color);
//    line, polyline and path are stroked white (polyline/path only when they have no fill); stroke_width 4.
//  * text sits at (x, y): left/center/right by `align`, vertically centered; the outline is stroke_width
//    pixels thick outside the letters. `font` (an installed family) and `weight` (CSS 100..900) choose the face; `shadow`
//    {dx, dy, blur, color, opacity} draws the outlined text again under itself, moved by (dx, dy) and blurred by a
//    Gaussian of standard deviation `blur` frame pixels; `reveal` (a number, usually keyed) shows only that many
//    characters, placed as the whole line would be (a typewriter); `baseline` makes y the alphabetic baseline instead of the middle
//    between ascender and descender, so a line stands in the same place whatever the font's own metrics say. Titles and credits
//    (animator/titles.py) are made of text shapes.
//  * speedlines: radial wedges re-randomized every cadence step with Python's random.Random(crc32("seed:step")).
//  * rain {x, y, w, h, count, angle, length, length_jitter, width, speed, speed_jitter, color, seed}: streaks falling
//    along angle (degrees from vertical, positive = toward screen right) that wrap around the area (default: the whole
//    frame), so the density never changes. Each streak's lane, phase, length, width and speed factor come from
//    Random(crc32("seed:rain")); positions are held for the layer's cadence step. rainStreaks() is the exact twin of
//    vector.rain_streaks (travel = rainTravel: speed x frame, or the sum of a keyed speed). A streak is RAIN_LEVELS
//    equal segments, tail to head, that fade in (RAIN_FADE) and widen from RAIN_TAIL to full width.
//  * glow {cx, cy, r, ry, color, falloff, opacity}: a light pool, alpha = opacity * (1 - d) ** falloff at normalized
//    distance d (0 at the center, 1 at the edge of the ellipse with radii r, ry = r). A radial gradient with about
//    GLOW_STOPS + GLOW_RINGS color stops follows that curve (vector.glow_alpha is the Python side).
//  * a shape with opacity < 1 is flattened first, then blended (overlapping fill and stroke do not double up); rain
//    and glow instead scale their own alpha by opacity.
import { track } from './rig3d.js';
import { crc32, pyRandom } from './stage-random.js';

const TAU = Math.PI * 2;
export const FONT = '"DejaVu Sans", "Liberation Sans", Arial, sans-serif';
// The CSS font of a text shape at `size` frame pixels: its own family (an installed one) first, then the stack vector.py falls back to.
export function fontCss(s, size) {
  const fam = typeof s.font === 'string' && s.font.trim() ? `"${s.font.trim().replace(/["\\]/g, '')}", ` : '';
  const w = Math.round(Number(s.weight));
  return `${w >= 1 && w <= 1000 ? w : 400} ${size}px ${fam}${FONT}`;
}
// Text is set plain, the way vector.py sets it (PLAIN): no kerning and no optional ligatures. Pillow without libraqm can only add up
// glyph advances, and a browser would otherwise kern ("Wa", "To") and join "fi", so the letters would not stand where the export
// puts them. A canvas has no switch for ligatures: any letter spacing turns them off, and a ten-thousandth of a pixel changes nothing else.
export function plainText(c) { c.fontKerning = 'none'; c.letterSpacing = '0.0001px'; }
// How many characters a typewriter shows at `value` (the twin of the floor in vector._ops).
export const revealCount = (value, total) => Math.max(0, Math.min(total, Math.floor(Number(value) + 1e-9)));
const ALIGN_K = { left: 0, center: 0.5, right: 1 };
export const BASELINE_EM = 0.35;   // a baseline is this many ems below the middle of its line (titles.BASELINE; the hit box of a text uses it)
const clamp01 = (v) => (v < 0 ? 0 : v > 1 ? 1 : v);
const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k);

export const HEX = /^#[0-9a-fA-F]{6}$/;
export const SHAPE_TYPES = ['rect', 'ellipse', 'line', 'polyline', 'polygon', 'path', 'text', 'speedlines', 'rain', 'glow'];
const PATH_ARGS = { M: 2, L: 2, Q: 4, C: 6, Z: 0 };
const NUMERIC = ['x', 'y', 'w', 'h', 'radius', 'cx', 'cy', 'rx', 'ry', 'font_size', 'count', 'inner', 'outer',
  'width', 'seed', 'stroke_width', 'opacity', 'angle', 'length', 'length_jitter', 'speed', 'speed_jitter', 'r', 'falloff',
  'weight', 'reveal'];

// Rain constants: the same values as RAIN_* in animator/vector.py. The glow gradient stops are a browser detail.
export const RAIN_LEVELS = 12;   // a streak is this many equal segments, tail to head ...
export const RAIN_FADE = Array.from({ length: RAIN_LEVELS }, (_, i) => 0.3 + (0.7 * i) / (RAIN_LEVELS - 1));  // ... fading in from 0.3 to 1.0 of its alpha
export const RAIN_TAIL = 0.35;   // width at the tail end as a fraction of the width at the head
export const RAIN_MAX = 2000;
export const RAIN_POOL = 8000;
export const GLOW_STOPS = 128;   // gradient stops evenly spaced in alpha ...
export const GLOW_RINGS = 64;    // ... plus stops evenly spaced in distance (see glowStops)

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

// A shape's number at frame `fr` (its keys animate it): null or missing gives the default, anything else must be finite.
export function numAt(s, name, dflt, fr) {
  const ks = s.keys && s.keys[name];
  let v = ks && ks.length ? track([...ks].sort((p, q) => p.f - q.f), fr, s[name] == null ? dflt : s[name]) : s[name];
  v = v == null ? dflt : Number(v);
  if (!Number.isFinite(v)) throw new Error(`${name} must be a finite number`);
  return v;
}

// The seed as the text both sides hash: whole numbers without ".0", null as "0" (vector._seed_text).
const seedText = (v) => (v == null ? '0' : typeof v === 'boolean' ? (v ? '1' : '0') : String(v));

// Sum of a key track's value over the whole frames lo <= t < hi (keys sorted by frame; the value holds outside them).
function sumTrack(keys, base, lo, hi) {
  const a = Math.ceil(keys[0].f), b = Math.ceil(keys[keys.length - 1].f);
  let total = 0;
  if (Math.min(hi, a) > lo) total += (Math.min(hi, a) - lo) * Number(keys[0].v);
  for (let t = Math.max(lo, a); t < Math.min(hi, b); t++) total += Number(track(keys, t, base));
  if (hi > Math.max(lo, b)) total += (hi - Math.max(lo, b)) * Number(keys[keys.length - 1].v);
  return total;
}

// Pixels a streak of speed factor 1 has fallen by `frame` (an integer): speed x frame, or the sum of a keyed speed over
// the frames before it, so animating the speed never makes the rain jump. Twin of vector.rain_travel.
export function rainTravel(s, frame) {
  const base = s.speed == null ? 60 : Number(s.speed);
  const ks = s.keys && s.keys.speed;
  let total;
  if (!ks || !ks.length) total = base * frame;
  else {
    const keys = [...ks].sort((p, q) => p.f - q.f);
    total = frame >= 0 ? sumTrack(keys, base, 0, frame) : -sumTrack(keys, base, frame, 0);
  }
  if (!Number.isFinite(total)) throw new Error('speed must be a finite number');
  return total;
}

// The streaks of a rain shape after a fall of `travel` px: [[headX, headY, tailX, tailY, halfWidth], ...] in frame
// pixels, wrapped into the area but not clipped to it. `n(name, default)` reads the animated numbers. Twin of
// vector.rain_streaks: the same five draws per streak (lane, phase, length, width, speed) and the same arithmetic.
export function rainStreaks(n, seedValue, travel, W, H) {
  const x = n('x', 0), y = n('y', 0), w = n('w', W), h = n('h', H);
  const count = Math.max(0, Math.min(RAIN_MAX, Math.trunc(n('count', 260))));
  if (!(w > 0) || !(h > 0) || count === 0) return [];
  const a = n('angle', 12) * (Math.PI / 180);
  const length = Math.max(0, n('length', 70)), lenJit = clamp01(n('length_jitter', 0.5));
  const width = Math.max(0, n('width', 1.6)), spdJit = clamp01(n('speed_jitter', 0.3));
  const sa = Math.sin(a), ca = Math.cos(a);
  const halfU = (w * Math.abs(ca) + h * Math.abs(sa)) / 2;   // half extent of the area across the fall direction
  const halfV = (w * Math.abs(sa) + h * Math.abs(ca)) / 2;   // ... and along it
  const period = 2 * halfV + length * (1 + lenJit) + 2;      // fall distance after which a streak is back at the top
  const total = Math.min(RAIN_POOL, Math.floor((count * 2 * halfU * period) / (w * h) + 0.5));
  const rng = pyRandom(crc32(`${seedText(seedValue)}:rain`));
  const cx = x + w / 2, cy = y + h / 2;
  const out = [];
  for (let i = 0; i < total; i++) {
    const lane = rng.random(), phase = rng.random(), rLen = rng.random(), rWid = rng.random(), rSpd = rng.random();
    const u = (2 * lane - 1) * halfU;
    const q = phase * period + (1 + spdJit * (2 * rSpd - 1)) * travel;
    const v = q - Math.floor(q / period) * period - halfV - 1;
    const ln = length * (1 + lenJit * (2 * rLen - 1));
    const hx = cx + u * ca + v * sa, hy = cy - u * sa + v * ca;
    out.push([hx, hy, hx - ln * sa, hy - ln * ca, width * (0.35 + 0.3 * rWid)]);
  }
  return out;
}

// Alpha of a glow at normalized distance d before the shape's opacity: (1 - d) ** falloff clamped to 0..1
// (a hard-edged disc when falloff is 0). Twin of vector.glow_alpha.
export function glowAlpha(d, falloff = 2) {
  const t = Math.min(1, Math.max(0, 1 - d));
  const p = Math.max(0, Number(falloff));
  return p === 0 ? (t > 0 ? 1 : 0) : p === 1 ? t : p === 2 ? t * t : t ** p;
}

// Color stops [offset, alpha] along the radius of a glow: evenly spaced in alpha (GLOW_STOPS steps, which keeps the
// steep part within one step of the curve) plus evenly spaced in distance (GLOW_RINGS rings, which covers the long
// faint tail of a large falloff), each carrying the exact curve value. Straight pieces between them stay within
// a fifth of an alpha level (of 255) of (1 - d) ** falloff. The last stop is alpha 0 at offset 1, the edge.
const stopsMemo = new Map();
export function glowStops(falloff = 2) {
  const p = Math.max(0, Number(falloff));
  if (p === 0) return [[0, 1], [1 - 1e-6, 1], [1, 0]];
  if (stopsMemo.has(p)) return stopsMemo.get(p);
  const offsets = [];
  for (let k = 0; k <= GLOW_STOPS; k++) offsets.push(1 - (1 - k / GLOW_STOPS) ** (1 / p));
  for (let j = 0; j <= GLOW_RINGS; j++) offsets.push(j / GLOW_RINGS);
  offsets.sort((a, b) => a - b);
  const stops = offsets.map((d) => [d, d >= 1 ? 0 : glowAlpha(d, p)]);
  if (stopsMemo.size > 64) stopsMemo.clear();   // an animated falloff makes a new curve every frame
  stopsMemo.set(p, stops);
  return stops;
}

// [r, g, b] of a #rrggbb (or #rgb) color; anything else gives the fallback.
function rgbOf(color, fallback) {
  const m = typeof color === 'string' && /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(color);
  if (!m) return fallback;
  const h = m[1].length === 3 ? m[1].replace(/./g, '$&$&') : m[1];
  return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
}

export function points(p) {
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

// The shadow of a line of text (vector.py _Pen._shadow): the outlined text again at (dx, dy) in the shadow color, blurred by a Gaussian
// of standard deviation `blur` frame pixels (canvas filters ignore the transform, so the blur is scaled to the pixels it lands on).
function drawShadow(c, line, x, y, sh, outline) {
  const m = c.getTransform(), k = Math.hypot(m.a, m.b) || 1, blur = Math.max(0, Number(sh.blur) || 0) * k;
  const color = typeof sh.color === 'string' && HEX.test(sh.color) ? sh.color : '#000000';
  c.save();
  c.globalAlpha *= clamp01(sh.opacity == null ? 0.5 : Number(sh.opacity));
  if (blur > 0.01 && 'filter' in c) c.filter = `blur(${blur}px)`;
  const sx = x + (Number(sh.dx) || 0), sy = y + (Number(sh.dy) || 0);
  if (outline > 0) { c.strokeStyle = color; c.lineWidth = 2 * outline; c.strokeText(line, sx, sy); }
  c.fillStyle = color;
  c.fillText(line, sx, sy);
  c.restore();
}

// Draw one shape (already visible at f). `opacity` is only used by rain and glow, which scale their own alpha.
function drawOne(c, s, f, step, W, H, opacity = 1) {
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
      let align = ['left', 'center', 'right'].includes(s.align) ? s.align : 'left';
      c.font = fontCss(s, size);
      plainText(c);
      c.textBaseline = 'alphabetic'; c.lineJoin = 'round';
      // PIL's "middle" anchor is halfway between the font's ascender and descender.
      const met = s.baseline ? null : c.measureText('Hg');
      const mid = !met ? 0 : Number.isFinite(met.fontBoundingBoxAscent) ? (met.fontBoundingBoxAscent - met.fontBoundingBoxDescent) / 2 : size * 0.346;
      let text = String(s.text ?? ''), x = n('x', 0);
      if ((s.keys && s.keys.reveal && s.keys.reveal.length) || (has(s, 'reveal') && s.reveal !== null)) {   // a typewriter
        const chars = Array.from(text), shown = revealCount(n('reveal', 0), chars.length);
        if (shown === 0) break;
        x -= ALIGN_K[align] * c.measureText(text).width;
        text = chars.slice(0, shown).join('');
        align = 'left';
      }
      c.textAlign = align;
      const lines = text.split('\n');
      const y0 = n('y', 0) - ((lines.length - 1) * size * 1.2) / 2 + mid;
      const shadow = s.shadow && typeof s.shadow === 'object' ? s.shadow : null;
      lines.forEach((line, i) => {
        const y = y0 + i * size * 1.2;
        if (shadow) drawShadow(c, line, x, y, shadow, stroke && width > 0 ? Math.round(width) : 0);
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
    case 'rain': {
      const m = (name, dflt) => numAt(s, name, dflt, f);
      const aw = m('w', W), ah = m('h', H);
      if (!(aw > 0) || !(ah > 0)) break;
      const streaks = rainStreaks(m, s.seed, rainTravel(s, Math.floor(Math.trunc(f) / step) * step), W, H);
      const [cr, cg, cb] = rgbOf(s.color, [0xCF, 0xE3, 0xFF]);
      const ang = m('angle', 12) * (Math.PI / 180), sa = Math.sin(ang), ca = Math.cos(ang);
      const x0 = m('x', 0), y0 = m('y', 0);
      c.beginPath(); c.rect(x0, y0, aw, ah); c.clip();
      const seen = streaks.filter(([hx, hy, tx, ty, hw]) => Math.max(hx, tx) + hw >= x0 && Math.min(hx, tx) - hw <= x0 + aw
        && Math.max(hy, ty) + hw >= y0 && Math.min(hy, ty) - hw <= y0 + ah);
      const levels = RAIN_FADE.length;
      for (let i = 0; i < levels; i++) {     // one fill per level: streaks that cross at a level do not add up
        const t0 = i / levels, t1 = (i + 1) / levels;
        const k0 = RAIN_TAIL + (1 - RAIN_TAIL) * t0, k1 = RAIN_TAIL + (1 - RAIN_TAIL) * t1;
        c.beginPath();
        for (const [hx, hy, tx, ty, hw] of seen) {
          const dx = hx - tx, dy = hy - ty;
          const ax = tx + dx * t0, ay = ty + dy * t0, bx = tx + dx * t1, by = ty + dy * t1;
          const pa = hw * k0, pb = hw * k1;
          c.moveTo(ax - ca * pa, ay + sa * pa);
          c.lineTo(ax + ca * pa, ay - sa * pa);
          c.lineTo(bx + ca * pb, by - sa * pb);
          c.lineTo(bx - ca * pb, by + sa * pb);
          c.closePath();
        }
        c.fillStyle = `rgba(${cr},${cg},${cb},${RAIN_FADE[i] * opacity})`;
        c.fill();
      }
      break;
    }
    case 'glow': {
      const m = (name, dflt) => numAt(s, name, dflt, f);
      const r = m('r', Math.min(W, H) / 4), ry = m('ry', r);
      if (!(r > 0) || !(ry > 0)) break;
      const [cr, cg, cb] = rgbOf(s.color, [255, 255, 255]);
      const grad = c.createRadialGradient(0, 0, 0, 0, 0, 1);  // a unit circle, stretched to the ellipse below
      for (const [offset, alpha] of glowStops(m('falloff', 2))) grad.addColorStop(offset, `rgba(${cr},${cg},${cb},${alpha * opacity})`);
      c.translate(m('cx', W / 2), m('cy', H / 2));
      c.scale(r, ry);
      c.fillStyle = grad;
      c.fillRect(-1, -1, 2, 2);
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
    const own = s.type === 'rain' || s.type === 'glow';  // these scale their own alpha, so no flattening pass is needed
    const paint = (g) => { g.save(); try { drawOne(g, s, f, step, W, H, own ? opacity : 1); } catch (e) { console.warn('shape', s.type, e); } g.restore(); };
    if (own || opacity >= 0.999) paint(c); else drawGrouped(c, opacity, W, H, paint);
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
    if (s.type === 'text' && s.font !== undefined && s.font !== null && typeof s.font !== 'string') errs.push(`${at}: font must be an installed font family like "Noto Sans"`);
    if (s.type === 'text' && s.shadow !== undefined && s.shadow !== null && (typeof s.shadow !== 'object' || Array.isArray(s.shadow))) errs.push(`${at}: shadow must look like {"dx": 3, "dy": 3, "blur": 4, "color": "#000000", "opacity": 0.5}`);
    if (s.type === 'rain') {
      if (num(s.count) && (s.count < 0 || s.count > RAIN_MAX)) errs.push(`${at}: count must be between 0 and ${RAIN_MAX}`);
      for (const k of ['length_jitter', 'speed_jitter']) if (num(s[k]) && (s[k] < 0 || s[k] > 1)) errs.push(`${at}: ${k} must be between 0 and 1`);
      for (const k of ['w', 'h']) if (num(s[k]) && s[k] <= 0) errs.push(`${at}: ${k} must be greater than 0`);
    }
    if (s.type === 'glow') {
      for (const k of ['r', 'ry']) if (num(s[k]) && s[k] <= 0) errs.push(`${at}: ${k} must be greater than 0`);
      if (num(s.falloff) && s.falloff < 0) errs.push(`${at}: falloff must be 0 or more`);
    }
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
