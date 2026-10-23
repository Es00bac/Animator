// Holdout mattes for the browser compositor (docs/design.md "Holdouts (layer.matte, image layers)"): the mask of the layout
// blocks as the staging camera sees them, the same arithmetic as animator/compose.py block_matte.
//
// blockMask() casts one ray through every pixel center of a half-resolution grid (mw x mh = half the picture, at least 8) and
// tests it against each block exactly as guide._Block.entry does (boxes by slabs, cylinders and spheres as quadrics, a ray that
// starts inside a block misses it), so the binary grid is the one an export gets. compose.py then smooths it up to the full
// picture with a bilinear resize; the plate renderer does the same (compositor-gl.js: a LINEAR-filtered texture on the GPU,
// maskPixels() below on the CPU), so the edge is antialiased in the same way. Only the pixels a block can reach are tested
// (its outline seen from the camera, widened a little), and since the rays that hit a solid form a cone, so the pixels do, each
// row of a block is filled between its first and last hit. Where compose.py's arithmetic differs from the geometry (a ray
// along a cylinder's axis, which guide._quad turns away), the pixels are tried one by one so that the grid is still the same.
import { blockMatrix, cameraBasis } from './rig3d.js';

const rad = (d) => (d * Math.PI) / 180;
const SHAPES = new Set(['box', 'cylinder', 'sphere']);

// The blocks as guide._Block reads them, each enlarged by `grow` meters (size + 2 grow, its base lowered by grow along its own
// up axis). A block that moves comes from objectAt (rig3d.js), turned as its `rot` says; one that stands still, about the vertical
// by rot_y: `m` is its rotation (rows), as rig.block_matrix.
export function matteBlocks(objects, grow = 0) {
  const g = Number(grow) || 0;
  return (objects || []).map((o) => {
    let size = (o.size && o.size.length ? o.size : [1, 1, 1]).map(Number);
    let pos = (o.pos && o.pos.length ? o.pos : [0, 0, 0]).map(Number);
    const m = blockMatrix({ rot: o.rot && o.rot.length ? o.rot.map(Number) : null, rot_y: Number(o.rot_y) || 0 });
    if (g) {
      size = size.map((c) => c + 2 * g);
      pos = [pos[0] - m[0][1] * g, pos[1] - m[1][1] * g, pos[2] - m[2][1] * g];
    }
    return {
      shape: SHAPES.has(o.shape) ? o.shape : 'box', pos,
      size: size.map((c) => Math.max(Math.abs(c), 1e-3)), m,
    };
  });
}

// Where an image without a stored window sits when it covers the frame (framing.cover_placement).
export const coverPlacement = (W, H, iw, ih) => {
  const s = Math.max(W / iw, H / ih);
  return [(W - iw * s) / 2, (H - ih * s) / 2, iw * s, ih * s];
};

const CACHE = new Map();
const CACHE_MAX = 8;

// The block mask for one frame: {w, h, data, any, bounds}, data a Uint8Array of w x h (255 where a block is, 0 elsewhere), w =
// max(8, floor(ow / 2)), h likewise, bounds = [first x, first y, last x, last y] of the grid pixels that are 255. cam = the
// staging camera at f ({pos, target, fov, roll}); W, H = the shot frame; ow, oh = the size of the picture it goes with. The
// same camera and blocks give the same (shared, read-only) mask again.
export function blockMask(blocks, cam, W, H, ow, oh) {
  const mw = Math.max(8, Math.floor(ow / 2)), mh = Math.max(8, Math.floor(oh / 2));
  const sig = JSON.stringify([cam.pos, cam.target, cam.fov, cam.roll, blocks, W, H, mw, mh]);
  let m = CACHE.get(sig);
  if (m) { CACHE.delete(sig); CACHE.set(sig, m); return m; }
  m = { w: mw, h: mh, data: new Uint8Array(mw * mh), any: false, bounds: [mw, mh, -1, -1] };
  const { right, up, fwd } = cameraBasis(cam);
  const k = mw / W;     // guide._Cam: the grid shows the whole frame, scaled by its width ratio
  const grid = { mw, mh, focal: ((H / 2) / Math.tan(rad(cam.fov ?? 35) / 2)) * k, cx: (W / 2) * k, cy: (H / 2) * k };
  for (const b of blocks) castBlock(m.data, m.bounds, grid, cam.pos, right, up, fwd, b);
  m.any = m.bounds[2] >= 0;
  CACHE.set(sig, m);
  while (CACHE.size > CACHE_MAX) CACHE.delete(CACHE.keys().next().value);
  return m;
}

