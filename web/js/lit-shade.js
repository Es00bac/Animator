// The light on surfaces, one sample at a time: the arithmetic of animator/lit_render.py (shade, head_paint, sky_color, floor_color, fog_mix) and,
// written out in GLSL, of lit-gl.js. Change the three together (docs/design.md "Lit look"; tests/test_lit.py compares pictures).
//
// Everything works in the linear space that squares stored colors; vectors are [x, y, z] arrays.
import { EYE_DIRS } from './lit-geom.js';

export const C = {
  KEY_EDGE: [-0.02, 0.02], FILL_EDGE: [-0.14, -0.08], RIM_FRES: [0.50, 0.58], RIM_FACE: [-0.05, 0.25], RIM_BASE: 0.4,
  SPEC_EDGE: [0.972, 0.982], FLOOR_SPEC_EDGE: [0.9945, 0.9975], FLOOR_SPEC: 0.35,
  SKY_RIM: 0.30, SKY_RIM_FRES: [0.55, 0.90], OUTLINE: 0.55, BLOOM_FROM: 0.72, BLOOM_GAIN: 1.5,
  GRID_ALPHA: 0.16, GRID_FADE: 45.0, GRID_SOFT: 2.0, CONTACT: 0.45, HAZE: 140.0, SKY_LIFT: 0.7, FOG_SKY_BAND: 0.25,
  EYE_COLOR: [0.02, 0.015, 0.02], MOUTH_COLOR: [0.05, 0.016, 0.02], TEETH_COLOR: [0.8, 0.76, 0.7],
};
// [shape, a, b, dy]: a rectangle (half width, half height) or an ellipse (radii at an offset above the resting line)
export const MOUTHS = [['rect', 0.24, 0.045, 0.0], ['rect', 0.2, 0.03, 0.0], ['ellipse', 0.12, 0.055, 0.0], ['ellipse', 0.17, 0.10, 0.01],
  ['ellipse', 0.085, 0.095, 0.01], ['rect', 0.2, 0.04, 0.0], ['rect', 0.3, 0.05, 0.0]];   // indexed by lit-geom MOUTH codes (rest, closed, small, wide, round, teeth, ee)
export const TEETH = 5;

export const sstep = (a, b, x) => { let t = (x - a) / (b - a); t = t < 0 ? 0 : t > 1 ? 1 : t; return t * t * (3 - 2 * t); };
const clamp01 = (x) => (x < 0 ? 0 : x > 1 ? 1 : x);
const dot3 = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];

// What a render looks at: the look and the lights worked out for shading (lit_render.Scene). look: lit-data effectiveLook; lights: lit-data lightsAt.
export function makeScene(look, lights, eye, floor, focal) {
  const amb = [0, 0, 0], litSum = [0, 0, 0];
  let nAmb = 0;
  for (const L of lights) {
    const c = L.rgb.map((x) => x * L.intensity);
    if (L.role === 'ambient') { for (let k = 0; k < 3; k++) amb[k] += c[k]; nAmb++; } else if (L.role === 'key' || L.role === 'fill') for (let k = 0; k < 3; k++) litSum[k] += c[k];
  }
  const a = nAmb ? amb : [...look.ambient];
  const expo = 1.0 / Math.max(1.0, Math.max(...a.map((x, k) => x + litSum[k])));
  return { look, lights, eye, floor, focal, amb: a, expo, ambE: a.map((x) => x * expo) };
}

export const lightCoef = (L, expo) => { const k = L.intensity * (L.role === 'key' || L.role === 'fill' ? expo : 1.0); return L.rgb.map((x) => x * k); };

// P position, N unit normal, V unit vector to the eye, A albedo, sp specular strength: linear rgb
export function shade(S, P, N, V, A, sp, figure = false, rim = false, specEdge = C.SPEC_EDGE) {
  const irr = [...S.ambE];
  const spec = [0, 0, 0];
  let fres = null;
  for (const L of S.lights) {
    const role = L.role;
    if (role === 'ambient') continue;
    const c = lightCoef(L, S.expo);
    let ldir, d2 = null;
    if (L.dir) ldir = L.dir;
    else {
      const dv = [L.pos[0] - P[0], L.pos[1] - P[1], L.pos[2] - P[2]];
      d2 = dot3(dv, dv);
      const inv = 1 / Math.sqrt(Math.max(d2, 1e-8));
      ldir = [dv[0] * inv, dv[1] * inv, dv[2] * inv];
    }
    const ndl = dot3(N, ldir);
    if (role === 'rim') {
      if (!rim) continue;
      if (fres === null) fres = 1 - clamp01(dot3(N, V));
      const m = sstep(C.RIM_FRES[0], C.RIM_FRES[1], fres) * sstep(C.RIM_FACE[0], C.RIM_FACE[1], ndl);
      for (let k = 0; k < 3; k++) spec[k] += (A[k] * (1 - C.RIM_BASE) + C.RIM_BASE) * m * c[k];
      continue;
    }
    const edge = role === 'fill' ? C.FILL_EDGE : C.KEY_EDGE;
    let step = sstep(edge[0], edge[1], ndl);
    if (role === 'practical' && d2 !== null) step *= 1 / (1 + d2 / (L.radius * L.radius));
    for (let k = 0; k < 3; k++) irr[k] += c[k] * step;
    if (sp > 0 && (role === 'key' || role === 'practical')) {
      const H = [ldir[0] + V[0], ldir[1] + V[1], ldir[2] + V[2]];
      const hn = 1 / Math.sqrt(Math.max(dot3(H, H), 1e-8));
      const hl = sstep(specEdge[0], specEdge[1], dot3(N, H) * hn) * step * sp;
      for (let k = 0; k < 3; k++) spec[k] += c[k] * hl;
    }
  }
  const rgb = [A[0] * irr[0] + spec[0], A[1] * irr[1] + spec[1], A[2] * irr[2] + spec[2]];
  if (figure) {
    if (fres === null) fres = 1 - clamp01(dot3(N, V));
    const r = sstep(C.SKY_RIM_FRES[0], C.SKY_RIM_FRES[1], fres) * C.SKY_RIM;
    for (let k = 0; k < 3; k++) rgb[k] += S.look.sky_hor[k] * (A[k] * 0.6 + 0.4) * r;
  }
  return rgb;
}

