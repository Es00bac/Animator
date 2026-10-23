// The lit animatic on the CPU (docs/design.md "Lit look"): the same picture as animator/lit_render.py and lit-gl.js, by plain loops. It is what draws
// without WebGL (at a smaller size) and what tests/test_lit.py compares the other two with. Change the three together.
//
// Everything opaque (blocks and characters) goes into one z-buffer at twice the resolution (SS x SS samples a pixel); each visible sample is shaded
// on its own, a pixel is the mean of its samples. Then see-through blocks are blended, the characters are outlined, bright things glow.
import { apply, blockMatrix, cameraAt, cameraBasis, objectsAt } from './rig3d.js';
import { effectiveLook, lightsAt } from './lit-data.js';
import { buildBlock, buildFigure } from './lit-geom.js';
import { C, fogMix, floorColor, headPaint, makeScene, shade, skyColor, sstep } from './lit-shade.js';

export const SS = 2;
const NEAR = 0.05, BIG = 1e9;
const COLS = 15;   // a material row: the 12 of lit-geom, then 12 rim allowed, 13 character, 14 opacity

// The camera a picture is made for: its place and axes, the focal length in pixels and the principal point. fov is vertical; the picture is w x h.
// Whether any of a block can be on the picture: not wholly behind the lens, nor wholly off one side of it (its bounding box, through the camera). A scene holds
// every set its cuts visit (an episode's opening: 1,667 blocks) and one cut sees a few dozen; a block left out changes no pixel, since blocks cast no shadows (lit_render.py: guide._in_view).
export function inView(ob, V) {
  const R = blockMatrix(ob), [w, h, d] = (ob.size || [1, 1, 1]).map((v) => Math.max(Math.abs(+v), 1e-3)), pos = ob.pos || [0, 0, 0];
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity, behind = 0;
  for (const y of [0, h]) {
    for (const [sx, sz] of [[-1, -1], [1, -1], [1, 1], [-1, 1]]) {
      const q = apply(R, [sx * w / 2, y, sz * d / 2]);
      const dx = pos[0] + q[0] - V.E[0], dy = pos[1] + q[1] - V.E[1], dz = pos[2] + q[2] - V.E[2];
      const z = dx * V.fwd[0] + dy * V.fwd[1] + dz * V.fwd[2];
      if (z <= NEAR) { behind++; continue; }
      const k = V.focal / z, x = V.cx + (dx * V.right[0] + dy * V.right[1] + dz * V.right[2]) * k, yy = V.cy - (dx * V.up[0] + dy * V.up[1] + dz * V.up[2]) * k;
      if (x < x0) x0 = x;
      if (x > x1) x1 = x;
      if (yy < y0) y0 = yy;
      if (yy > y1) y1 = yy;
    }
  }
  if (behind === 8) return false;
  if (behind) return true;   // through the lens plane: its outline on the picture is not this box
  return x1 >= 0 && y1 >= 0 && x0 <= V.w && y0 <= V.h;
}

export function viewOf(cam, w, h, over = {}) {
  const { right, up, fwd } = cameraBasis(cam);
  return { E: cam.pos, right, up, fwd, w, h, focal: over.focal ?? (h / 2) / Math.tan(((cam.fov ?? 35) * Math.PI) / 360), cx: over.cx ?? w / 2, cy: over.cy ?? h / 2 };
}
// Where the characters are in a picture, for picking and for the frame of a gizmo: [{id, box: [x0, y0, x1, y1]}] in its pixels (box null when none of
// one is in front of the lens).
export function figureBoxes(V, figures, members) {
  return figures.map((fg, i) => {
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    const tri = fg.tri;
    for (let o = 0; o < tri.length; o += 3) {
      const dx = tri[o] - V.E[0], dy = tri[o + 1] - V.E[1], dz = tri[o + 2] - V.E[2];
      const z = dx * V.fwd[0] + dy * V.fwd[1] + dz * V.fwd[2];
      if (z <= NEAR) continue;
      const k = V.focal / z, x = V.cx + (dx * V.right[0] + dy * V.right[1] + dz * V.right[2]) * k, y = V.cy - (dx * V.up[0] + dy * V.up[1] + dz * V.up[2]) * k;
      if (x < x0) x0 = x;
      if (x > x1) x1 = x;
      if (y < y0) y0 = y;
      if (y > y1) y1 = y;
    }
    return { id: members[i].id, box: x1 >= x0 ? [x0, y0, x1, y1] : null };
  });
}
const rayAt = (V, px, py) => {   // the unnormalized ray through pixel-space point (px, py): right * x + up * y + fwd, and its length
  const x = (px - V.cx) / V.focal, y = -(py - V.cy) / V.focal;
  return [[0, 1, 2].map((k) => V.right[k] * x + V.up[k] * y + V.fwd[k]), Math.sqrt(x * x + y * y + 1)];
};