// Mark in `out` the grid pixels whose ray enters block b (the arithmetic of guide._Block.entry), and widen `bounds` over them.
function castBlock(out, bounds, grid, eye, right, up, fwd, b) {
  const { mw, mh, focal, cx, cy } = grid;
  const hx = b.size[0] / 2, hy = b.size[1] / 2, hz = b.size[2] / 2, top = 2 * hy;
  const m = b.m;   // the block's rotation; its transpose takes a world direction into the block's own frame
  const toBlock = (x, y, z) => [m[0][0] * x + m[1][0] * y + m[2][0] * z, m[0][1] * x + m[1][1] * y + m[2][1] * z, m[0][2] * x + m[1][2] * y + m[2][2] * z];
  // To the block's own frame: the eye, and the camera axes the pixel directions are built from.
  const dx = eye[0] - b.pos[0], dy = eye[1] - b.pos[1], dz = eye[2] - b.pos[2];
  const [ex, ey, ez] = toBlock(dx, dy, dz);
  const shape = b.shape;
  // A ray that starts inside the block never "enters" it.
  if (shape === 'sphere') {
    const ox = ex / hx, oy = ey / hy - 1, oz = ez / hz;
    if (ox * ox + oy * oy + oz * oz < 1) return;
  } else if (ey > 0 && ey < top) {
    if (shape === 'box' ? Math.abs(ex) < hx && Math.abs(ez) < hz : (ex / hx) * (ex / hx) + (ez / hz) * (ez / hz) < 1) return;
  }
  // The pixels the block can reach: a solid inside a polytope (a box: its own eight corners; a cylinder: the regular 12-gons
  // around its two rims; a sphere: its local box) is seen inside that polytope, whose outline is that of its corners once
  // the part behind the camera is cut off. Whatever may be in front of the camera is scanned: with luck a part of the grid.
  const k12 = 1 / Math.cos(Math.PI / 12);
  const pts = [];
  if (shape === 'cylinder') {
    for (let i = 0; i < 12; i++) {
      const u = Math.cos((i * Math.PI) / 6) * k12 * hx, v = Math.sin((i * Math.PI) / 6) * k12 * hz;
      pts.push([u, 0, v], [u, top, v]);
    }
  } else {
    for (let i = 0; i < 8; i++) pts.push([i & 1 ? hx : -hx, i & 2 ? top : 0, i & 4 ? hz : -hz]);
  }
  const cam = pts.map(([lx, ly, lz]) => {   // camera coordinates (right, up, forward) of each corner, from the eye
    const wx = b.pos[0] + m[0][0] * lx + m[0][1] * ly + m[0][2] * lz - eye[0], wy = b.pos[1] + m[1][0] * lx + m[1][1] * ly + m[1][2] * lz - eye[1],
      wz = b.pos[2] + m[2][0] * lx + m[2][1] * ly + m[2][2] * lz - eye[2];
    return [wx * right[0] + wy * right[1] + wz * right[2], wx * up[0] + wy * up[1] + wz * up[2], wx * fwd[0] + wy * fwd[1] + wz * fwd[2]];
  });
  const NEAR = 1e-9;
  let lox = Infinity, hix = -Infinity, loy = Infinity, hiy = -Infinity;
  const mark = (X, Y, Z) => {
    const px = cx + (X / Z) * focal, py = cy - (Y / Z) * focal;
    if (px < lox) lox = px;
    if (px > hix) hix = px;
    if (py < loy) loy = py;
    if (py > hiy) hiy = py;
  };
  let behind = false;
  for (const p of cam) { if (p[2] > NEAR) mark(p[0], p[1], p[2]); else behind = true; }
  if (behind) {   // cut the polytope off at the near plane: every chord between a corner in front and one behind crosses it
    for (let i = 0; i < cam.length; i++) {
      for (let j = i + 1; j < cam.length; j++) {
        const p = cam[i], q = cam[j];
        if ((p[2] > NEAR) === (q[2] > NEAR)) continue;
        const t = (NEAR - p[2]) / (q[2] - p[2]);
        mark(p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t, NEAR);
      }
    }
  }
  if (!(hix >= lox)) return;   // all of it is behind the camera
  // pixel i has its center at i + 0.5; two pixels of margin keep rounding out of the way
  const x0 = Math.max(0, Math.floor(lox - 2)), x1 = Math.min(mw - 1, Math.ceil(hix + 2));
  const y0 = Math.max(0, Math.floor(loy - 2)), y1 = Math.min(mh - 1, Math.ceil(hiy + 2));
  if (x0 > x1 || y0 > y1) return;
  const xn = new Float64Array(x1 - x0 + 1);
  for (let i = x0; i <= x1; i++) xn[i - x0] = (i + 0.5 - cx) / focal;
  // the camera axes in the block's frame: a pixel (xn, yn) looks along xn R + yn U + F, scaled to a unit vector
  const R = toBlock(right[0], right[1], right[2]), U = toBlock(up[0], up[1], up[2]), F = toBlock(fwd[0], fwd[1], fwd[2]);
  const ox = ex / hx, oy = ey / hy - 1, oz = ez / hz;
  const g = {
    out, bounds, mw, x0, x1, y0, y1, xn, cy, focal, R, U, F, ex, ey, ez, hx, hy, hz, top, ox, oy, oz,
    ooc: ox * ox + oz * oz - 1, ooe: ox * ox + oy * oy + oz * oz - 1,
  };
  if (shape === 'box') { scanRows(g, boxHit, true); return; }
  if (shape === 'sphere') { scanRows(g, sphereHit, true); return; }
  // guide._quad refuses a ray that runs along the axis (A <= 1e-12), so a pixel looking straight along it is a hole in the
  // otherwise convex shape: look at each pixel when the axis' vanishing point is on one.
  const vp = Math.abs(fwd[1]) > 1e-12 ? [cx + (right[1] / fwd[1]) * focal, cy - (up[1] / fwd[1]) * focal] : null;
  const near = Math.max(0.05, 1e-5 * focal * Math.max(hx, hz));   // pixels from the vanishing point where A can be that small
  const along = vp && Math.abs(vp[0] - (Math.round(vp[0] - 0.5) + 0.5)) < near && Math.abs(vp[1] - (Math.round(vp[1] - 0.5) + 0.5)) < near;
  scanRows(g, cylinderHit, !along);
}

