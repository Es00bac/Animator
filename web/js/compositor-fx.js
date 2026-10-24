// Layer effects on a layer's pixels: blur (depth of field) and glow (bloom), docs/design.md "Effects". animator/fx.py is the twin: the same
// steps with the same arithmetic, so the preview and an export agree within a level or two of 255 (tests/test_layer_fx.py runs both).
//   blur  sigma in frame pixels (a number or keys [{f, v, ease}]): a Gaussian of that standard deviation, the frame's edge pixels repeated
//   glow  {threshold, radius, strength, tint}: the bright parts, blurred by `radius`, added over the layer as light
// A blur of s output pixels is worked out on cells of d x d pixels (cellOf): their mean (Pillow's reduce), Pillow's GaussianBlur(s / d)
// (three passes of an extended box blur, ported bit for bit: boxRadius, boxBlur) and Pillow's bilinear resize back (enlarge).
// Every picture here is premultiplied RGBA bytes, row by row, in a Uint8Array.
import { track } from './rig3d.js';

export const BLUR_MIN = 0.25, CELL_MAX = 6;
export const GLOW_DEFAULT = { threshold: 0.6, radius: 24, strength: 1, tint: null };
const LUMA16 = [13933, 46871, 4732];   // Rec. 709 (0.2126, 0.7152, 0.0722) in 16-bit fixed point: they sum to 65536
const f32 = Math.fround;