// Concatenate the figures' and the blocks' triangles: {n, tri, nrm, sph, mat (a row index per triangle), table (rows of COLS), owner (the figure index or -1)}
function gather(blocks, figures) {
  const n = blocks.reduce((s, b) => s + b.tri.length / 9, 0) + figures.reduce((s, f) => s + f.mat.length, 0);
  const out = { n, tri: new Float64Array(n * 9), nrm: new Float64Array(n * 9), sph: new Float64Array(n * 9), mat: new Int32Array(n), owner: new Int32Array(n).fill(-1), izt: new Float64Array(n * 3), table: [] };
  let at = 0;
  blocks.forEach((b) => {
    const t = b.tri.length / 9, row = out.table.length;
    out.table.push([...b.color, b.emissive, b.spec, 0, 0, 0, 0, 0, 0, 0, b.round ? 1 : 0, 0, b.opacity]);
    out.tri.set(b.tri, at * 9); out.nrm.set(b.nrm, at * 9); out.mat.fill(row, at, at + t);
    at += t;
  });
  figures.forEach((f, fi) => {
    const t = f.mat.length, base = out.table.length;
    for (let r = 0; r < f.table.length / 12; r++) out.table.push([...f.table.slice(r * 12, r * 12 + 12), 1, 1, 1]);
    out.tri.set(f.tri, at * 9); out.nrm.set(f.nrm, at * 9); out.sph.set(f.sph, at * 9);
    for (let i = 0; i < t; i++) { out.mat[at + i] = base + f.mat[i]; out.owner[at + i] = fi; }
    at += t;
  });
  return out;
}