// The direction components below are those of the unnormalized pixel direction; numpy normalizes it first and nudges any
// component under 1e-12 to 1e-12 before dividing, which only a ray parallel to a face can notice. Everything else does not
// depend on the length of the direction, so the common case skips the normalization and the rare one does it.
const TINY = 1e-9;
const nudge = (v) => (v < 1e-12 && v > -1e-12 ? 1e-12 : v);

// A box: a pixel hits it when the ray leaves the three slabs after it has entered all of them, entering at t > 0.
function boxHit(lx, ly, lz, len2, g) {
  if ((lx < TINY && lx > -TINY) || (ly < TINY && ly > -TINY) || (lz < TINY && lz > -TINY)) {
    const n = 1 / Math.sqrt(len2);
    lx = nudge(lx * n); ly = nudge(ly * n); lz = nudge(lz * n);
  }
  let ta = -g.ey / ly, tb = (g.top - g.ey) / ly;
  let t0 = ta < tb ? ta : tb, t1 = ta < tb ? tb : ta, u;
  ta = (-g.hx - g.ex) / lx; tb = (g.hx - g.ex) / lx;
  u = ta < tb ? ta : tb; if (u > t0) t0 = u;
  u = ta < tb ? tb : ta; if (u < t1) t1 = u;
  ta = (-g.hz - g.ez) / lz; tb = (g.hz - g.ez) / lz;
  u = ta < tb ? ta : tb; if (u > t0) t0 = u;
  u = ta < tb ? tb : ta; if (u < t1) t1 = u;
  return t0 > 0 && t0 < t1;
}