// ---- Values ------------------------------------------------------------------------------------------------------------------------
export function valueAt(v, f, dflt = 0) {
  if (v == null) return dflt;
  if (typeof v === 'number') return v;
  return Array.isArray(v) ? Number(track(v, f, dflt)) : dflt;
}
export const blurAt = (layer, f) => Math.max(0, valueAt(layer.blur, f, 0));
export function tintRgb(tint) {
  if (!tint || typeof tint !== 'string' || !/^#[0-9a-f]{6}$/i.test(tint)) return null;
  const n = parseInt(tint.slice(1), 16);
  return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
}
// {threshold, radius (frame pixels), strength, tint [r, g, b] 0..1 | null} at frame f, or null when the layer has no glow or it adds nothing.
export function glowAt(layer, f) {
  const g = layer.glow;
  if (!g || typeof g !== 'object') return null;
  const out = {};
  for (const k of ['threshold', 'radius', 'strength']) out[k] = valueAt(g[k], f, GLOW_DEFAULT[k]);
  if (!(out.strength > 0) || !(out.radius > 0)) return null;
  out.threshold = Math.min(0.99, Math.max(0, out.threshold));
  out.tint = tintRgb(g.tint);
  return out;
}

// ---- Where a blur works ------------------------------------------------------------------------------------------------------------
export const cellOf = (s) => Math.max(1, Math.min(CELL_MAX, Math.floor(s / 2)));
export const reachOf = (s) => Math.ceil(3 * s) + 4 * cellOf(s) + 2;
// [x0, y0, x1, y1) of an ow x oh output a blur of s works on for a picture whose pixels are within box [x0, y0, x1, y1): grown by the reach,
// in whole cells counted from the output's top-left corner, cut at its top and left edges, and at its right and bottom ones rounded up to
// whole cells (fx.region).
export function regionOf(box, s, ow, oh) {
  const d = cellOf(s), r = reachOf(s);
  return [Math.max(0, Math.floor((box[0] - r) / d) * d), Math.max(0, Math.floor((box[1] - r) / d) * d),
    Math.min(Math.ceil(ow / d) * d, Math.ceil((box[2] + r) / d) * d), Math.min(Math.ceil(oh / d) * d, Math.ceil((box[3] + r) / d) * d)];
}
// The region's pixels from a picture `px` (pw x ph, its top-left at x, y of the output), transparent elsewhere, the output's last column and
// row repeated past its right and bottom edges (fx.canvas).
export function regionPixels(x, y, px, pw, ph, reg, ow, oh) {
  const [x0, y0, x1, y1] = reg, w = x1 - x0, h = y1 - y0;
  const out = new Uint8Array(w * h * 4);
  const ax0 = Math.max(x, x0), ay0 = Math.max(y, y0), ax1 = Math.min(x + pw, x1, ow), ay1 = Math.min(y + ph, y1, oh);
  for (let yy = ay0; yy < ay1; yy++) out.set(px.subarray(((yy - y) * pw + (ax0 - x)) * 4, ((yy - y) * pw + (ax1 - x)) * 4), ((yy - y0) * w + (ax0 - x0)) * 4);
  if (x1 > ow && ow > x0) {
    for (let yy = 0; yy < h; yy++) {
      const src = (yy * w + (ow - x0 - 1)) * 4;
      for (let xx = ow - x0; xx < w; xx++) out.copyWithin((yy * w + xx) * 4, src, src + 4);
    }
  }
  if (y1 > oh && oh > y0) for (let yy = oh - y0; yy < h; yy++) out.copyWithin(yy * w * 4, (oh - y0 - 1) * w * 4, (oh - y0) * w * 4);
  return out;
}

// ---- Pillow, ported ----------------------------------------------------------------------------------------------------------------
// _gaussian_blur_radius (BoxBlur.c): the extended box radius whose three passes have the variance of a Gaussian of `sigma`, in float32.
export function boxRadius(sigma, passes = 3) {
  const r = f32(sigma);
  const sigma2 = f32(f32(r * r) / passes);
  const L = f32(Math.sqrt(12.0 * sigma2 + 1.0));
  const l = f32(Math.floor((L - 1.0) / 2.0));
  let a = f32(f32(2 * l + 1) * f32(f32(l * f32(l + 1)) - f32(3 * sigma2)));
  a = f32(a / f32(6 * f32(sigma2 - f32(f32(l + 1) * f32(l + 1)))));
  return f32(l + a);
}

// One line of ImagingLineBoxBlur32: n pixels of `src` from `at` (4 bytes each, `step` bytes apart) into `dst` (contiguous), with the edge
// pixels repeated outward. Fixed point: the box's whole pixels weigh ww / 2^24 each and the two half-in pixels fw / 2^24.
// (Written as plain loops over indices, without closures, so the JIT makes tight loops of them: a blur runs every frame. The four channels
// go together as in Pillow's C: a pixel's bytes are next to each other.)
const UNIT = 1 / 16777216;   // (2^-24: exact)
function boxLine(src, at, dst, n, radius, ww, fw) {
  const last = n - 1, edgeA = Math.min(radius + 1, n), edgeB = Math.max(n - radius - 1, 0), e = at + last * 4;
  const f0 = src[at], f1 = src[at + 1], f2 = src[at + 2], f3 = src[at + 3];
  const l0 = src[e], l1 = src[e + 1], l2 = src[e + 2], l3 = src[e + 3];
  let a0 = f0 * (radius + 1), a1 = f1 * (radius + 1), a2 = f2 * (radius + 1), a3 = f3 * (radius + 1);
  for (let x = 0, i = at; x < edgeA - 1; x++, i += 4) { a0 += src[i]; a1 += src[i + 1]; a2 += src[i + 2]; a3 += src[i + 3]; }
  const rest = radius - edgeA + 1;
  a0 += l0 * rest; a1 += l1 * rest; a2 += l2 * rest; a3 += l3 * rest;
  let x = 0, o = 0, add = at + radius * 4, sub = at + (edgeA - radius - 1) * 4;   // the pixels x + radius and (from edgeA) x - radius - 1
  const lo = Math.min(edgeA, edgeB), hi = Math.max(edgeA, edgeB);
  for (; x < lo; x++, o += 4, add += 4) {            // the box still reaches past the first pixel
    a0 += src[add] - f0; a1 += src[add + 1] - f1; a2 += src[add + 2] - f2; a3 += src[add + 3] - f3;
    dst[o] = (a0 * ww + (f0 + src[add + 4]) * fw + 8388608) * UNIT | 0; dst[o + 1] = (a1 * ww + (f1 + src[add + 5]) * fw + 8388608) * UNIT | 0;
    dst[o + 2] = (a2 * ww + (f2 + src[add + 6]) * fw + 8388608) * UNIT | 0; dst[o + 3] = (a3 * ww + (f3 + src[add + 7]) * fw + 8388608) * UNIT | 0;
  }
  if (edgeA <= edgeB) {
    for (; x < hi; x++, o += 4, add += 4, sub += 4) {   // the middle: whole box inside
      const s0 = src[sub], s1 = src[sub + 1], s2 = src[sub + 2], s3 = src[sub + 3];
      a0 += src[add] - s0; a1 += src[add + 1] - s1; a2 += src[add + 2] - s2; a3 += src[add + 3] - s3;
      dst[o] = (a0 * ww + (s0 + src[add + 4]) * fw + 8388608) * UNIT | 0; dst[o + 1] = (a1 * ww + (s1 + src[add + 5]) * fw + 8388608) * UNIT | 0;
      dst[o + 2] = (a2 * ww + (s2 + src[add + 6]) * fw + 8388608) * UNIT | 0; dst[o + 3] = (a3 * ww + (s3 + src[add + 7]) * fw + 8388608) * UNIT | 0;
    }
  } else {
    for (; x < hi; x++, o += 4) {                       // a line shorter than the box: both ends repeated
      a0 += l0 - f0; a1 += l1 - f1; a2 += l2 - f2; a3 += l3 - f3;
      dst[o] = (a0 * ww + (f0 + l0) * fw + 8388608) * UNIT | 0; dst[o + 1] = (a1 * ww + (f1 + l1) * fw + 8388608) * UNIT | 0;
      dst[o + 2] = (a2 * ww + (f2 + l2) * fw + 8388608) * UNIT | 0; dst[o + 3] = (a3 * ww + (f3 + l3) * fw + 8388608) * UNIT | 0;
    }
    sub = at + (x - radius - 1) * 4;
  }
  for (; x <= last; x++, o += 4, sub += 4) {          // the box reaches past the last pixel
    const s0 = src[sub], s1 = src[sub + 1], s2 = src[sub + 2], s3 = src[sub + 3];
    a0 += l0 - s0; a1 += l1 - s1; a2 += l2 - s2; a3 += l3 - s3;
    dst[o] = (a0 * ww + (s0 + l0) * fw + 8388608) * UNIT | 0; dst[o + 1] = (a1 * ww + (s1 + l1) * fw + 8388608) * UNIT | 0;
    dst[o + 2] = (a2 * ww + (s2 + l2) * fw + 8388608) * UNIT | 0; dst[o + 3] = (a3 * ww + (s3 + l3) * fw + 8388608) * UNIT | 0;
  }
}

// Every row of px (w x h) through the passes, in place: the passes on two line buffers, the last written back.
function boxRows(px, w, h, radius, ww, fw, passes) {
  let a = new Uint8Array(w * 4), b = new Uint8Array(w * 4);
  for (let y = 0, at = 0; y < h; y++, at += w * 4) {
    boxLine(px, at, a, w, radius, ww, fw);
    for (let k = 1; k < passes; k++) { boxLine(a, 0, b, w, radius, ww, fw); const t = a; a = b; b = t; }
    px.set(a, at);
  }
}

// px (w x h) turned on its side into out (h x w), in blocks so both sides are read and written a cache line at a time.
function transpose(px, w, h, out) {
  const s = new Uint32Array(px.buffer, px.byteOffset, w * h), d = new Uint32Array(out.buffer, out.byteOffset, w * h);
  for (let by = 0; by < h; by += 32) {
    const ey = Math.min(h, by + 32);
    for (let bx = 0; bx < w; bx += 32) {
      const ex = Math.min(w, bx + 32);
      for (let y = by; y < ey; y++) for (let x = bx, i = y * w + bx; x < ex; x++, i++) d[x * h + y] = s[i];
    }
  }
  return out;
}

// ImagingBoxBlur with ImagingGaussianBlur's radius: three passes along every row, then (on the picture turned on its side, as Pillow does)
// three along every column, each rounded to bytes. In place; px must start on a multiple of 4 bytes.
export function boxBlur(px, w, h, floatRadius, passes = 3) {
  const radius = Math.trunc(floatRadius);
  const ww = Math.trunc(f32(16777216 / f32(f32(floatRadius * 2) + 1)));
  const fw = Math.floor((16777216 - (radius * 2 + 1) * ww) / 2);
  boxRows(px, w, h, radius, ww, fw, passes);
  const t = transpose(px, w, h, new Uint8Array(w * h * 4));
  boxRows(t, h, w, radius, ww, fw, passes);
  transpose(t, h, w, px);
  return px;
}

// Image.reduce(d): the rounded mean of each d x d cell (Reduce.c: (sum + n / 2) * (2^32 / (256 n)) >> 24). w and h are whole cells.
export function reduce(px, w, h, d) {
  const rw = w / d, rh = h / d, n = d * d, amend = n >> 1;
  const mult = Math.trunc(f32(4294967296 / (256 * n)));
  const out = new Uint8Array(rw * rh * 4);
  for (let cy = 0; cy < rh; cy++) {
    for (let cx = 0; cx < rw; cx++) {
      let s0 = amend, s1 = amend, s2 = amend, s3 = amend;
      for (let yy = cy * d; yy < cy * d + d; yy++) {
        let i = (yy * w + cx * d) * 4;
        for (let xx = 0; xx < d; xx++, i += 4) { s0 += px[i]; s1 += px[i + 1]; s2 += px[i + 2]; s3 += px[i + 3]; }
      }
      const o = (cy * rw + cx) * 4;
      out[o] = Math.floor((s0 * mult) / 16777216); out[o + 1] = Math.floor((s1 * mult) / 16777216);
      out[o + 2] = Math.floor((s2 * mult) / 16777216); out[o + 3] = Math.floor((s3 * mult) / 16777216);
    }
  }
  return out;
}

// precompute_coeffs + normalize_coeffs_8bpc of Resample.c for the bilinear filter growing inSize pixels to outSize (never shrinking): per
// output pixel its first input pixel (first) and three weights in fixed point of 22 bits (k, the unused ones 0).
function coeffs(inSize, outSize) {
  const scale = inSize / outSize, first = new Int32Array(outSize), k = new Int32Array(outSize * 3);
  for (let xx = 0; xx < outSize; xx++) {
    const center = (xx + 0.5) * scale;
    const xmin = Math.max(0, Math.trunc(center - 1 + 0.5));
    const xmax = Math.min(inSize, Math.trunc(center + 1 + 0.5)) - xmin;
    const w = [0, 0, 0];
    let sum = 0;
    for (let x = 0; x < xmax; x++) { const t = Math.abs(x + xmin - center + 0.5); w[x] = t < 1 ? 1 - t : 0; sum += w[x]; }
    first[xx] = xmin;
    for (let x = 0; x < 3; x++) k[xx * 3 + x] = x < xmax ? Math.trunc(0.5 + (sum ? w[x] / sum : w[x]) * 4194304) : 0;
  }
  return { first, k };
}
const PREC = 1 / 4194304;   // (2^-22: exact)

// Image.resize((w, h), BILINEAR) of rw x rh cells (w, h >= rw, rh): along the rows first, then the columns, each rounded to bytes
// (Resample.c: 2^21 + the weighted sum, shifted right 22 bits, clipped to 0..255; bilinear weights are never negative).
export function enlarge(cells, rw, rh, w, h) {
  const X = coeffs(rw, w), Y = coeffs(rh, h);
  const mid = new Uint8Array(w * rh * 4);
  for (let y = 0; y < rh; y++) {
    const row = y * rw * 4;
    for (let x = 0, o = y * w * 4; x < w; x++, o += 4) {
      const i = row + X.first[x] * 4, k0 = X.k[x * 3], k1 = X.k[x * 3 + 1], k2 = X.k[x * 3 + 2];
      const j = k1 ? i + 4 : i, l = k2 ? i + 8 : i;   // (a weight of 0 reads a pixel that is there, whatever it is)
      for (let c = 0; c < 4; c++) {
        const v = ((2097152 + cells[i + c] * k0 + cells[j + c] * k1 + cells[l + c] * k2) * PREC) | 0;
        mid[o + c] = v > 255 ? 255 : v;
      }
    }
  }
  const out = new Uint8Array(w * h * 4), line = w * 4;
  for (let y = 0; y < h; y++) {
    const a = Y.first[y] * line, k0 = Y.k[y * 3], k1 = Y.k[y * 3 + 1], k2 = Y.k[y * 3 + 2];
    const b = k1 ? a + line : a, c2 = k2 ? a + 2 * line : a;
    for (let i = 0, o = y * line; i < line; i++, o++) {
      const v = ((2097152 + mid[a + i] * k0 + mid[b + i] * k1 + mid[c2 + i] * k2) * PREC) | 0;
      out[o] = v > 255 ? 255 : v;
    }
  }
  return out;
}

// ---- The effects ---------------------------------------------------------------------------------------------------------------------
// A Gaussian blur of s output pixels of a region's pixels (w and h whole cells): fx.soft. Returns a new array.
export function soft(px, w, h, s) {
  const d = cellOf(s);
  if (d === 1) return boxBlur(px.slice(), w, h, boxRadius(f32(s)));
  const cells = reduce(px, w, h, d);
  boxBlur(cells, w / d, h / d, boxRadius(f32(s / d)));
  return enlarge(cells, w / d, h / d, w, h);
}

// The parts of a picture that glow (fx.bright): where its straight luminance L = Y / (65536 A) is above the threshold (Y = 13933 R + 46871 G
// + 4732 B, Rec. 709 in 16-bit fixed point of the premultiplied bytes), the pixel times min(1, (L - threshold) / (1 - threshold)); with a
// tint, the tint times Y / 65536 times that. Rounded half up; alpha the largest of r, g, b.
export function bright(px, threshold, tint = null) {
  const out = new Uint8Array(px.length), cut = threshold * 65536, span = 1 - threshold;
  for (let i = 0; i < px.length; i += 4) {
    const A = px[i + 3], Y = px[i] * LUMA16[0] + px[i + 1] * LUMA16[1] + px[i + 2] * LUMA16[2];
    if (!(Y > cut * A)) continue;
    const w = Math.min(1, (Y / (65536 * A) - threshold) / span);
    let r, g, b;
    if (tint) { const t = (Y / 65536) * w; r = Math.floor(t * tint[0] + 0.5); g = Math.floor(t * tint[1] + 0.5); b = Math.floor(t * tint[2] + 0.5); }
    else { r = Math.floor(px[i] * w + 0.5); g = Math.floor(px[i + 1] * w + 0.5); b = Math.floor(px[i + 2] * w + 0.5); }
    r = r > 255 ? 255 : r; g = g > 255 ? 255 : g; b = b > 255 ? 255 : b;
    out[i] = r; out[i + 1] = g; out[i + 2] = b; out[i + 3] = r > g ? (r > b ? r : b) : (g > b ? g : b);
  }
  return out;
}

// A layer's picture (premultiplied bytes px, pw x ph, its top-left at x, y of an ow x oh output) blurred by `blur` output pixels, and the
// light its glow (glowAt with radius in output pixels) adds (fx.apply): {x, y, w, h, px, light: {x, y, w, h, rgb, strength} | null}.
// The light is only the region's part inside the output; rgb is 3 bytes a pixel.
export function applyFx(x, y, px, pw, ph, ow, oh, blur = 0, glow = null) {
  let out = { x, y, w: pw, h: ph, px, light: null };
  if (blur >= BLUR_MIN) {
    const reg = regionOf([x, y, x + pw, y + ph], blur, ow, oh), rw = reg[2] - reg[0], rh = reg[3] - reg[1];
    const all = soft(regionPixels(x, y, px, pw, ph, reg, ow, oh), rw, rh, blur);
    const w = Math.min(reg[2], ow) - reg[0], h = Math.min(reg[3], oh) - reg[1];
    out = { x: reg[0], y: reg[1], w, h, px: crop(all, rw, w, h, 4), light: null };
  }
  if (glow && glow.strength > 0 && glow.radius >= BLUR_MIN) {
    const s = glow.radius, reg = regionOf([out.x, out.y, out.x + out.w, out.y + out.h], s, ow, oh), rw = reg[2] - reg[0], rh = reg[3] - reg[1];
    const g = soft(regionPixels(out.x, out.y, bright(out.px, glow.threshold, glow.tint), out.w, out.h, reg, ow, oh), rw, rh, s);
    const w = Math.min(reg[2], ow) - reg[0], h = Math.min(reg[3], oh) - reg[1];
    let any = false;
    for (let i = 3; i < g.length && !any; i += 4) any = g[i] > 0;
    if (any) {
      const rgb = new Uint8Array(w * h * 3);
      for (let yy = 0; yy < h; yy++) for (let xx = 0; xx < w; xx++) { const i = (yy * rw + xx) * 4, o = (yy * w + xx) * 3; rgb[o] = g[i]; rgb[o + 1] = g[i + 1]; rgb[o + 2] = g[i + 2]; }
      out.light = { x: reg[0], y: reg[1], w, h, rgb, strength: glow.strength };
    }
  }
  return out;
}
// The top-left w x h of a picture `rw` pixels wide (n bytes a pixel).
function crop(px, rw, w, h, n) {
  if (w === rw) return px.subarray(0, w * h * n);
  const out = new Uint8Array(w * h * n);
  for (let y = 0; y < h; y++) out.set(px.subarray(y * rw * n, (y * rw + w) * n), y * w * n);
  return out;
}

// The light as canvas pixels (straight alpha, for putImageData): min(255, strength x rgb) per channel, with alpha the largest of them, so that a
// 'lighter' draw adds exactly that light (fx.add_light).
export function lightPixels(light) {
  const { w, h, rgb, strength } = light, out = new Uint8ClampedArray(w * h * 4);
  for (let i = 0, o = 0; i < rgb.length; i += 3, o += 4) {
    const r = Math.min(255, rgb[i] * strength), g = Math.min(255, rgb[i + 1] * strength), b = Math.min(255, rgb[i + 2] * strength);
    const a = Math.max(r, g, b);
    if (!(a > 0)) continue;
    out[o] = (r * 255) / a; out[o + 1] = (g * 255) / a; out[o + 2] = (b * 255) / a; out[o + 3] = a;
  }
  return out;
}