// Rasterize triangles `list` (indices into G) into the samples (W2 x H2): inverse depth zb, the triangle tid and its barycentrics (b1, b2). With
// `keepNearest` the z-buffer is the test (opaque things); without, every covered sample is reported through `visit(s, t, b1, b2, iz)` (see-through blocks).
function raster(V, G, list, W2, H2, zb, tid, bb, visit) {
  const E = V.E, ss = SS;
  for (const t of list) {
    const o = t * 9;
    const P = [[G.tri[o], G.tri[o + 1], G.tri[o + 2]], [G.tri[o + 3], G.tri[o + 4], G.tri[o + 5]], [G.tri[o + 6], G.tri[o + 7], G.tri[o + 8]]];
    const e1 = [P[1][0] - P[0][0], P[1][1] - P[0][1], P[1][2] - P[0][2]], e2 = [P[2][0] - P[0][0], P[2][1] - P[0][1], P[2][2] - P[0][2]];
    const n = [e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2], e1[0] * e2[1] - e1[1] * e2[0]];
    if (n[0] * (E[0] - P[0][0]) + n[1] * (E[1] - P[0][1]) + n[2] * (E[2] - P[0][2]) <= 0) continue;   // faces away
    const sx = [], sy = [], iz = [];
    let ok = true;
    for (const p of P) {
      const d = [p[0] - E[0], p[1] - E[1], p[2] - E[2]];
      const z = d[0] * V.fwd[0] + d[1] * V.fwd[1] + d[2] * V.fwd[2];
      if (z <= NEAR) { ok = false; break; }
      const k = V.focal * ss / z;
      sx.push(V.cx * ss + (d[0] * V.right[0] + d[1] * V.right[1] + d[2] * V.right[2]) * k);
      sy.push(V.cy * ss - (d[0] * V.up[0] + d[1] * V.up[1] + d[2] * V.up[2]) * k);
      iz.push(1 / z);
    }
    if (!ok) continue;
    if (G.izt) { G.izt[3 * t] = iz[0]; G.izt[3 * t + 1] = iz[1]; G.izt[3 * t + 2] = iz[2]; }
    const dx1 = sx[1] - sx[0], dy1 = sy[1] - sy[0], dx2 = sx[2] - sx[0], dy2 = sy[2] - sy[0];
    const area = dx1 * dy2 - dx2 * dy1;
    if (Math.abs(area) <= 0.02) continue;
    const y0 = Math.max(0, Math.ceil(Math.min(sy[0], sy[1], sy[2]) - 0.5)), y1 = Math.min(H2, Math.ceil(Math.max(sy[0], sy[1], sy[2]) - 0.5));
    const x0 = Math.max(0, Math.ceil(Math.min(sx[0], sx[1], sx[2]) - 0.5)), x1 = Math.min(W2, Math.ceil(Math.max(sx[0], sx[1], sx[2]) - 0.5));
    for (let y = y0; y < y1; y++) {
      const py = y + 0.5 - sy[0];
      for (let x = x0; x < x1; x++) {
        const px = x + 0.5 - sx[0];
        const b1 = (px * dy2 - py * dx2) / area, b2 = (py * dx1 - px * dy1) / area, b0 = 1 - b1 - b2;
        if (b0 < 0 || b1 < 0 || b2 < 0) continue;
        const z = b0 * iz[0] + b1 * iz[1] + b2 * iz[2];
        const s = y * W2 + x;
        if (visit) { visit(s, t, b1, b2, b0, iz, z); continue; }
        if (z > zb[s]) { zb[s] = z; tid[s] = t; bb[2 * s] = b1; bb[2 * s + 1] = b2; }
      }
    }
  }
}

function box(src, w, h, axis, r) {   // one box blur of radius r along axis 0 (columns) or 1 (rows), edges repeated
  const out = new Float32Array(src.length), n = axis === 0 ? w : h, m = axis === 0 ? h : w, k = 1 / (2 * r + 1);
  for (let j = 0; j < m; j++) {
    const at = (i) => (axis === 0 ? j * w + i : i * w + j);
    let sum = 0;
    for (let i = -r; i <= r; i++) sum += src[at(Math.min(n - 1, Math.max(0, i)))];
    for (let i = 0; i < n; i++) {
      out[at(i)] = sum * k;
      sum += src[at(Math.min(n - 1, i + r + 1))] - src[at(Math.max(0, i - r))];
    }
  }
  return out;
}
const blur = (a, w, h, r) => { for (let i = 0; i < 3; i++) a = box(box(a, w, h, 0, r), w, h, 1, r); return a; };