export function fogMix(S, rgb, dist) {
  const fog = S.look.fog;
  if (!fog) return rgb;
  const t = sstep(fog.near, fog.far, dist);
  return [rgb[0] + (fog.color[0] - rgb[0]) * t, rgb[1] + (fog.color[1] - rgb[1]) * t, rgb[2] + (fog.color[2] - rgb[2]) * t];
}

// The heads' own pixels from their unit-sphere direction s and their material row: hair over the back and the crown, two eyes (a bar while shut),
// the mouth, over the skin. Returns [albedo, specular strength].
export function headPaint(A, sp, s, row) {
  const [x, y, z] = s;
  const hair = Math.max(1 - sstep(-0.17, -0.13, z), sstep(0.53, 0.57, y) * (1 - sstep(0.33, 0.37, z)));
  A = [A[0] + (row[6] - A[0]) * hair, A[1] + (row[7] - A[1]) * hair, A[2] + (row[8] - A[2]) * hair];
  sp = sp + (row[11] - sp) * hair;
  const on = sstep(0.78, 0.82, z);
  const shut = row[10] > 0.5;
  let eyes = 0;
  for (const e of EYE_DIRS) {
    const n = Math.hypot(...e), ex = e[0] / n, ey = e[1] / n, ez = e[2] / n;
    const dist = Math.sqrt((x - ex) ** 2 + (y - ey) ** 2 + (z - ez) ** 2);
    const dotE = 1 - sstep(0.065, 0.095, dist);
    const bar = (1 - sstep(0.075, 0.095, Math.abs(x - ex))) * (1 - sstep(0.012, 0.022, Math.abs(y - ey)));
    eyes = Math.max(eyes, shut ? bar : dotE);
  }
  const mix = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
  A = mix(A, C.EYE_COLOR, eyes * on);
  const code = Math.round(row[9]);
  const mx = x, my = y + 0.47;       // the resting line of the mouth sits 0.47 below the middle of the face
  const [kind, a, b, dy] = MOUTHS[code] || MOUTHS[0];
  const sd = kind === 'rect' ? Math.max(Math.abs(mx) - a, Math.abs(my) - b)
    : (Math.sqrt((mx / a) ** 2 + ((my - dy) / b) ** 2) - 1) * Math.min(a, b);
  const teeth = code === TEETH ? 1 - sstep(-0.006, 0.006, Math.max(Math.abs(mx) - 0.17, Math.abs(my) - 0.012)) : 0;
  const mouth = (1 - sstep(-0.008, 0.008, sd)) * on;
  A = mix(A, C.MOUTH_COLOR, mouth);
  A = mix(A, C.TEETH_COLOR, teeth * on);
  return [A, sp];
}

export function skyColor(S, ry, rn) {
  const e = ry / rn;
  let t = clamp01(e * (1 / C.SKY_LIFT));
  t = t * t * (3 - 2 * t);
  const top = S.look.sky_top, hor = S.look.sky_hor;
  let rgb = [hor[0] + (top[0] - hor[0]) * t, hor[1] + (top[1] - hor[1]) * t, hor[2] + (top[2] - hor[2]) * t];
  const fog = S.look.fog;
  if (fog) {
    const band = 1 - sstep(0, C.FOG_SKY_BAND, e);
    rgb = rgb.map((c, k) => c + (fog.color[k] - c) * band);
  }
  return rgb;
}

// The floor along a ray that points down (r the unnormalized ray, rn its length): [rgb, z]. figures: [{pos, height}] for the dark pools under them.
export function floorColor(S, r, rn, figures, focalScale = 1) {
  const E = S.eye;
  const t = -E[1] / r[1];
  const P = [E[0] + r[0] * t, 0, E[2] + r[2] * t];
  const V = [-r[0] / rn, -r[1] / rn, -r[2] / rn];
  let rgb = shade(S, P, [0, 1, 0], V, S.look.ground, C.FLOOR_SPEC, false, false, C.FLOOR_SPEC_EDGE);
  const dist = t * rn;
  const gx = Math.abs(P[0] - Math.floor(P[0] + 0.5)), gz = Math.abs(P[2] - Math.floor(P[2] + 0.5));
  const fp = dist * (focalScale / S.focal) / Math.max(-r[1] / rn, 0.2);
  const line = Math.max(clamp01(1 - gx / (0.8 * fp)), clamp01(1 - gz / (0.8 * fp)));
  const fade = clamp01(1 - dist * (1 / C.GRID_FADE));
  const gk = 1 - C.GRID_ALPHA * line * fade;
  rgb = rgb.map((c) => c * gk);
  for (const fg of figures) {
    const rr = 0.3 * fg.height / 1.7;
    const g = Math.exp(-((P[0] - fg.pos[0]) ** 2 + (P[2] - fg.pos[2]) ** 2) / (rr * rr));
    const k = 1 - C.CONTACT * g;
    rgb = rgb.map((c) => c * k);
  }
  if (S.look.fog) rgb = fogMix(S, rgb, dist);
  else {
    const haze = 1 - Math.exp(-dist / C.HAZE), hor = S.look.sky_hor;
    rgb = rgb.map((c, k) => c + (hor[k] - c) * haze);
  }
  return [rgb, t];
}