// guide._quad: whether a ray enters the quadric (A t^2 + B t + C < 0) at a positive t within [t0, t1].
function quad(A, B, C, t0, t1) {
  const disc = B * B - 4 * A * C;
  if (!(A > 1e-12 && disc > 0)) return false;
  const sq = Math.sqrt(disc), A2 = 2 * A;
  const lo = Math.max(t0, (-B - sq) / A2), hi = Math.min(t1, (-B + sq) / A2);
  return lo > 0 && lo < hi;
}

// A cylinder: inside the height slab and the elliptical quadric around its axis.
function cylinderHit(lx, ly, lz, len2, g) {
  let qx = lx / g.hx, qz = lz / g.hz;
  if ((ly < TINY && ly > -TINY) || qx * qx + qz * qz < TINY) {   // too flat or too upright to skip the normalization
    const n = 1 / Math.sqrt(len2);
    ly = nudge(ly * n); qx *= n; qz *= n;
  }
  const ta = -g.ey / ly, tb = (g.top - g.ey) / ly;
  const t0 = ta < tb ? ta : tb, t1 = ta < tb ? tb : ta;
  return t0 < t1 && quad(qx * qx + qz * qz, 2 * (qx * g.ox + qz * g.oz), g.ooc, t0, t1);
}

// An ellipsoid: a single quadric.
function sphereHit(lx, ly, lz, len2, g) {
  let qx = lx / g.hx, qy = ly / g.hy, qz = lz / g.hz, A = qx * qx + qy * qy + qz * qz;
  if (A < TINY) {   // (never for a real block) too short to skip the normalization
    const n = 1 / Math.sqrt(len2);
    qx *= n; qy *= n; qz *= n; A = qx * qx + qy * qy + qz * qz;
  }
  return quad(A, 2 * (qx * g.ox + qy * g.oy + qz * g.oz), g.ooe, -Infinity, Infinity);
}

// Mark the pixels of the scan area where hit(lx, ly, lz, ...) holds, for the pixel direction (lx, ly, lz) in the block's frame.
// The pixels a solid covers are convex (the rays that hit a solid the eye is outside of form a cone), so with `convex` each
// row is the stretch between its first and last hit: look from both ends and fill what lies between. Without it every
// pixel is tried.
function scanRows(g, hit, convex) {
  const { out, bounds, mw, x0, x1, y0, y1, xn, cy, focal, R, U, F } = g;
  const R0 = R[0], R1 = R[1], R2 = R[2];
  for (let j = y0; j <= y1; j++) {
    const yn = -(j + 0.5 - cy) / focal, yy = yn * yn + 1;
    const bx = yn * U[0] + F[0], by = yn * U[1] + F[1], bz = yn * U[2] + F[2];
    const row = j * mw;
    let a = x0, z = x1;
    if (convex) {
      for (; a <= x1; a++) {
        const xv = xn[a - x0];
        if (hit(bx + xv * R0, by + xv * R1, bz + xv * R2, xv * xv + yy, g)) break;
      }
      if (a > x1) continue;
      for (; z > a; z--) {
        const xv = xn[z - x0];
        if (hit(bx + xv * R0, by + xv * R1, bz + xv * R2, xv * xv + yy, g)) break;
      }
      out.fill(255, row + a, row + z + 1);
    } else {
      let first = -1, last = -1;
      for (let i = x0; i <= x1; i++) {
        const xv = xn[i - x0];
        if (hit(bx + xv * R0, by + xv * R1, bz + xv * R2, xv * xv + yy, g)) { out[row + i] = 255; if (first < 0) first = i; last = i; }
      }
      if (first < 0) continue;
      a = first; z = last;
    }
    if (a < bounds[0]) bounds[0] = a;
    if (z > bounds[2]) bounds[2] = z;
    if (j < bounds[1]) bounds[1] = j;
    if (j > bounds[3]) bounds[3] = j;
  }
}