// the glow: what is brighter than BLOOM_FROM (and what glows), blurred at a quarter of the size, added back (lit_render._bloom)
function bloom(rgb, emap, w, h, amount) {
  const q = 4, W4 = Math.ceil(w / q), H4 = Math.ceil(h / q);
  const small = [0, 1, 2].map(() => new Float32Array(W4 * H4));
  const cnt = new Float32Array(W4 * H4);
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
    const i = y * w + x, r = rgb[0][i], g = rgb[1][i], b = rgb[2][i];
    const s = Math.max(Math.min(1, Math.max(0, (Math.max(r, g, b) - C.BLOOM_FROM) / (1 - C.BLOOM_FROM))), emap[i]);
    const j = ((y / q) | 0) * W4 + ((x / q) | 0);
    small[0][j] += r * s; small[1][j] += g * s; small[2][j] += b * s; cnt[j]++;
  }
  for (let j = 0; j < cnt.length; j++) for (let c = 0; c < 3; c++) small[c][j] /= cnt[j];
  const glow = [0, 1, 2].map(() => new Float32Array(W4 * H4));
  for (const [rad, wt] of [[Math.max(1, Math.round(0.017 * H4)), 0.55], [Math.max(2, Math.round(0.06 * H4)), 0.45]]) {
    for (let c = 0; c < 3; c++) { const b = blur(small[c], W4, H4, rad); for (let j = 0; j < b.length; j++) glow[c][j] += b[j] * wt; }
  }
  const k = amount * C.BLOOM_GAIN, out = [0, 1, 2].map(() => new Float32Array(w * h));
  for (let y = 0; y < h; y++) {   // bilinear, the pixel centers of both pictures aligned
    const fy = Math.min(H4 - 1, Math.max(0, (y + 0.5) * (H4 / h) - 0.5)), y0 = Math.floor(fy), y1 = Math.min(H4 - 1, y0 + 1), ty = fy - y0;
    for (let x = 0; x < w; x++) {
      const fx = Math.min(W4 - 1, Math.max(0, (x + 0.5) * (W4 / w) - 0.5)), x0 = Math.floor(fx), x1 = Math.min(W4 - 1, x0 + 1), tx = fx - x0;
      for (let c = 0; c < 3; c++) {
        const g = glow[c];
        out[c][y * w + x] = k * ((g[y0 * W4 + x0] * (1 - tx) + g[y0 * W4 + x1] * tx) * (1 - ty) + (g[y1 * W4 + x0] * (1 - tx) + g[y1 * W4 + x1] * tx) * ty);
      }
    }
  }
  return out;
}