// The mask smoothed up to ow x oh as compose.block_matte returns it (PIL's BILINEAR resize: the grid pixel i has its center at
// i + 0.5, an output pixel x takes (x + 0.5) w / ow, the edges are clamped): a Uint8Array of ow x oh, 255 inside. The scratch
// array is reused by the next call.
let SCRATCH = null;
export function maskPixels(mask, ow, oh) {
  const { w, h, data } = mask;
  if (!SCRATCH || SCRATCH.length < ow * oh) SCRATCH = new Uint8Array(ow * oh);
  const out = SCRATCH;
  const xi = new Int32Array(ow), xw = new Float32Array(ow);
  for (let x = 0; x < ow; x++) {
    let fx = ((x + 0.5) * w) / ow - 0.5;
    fx = fx < 0 ? 0 : fx > w - 1 ? w - 1 : fx;
    const x0 = Math.floor(fx);
    xi[x] = x0; xw[x] = x0 + 1 < w ? fx - x0 : 0;
  }
  for (let y = 0; y < oh; y++) {
    let fy = ((y + 0.5) * h) / oh - 0.5;
    fy = fy < 0 ? 0 : fy > h - 1 ? h - 1 : fy;
    const y0 = Math.floor(fy), ty = y0 + 1 < h ? fy - y0 : 0;
    const r0 = y0 * w, r1 = (y0 + (y0 + 1 < h ? 1 : 0)) * w;
    let o = y * ow;
    for (let x = 0; x < ow; x++, o++) {
      const i = xi[x], t = xw[x], i1 = t > 0 ? i + 1 : i;
      const top = data[r0 + i] * (1 - t) + data[r0 + i1] * t, bot = data[r1 + i] * (1 - t) + data[r1 + i1] * t;
      out[o] = top + (bot - top) * ty + 0.5;
    }
  }
  return out;
}

// The mask smoothed up to ow x oh as a canvas whose alpha is the mask (one minus it when `invert`), for the 2D canvas path: a
// picture drawn there and then drawn over this with "destination-in" keeps only what the mask lets through. The canvas is
// reused by the next call, and for the same mask at the same size it is not made again.
let MASK_CANVAS = null;
export function maskCanvas(mask, ow, oh, invert) {
  const m = MASK_CANVAS;
  if (m && m.data === mask.data && m.ow === ow && m.oh === oh && m.invert === !!invert) return m.canvas;
  const px = maskPixels(mask, ow, oh);
  const canvas = m ? m.canvas : document.createElement('canvas');
  const image = m && m.image.width === ow && m.image.height === oh ? m.image : new ImageData(ow, oh);
  if (canvas.width !== ow || canvas.height !== oh) { canvas.width = ow; canvas.height = oh; }
  const d = image.data;
  for (let p = 0, i = 3; p < ow * oh; p++, i += 4) d[i] = invert ? 255 - px[p] : px[p];
  canvas.getContext('2d').putImageData(image, 0, 0);
  MASK_CANVAS = { canvas, image, data: mask.data, ow, oh, invert: !!invert };
  return canvas;
}

// The part of the ow x oh picture a mask can touch, as [x, y, w, h] in picture pixels: where its grid pixels are, widened by what
// the bilinear smoothing spreads (a grid pixel reaches the output pixels within one grid pixel of it) and a pixel more. null when
// the mask is empty or the part is most of the picture, so that nothing is saved by drawing only a part of it.
export function maskRect(mask, ow, oh) {
  const [gx0, gy0, gx1, gy1] = mask.bounds;
  if (!(gx1 >= gx0 && gy1 >= gy0)) return null;
  const sx = ow / mask.w, sy = oh / mask.h;
  const x0 = Math.max(0, Math.floor((gx0 - 0.5) * sx - 0.5) - 1), x1 = Math.min(ow, Math.ceil((gx1 + 1.5) * sx - 0.5) + 1);
  const y0 = Math.max(0, Math.floor((gy0 - 0.5) * sy - 0.5) - 1), y1 = Math.min(oh, Math.ceil((gy1 + 1.5) * sy - 0.5) + 1);
  if (x1 <= x0 || y1 <= y0 || (x1 - x0) * (y1 - y0) > 0.85 * ow * oh) return null;
  return [x0, y0, x1 - x0, y1 - y0];
}