// The picture: {data: Uint8ClampedArray RGBA, width, height}. o: {castIds (null: every character), scene (false: the characters alone on transparency, blocks only hide
// them), camera, view (focal, cx, cy: the part of the camera's picture drawn), lightCam (the camera a shot without lights is lit from the side of; the Rig & staging
// view's editor views look from elsewhere than the shot), mouths {cast id: shape}, eyes {cast id: 'blink'}, parts (an array that is given the characters' boxes: figureBoxes)}.
export function renderLitCPU(rig, shot, f, w, h, o = {}) {
  const camd = o.camera || cameraAt(shot, f);
  const V = viewOf(camd, w, h, o.view || {});
  const look = effectiveLook(shot), lights = lightsAt(shot, f, o.lightCam || camd);
  const S = makeScene(look, lights, V.E, V.E[1] > 0.02, V.focal);
  const scene = o.scene !== false;
  const cast = shot.cast || [];
  const chosen = cast.filter((c) => !o.castIds || o.castIds.includes(c.id));
  const objs = objectsAt(shot, f).filter((ob) => inView(ob, V)).map((ob) => ({ ob, b: buildBlock(ob, blockMatrix(ob)) }));
  const solid = objs.filter((x) => x.b.opacity >= 0.999).map((x) => x.b), glass = objs.filter((x) => x.b.opacity < 0.999);
  const figures = chosen.map((c) => buildFigure(rig, c, f, cast.indexOf(c), { mouth: o.mouths ? o.mouths[c.id] ?? null : null, blink: o.eyes ? o.eyes[c.id] === 'blink' : false }));
  if (o.parts) o.parts.push(...figureBoxes(V, figures, chosen));
  const G = gather(solid, figures);
  const W2 = w * SS, H2 = h * SS, N2 = W2 * H2;
  const zb = new Float32Array(N2), tid = new Int32Array(N2).fill(-1), bb = new Float32Array(N2 * 2);
  raster(V, G, Array.from({ length: G.n }, (_, i) => i), W2, H2, zb, tid, bb, null);
  const mine = new Set(chosen.map((c) => c.id));   // (what a character holds is drawn with it when scene is false: a block's own material row is its index)
  // shade the samples
  const col = new Float32Array(N2 * 3), zs = new Float32Array(N2).fill(BIG);
  const nbg = new Float32Array(w * h), cover = new Float32Array(w * h), emap = new Float32Array(w * h);
  const q = 1 / (SS * SS);
  for (let s = 0; s < N2; s++) {
    const t = tid[s], px = ((s % W2) >> 1), py = ((s / W2) | 0) >> 1, pi = py * w + px;
    if (t < 0) { nbg[pi]++; continue; }
    const sxp = (s % W2 + 0.5) / SS, syp = (((s / W2) | 0) + 0.5) / SS;
    const [r, rn] = rayAt(V, sxp, syp);
    const b1 = bb[2 * s], b2 = bb[2 * s + 1], b0 = 1 - b1 - b2;
    const o9 = t * 9;
    const iz = [G.izt[3 * t], G.izt[3 * t + 1], G.izt[3 * t + 2]];
    const qv = [b0 * iz[0], b1 * iz[1], b2 * iz[2]];
    const qs = qv[0] + qv[1] + qv[2], z = 1 / qs;
    const wv = qv.map((x) => x / qs);
    const interp = (arr) => [0, 1, 2].map((k) => wv[0] * arr[o9 + k] + wv[1] * arr[o9 + 3 + k] + wv[2] * arr[o9 + 6 + k]);
    let N = interp(G.nrm);
    const nl = Math.hypot(...N) || 1e-9;
    N = N.map((x) => x / nl);
    const row = G.table[G.mat[t]];
    let A = [row[0], row[1], row[2]], sp = row[4];
    const own = G.owner[t];
    if (row[5] > 0.5) {
      let sv = interp(G.sph);
      const sl = Math.hypot(...sv) || 1e-9;
      sv = sv.map((x) => x / sl);
      [A, sp] = headPaint(A, sp, sv, row);
    }
    const P = [V.E[0] + r[0] * z, V.E[1] + r[1] * z, V.E[2] + r[2] * z];
    const Vv = [-r[0] / rn, -r[1] / rn, -r[2] / rn];
    let rgb = shade(S, P, N, Vv, A, sp, row[13] > 0.5, row[12] > 0.5);
    if (own < 0) {   // a block: emissive is unlit, the color itself
      rgb = rgb.map((c, k) => c + (A[k] - c) * row[3]);
      emap[pi] += q * row[3];
    }
    rgb = fogMix(S, rgb, z * rn);
    col[3 * s] = rgb[0]; col[3 * s + 1] = rgb[1]; col[3 * s + 2] = rgb[2];
    zs[s] = z;
    if (own >= 0) cover[pi] += q;
  }
  // the floor and the sky, once a pixel: the samples no triangle covers show it
  const bg = new Float32Array(w * h * 3), bgz = new Float32Array(w * h);
  const figInfo = figures.map((fg) => ({ pos: fg.pos, height: fg.height }));
  if (scene) {
    for (let py = 0; py < h; py++) for (let px = 0; px < w; px++) {
      const pi = py * w + px;
      if (!nbg[pi]) continue;
      const [r, rn] = rayAt(V, px + 0.5, py + 0.5);
      let rgb, z = BIG;
      if (S.floor && r[1] < -1e-5) { [rgb, z] = floorColor(S, r, rn, figInfo, C.GRID_SOFT); } else rgb = skyColor(S, r[1], rn);
      bg[3 * pi] = rgb[0]; bg[3 * pi + 1] = rgb[1]; bg[3 * pi + 2] = rgb[2]; bgz[pi] = z;
    }
    for (let s = 0; s < N2; s++) {   // (the samples no triangle covers show it: a see-through block is blended over them like over any other)
      if (tid[s] >= 0) continue;
      const pi = (((s / W2) | 0) >> 1) * w + ((s % W2) >> 1);
      zs[s] = bgz[pi]; col[3 * s] = bg[3 * pi]; col[3 * s + 1] = bg[3 * pi + 1]; col[3 * s + 2] = bg[3 * pi + 2];
    }
  }
  // see-through blocks, far to near: blended over every sample they are in front of
  const dist = (g) => Math.hypot(...[0, 1, 2].map((k) => g.ob.pos[k] - V.E[k]));
  if (scene) {
    const order = glass.slice().sort((a, b) => dist(b) - dist(a));
    for (const g of order) {
      const GG = gather([g.b], []);
      const row = GG.table[0];
      raster(V, GG, Array.from({ length: GG.n }, (_, i) => i), W2, H2, null, null, null, (s, t, b1, b2, b0, iz, zi) => {
        const z = 1 / zi;
        if (!(z < zs[s] + 1e-4)) return;
        const o9 = t * 9, wv = [b0 * iz[0], b1 * iz[1], b2 * iz[2]], sum = wv[0] + wv[1] + wv[2];
        const ww = wv.map((x) => x / sum);
        let N = [0, 1, 2].map((k) => ww[0] * GG.nrm[o9 + k] + ww[1] * GG.nrm[o9 + 3 + k] + ww[2] * GG.nrm[o9 + 6 + k]);
        const nl = Math.hypot(...N) || 1e-9;
        N = N.map((x) => x / nl);
        const [r, rn] = rayAt(V, (s % W2 + 0.5) / SS, (((s / W2) | 0) + 0.5) / SS);
        const P = [V.E[0] + r[0] * z, V.E[1] + r[1] * z, V.E[2] + r[2] * z];
        const A = [row[0], row[1], row[2]];
        let c = shade(S, P, N, [-r[0] / rn, -r[1] / rn, -r[2] / rn], A, row[4], false, row[12] > 0.5);
        c = c.map((x, k) => x + (A[k] - x) * row[3]);
        c = fogMix(S, c, z * rn);
        const a = row[14];
        for (let k = 0; k < 3; k++) col[3 * s + k] = col[3 * s + k] * (1 - a) + c[k] * a;
      });
    }
  }
  // the pixels: the mean of their samples (the floor and the sky in the ones no triangle covers)
  const rgb = [0, 1, 2].map(() => new Float32Array(w * h));
  const alpha = new Float32Array(w * h);
  for (let s = 0; s < N2; s++) {
    const pi = (((s / W2) | 0) >> 1) * w + ((s % W2) >> 1);
    if (tid[s] >= 0 && !scene && G.owner[tid[s]] < 0 && !mine.has(solid[G.mat[tid[s]]].holder)) continue;   // a block no character holds
    if (tid[s] < 0 && !scene) continue;
    for (let k = 0; k < 3; k++) rgb[k][pi] += col[3 * s + k] * q;
    alpha[pi] += q;
  }
  // the dark line just inside a character's silhouette
  if (figures.length && C.OUTLINE) {
    const px = Math.max(1, Math.round(h / 540));
    const at = (x, y) => (x < 0 || y < 0 || x >= w || y >= h ? 0 : cover[y * w + x]);
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
      const c = cover[y * w + x];
      if (!c) continue;
      const inner = Math.min(at(x - px, y), at(x + px, y), at(x, y - px), at(x, y + px));
      const k = 1 - C.OUTLINE * c * (1 - inner);
      rgb[0][y * w + x] *= k; rgb[1][y * w + x] *= k; rgb[2][y * w + x] *= k;
    }
  }
  if (scene && look.bloom > 0) {
    const glow = bloom(rgb, emap, w, h, look.bloom);
    for (let c = 0; c < 3; c++) for (let i = 0; i < w * h; i++) rgb[c][i] += glow[c][i];
  }
  const data = new Uint8ClampedArray(w * h * 4);
  for (let i = 0; i < w * h; i++) {
    const a = scene ? 1 : Math.min(1, alpha[i]);
    const inv = scene ? 1 : (a > 1e-6 ? 1 / a : 0);
    for (let c = 0; c < 3; c++) data[4 * i + c] = Math.sqrt(Math.min(1, Math.max(0, rgb[c][i] * inv))) * 255 + 0.5;
    data[4 * i + 3] = a * 255 + 0.5;
  }
  return { data, width: w, height: h };
}
