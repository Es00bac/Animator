// Browser compositor: draws one frame of a shot exactly as docs/design.md specifies ("Layer placement",
// "Camera move", "Effects", "Exposure", "Vector shapes"). compose.py implements the same contract for export.
//
// createCompositor().render(g, shot, f, {W, H, mode, drawings, rig, onion, rigOverlay, ...}) draws into the 2D context
// `g` in composition pixels (0..W, 0..H); the caller scales/translates the context for display.
// opts.rigOverlay = {opacity} (needs opts.rig) draws every cast member's mannequin over the finished layers at frame f,
// so the rig moves on every frame even where drawings are held on twos/threes or missing. It is a preview aid only
// (never part of an export) and is not part of the spec in docs/design.md.
//
// Camera-mapped plates (layer.projection) are re-projected through the staging camera at every frame and become a full-frame
// picture (compositor-plate.js has the math, compositor-gl.js draws it with WebGL2, or on the CPU without). Cel layers with
// `carry` move a held drawing along with the rig (docs/design.md "Carry"); render() reports which layers did.
// A holdout (layer.matte, docs/design.md "Holdouts") is another layer's plate multiplied by the layout blocks as the staging
// camera sees them (compositor-matte.js); it is a full-frame picture too, drawn by the same plate renderer. Of the background
// layers at the bottom of the stack, the plates painted for this frame (projection.cover) are drawn after the rest (plateOrder).
//
// render() reports, for every layer it drew, where the picture landed (matrix, corners, a hit test at a composition point):
// compositor-hit.js, used by the composite's click-to-select and transform gizmo. Nothing there changes what is drawn.
//
// Choices the spec leaves open (compose.py should match):
//  * base canvas is opaque black; fades (transition in/out) blend that black over the finished frame:
//    in: a = 1 - f/n for f < n; out: a = 1 - (D-1-f)/n for D-1-f < n; the larger of the two applies.
//  * layer opacity = clamp(layer.opacity * keyed opacity); keyed opacity defaults to transform.base.opacity.
//  * a flash tints the layer's own pixels (alpha kept) before the layer is composited; several flashes stack.
//  * vector layers are flattened as a group, then composited with opacity and blend like any layer.
//  * shake with no start/end runs for the whole shot.
//
// opts.lit (animatic only, with opts.rig) draws the layout and the mannequin stand-ins lit instead of grey (docs/design.md "Lit look"): compositor-lit.js
// says which picture holds what (compose.lit_plan), lit-view.js makes the pictures (WebGL2, or the software twin without it). The rig overlay stays grey.
//
// A layer's blur and glow (docs/design.md "Effects") are worked out on its pixels where it landed, by compositor-fx.js (compose.py's fx.py, ported
// bit for bit): the layer is painted on a canvas of its own, read back, blurred and its glow's light added over it with 'lighter'. While playing,
// or on a canvas bigger than FX_PIXELS, that is done on a smaller copy and stretched back (a blur has little detail to lose). A layer that holds
// still (the same picture through the same matrix) keeps its answer from the last frame.
import { track, keyed, exposure, drawMannequins, cameraAt, objectsAt, rigDef, isFacePart } from './rig3d.js';
import { mouthsAt } from './sound-math.js';
import { eyesAt, baseLayer } from './faces.js';
import { drawWithHeld } from './compositor-held.js';
import { drawShapes } from './stage-vector.js';
import { layoutUrl, drawGridFallback } from './stage-layout.js';
import { platePlan, carryMatrix, faceStand, plateOrder, isStale } from './compositor-plate.js';
import { createPlateRenderer, MAX_SAMPLES } from './compositor-gl.js';
import { blockMask, matteBlocks, coverPlacement, maskCanvas, maskRect } from './compositor-matte.js';
import { recordPlacement, refit } from './compositor-hit.js';
import { litPlan } from './compositor-lit.js';
import { createLitPictures } from './lit-view.js';
import * as FX from './compositor-fx.js';

const TAU = Math.PI * 2;
const rad = (d) => (d * Math.PI) / 180;
const clamp01 = (v) => (v < 0 ? 0 : v > 1 ? 1 : v);
export const BLEND = { normal: 'source-over', multiply: 'multiply', screen: 'screen', add: 'lighter' };
export const GEN_SIZE = [1536, 1024];
export const blobUrl = (hash) => `/blobs/${hash}.png`;

// ---- Affine matrices [a, b, c, d, e, f] (canvas order): x' = a*x + c*y + e, y' = b*x + d*y + f ----------
export const mul = (p, q) => [
  p[0] * q[0] + p[2] * q[1], p[1] * q[0] + p[3] * q[1],
  p[0] * q[2] + p[2] * q[3], p[1] * q[2] + p[3] * q[3],
  p[0] * q[4] + p[2] * q[5] + p[4], p[1] * q[4] + p[3] * q[5] + p[5],
];
export const T = (x, y) => [1, 0, 0, 1, x, y];
export const S = (sx, sy) => [sx, 0, 0, sy, 0, 0];
export const R = (deg) => { const a = rad(deg), c = Math.cos(a), s = Math.sin(a); return [c, s, -s, c, 0, 0]; }; // [[c,-s],[s,c]]
export const K = (kx, ky) => [1, Math.tan(rad(ky)), Math.tan(rad(kx)), 1, 0, 0];                              // [[1,tan kx],[tan ky,1]]
export const apply = (m, x, y) => [m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]];
const chain = (...ms) => ms.reduce((acc, m) => mul(acc, m));

// ---- Evaluated values -----------------------------------------------------------------------------------
export function fitScale(mode, W, H, w, h) {
  if (mode === 'contain') return Math.min(W / w, H / h);
  if (!mode || mode === 'cover') return Math.max(W / w, H / h);
  return 1; // "none" (and anything unknown) uses the image's own pixels
}

export function layerValues(layer, f) {
  const t = layer.transform || {}, base = t.base || {}, keys = t.keys || {};
  const v = (p, d) => track(keys[p], f, base[p] ?? d);
  return {
    x: v('x', 0), y: v('y', 0), scale_x: v('scale_x', 1), scale_y: v('scale_y', 1),
    rotation: v('rotation', 0), skew_x: v('skew_x', 0), skew_y: v('skew_y', 0), opacity: v('opacity', 1),
  };
}

export const CAMERA_FIELDS = ['pan_x', 'pan_y', 'zoom', 'rotation'];
export const CAMERA_DEFAULTS = { pan_x: 0, pan_y: 0, zoom: 1, rotation: 0 };
export function cameraValues(shot, f) {
  return keyed(shot.camera?.keys || [], f, CAMERA_FIELDS, CAMERA_DEFAULTS);
}

export function shakeOffset(layer, f, fps) {
  let dx = 0, dy = 0;
  const t = f / fps;
  for (const e of layer.effects || []) {
    if (e.type !== 'shake' || f < (e.start ?? 0) || f >= (e.end ?? Infinity)) continue;
    const A = e.amplitude ?? 0, fr = e.frequency ?? 0;
    dx += A * Math.sin(TAU * fr * t);
    dy += A * Math.sin(TAU * fr * 1.37 * t + 1.7);
  }
  return [dx, dy];
}

export function flashOverlays(layer, f) {
  const out = [];
  for (const e of layer.effects || []) {
    if (e.type !== 'flash') continue;
    const f0 = e.f ?? 0, n = Math.max(1, Math.trunc(e.frames ?? 1));
    if (f >= f0 && f < f0 + n) out.push({ color: e.color || '#ffffff', a: clamp01(1 - (f - f0) / n) });
  }
  return out;
}

export function fadeAlpha(shot, f) {
  let a = 0;
  const ti = shot.transition_in, to = shot.transition_out, D = shot.duration || 1;
  if (ti && ti.type === 'fade' && ti.frames > 0 && f < ti.frames) a = Math.max(a, 1 - f / ti.frames);
  if (to && to.type === 'fade' && to.frames > 0 && D - 1 - f < to.frames) a = Math.max(a, 1 - (D - 1 - f) / to.frames);
  return clamp01(a);
}

// M_cam = T(W/2,H/2) . R(-roll_p) . S(zoom_p) . T(-W/2 - pan_p.x, -H/2 - pan_p.y)
export function cameraMatrix(W, H, cam, parallax) {
  const p = parallax ?? 1;
  const zoom = Math.max(1e-3, 1 + (cam.zoom - 1) * p);
  const roll = p > 0 ? cam.rotation : 0;
  return chain(T(W / 2, H / 2), R(-roll), S(zoom, zoom), T(-W / 2 - cam.pan_x * p, -H / 2 - cam.pan_y * p));
}

// M_layer = T(W/2+x, H/2+y) . R(rotation) . K(skew_x, skew_y) . S(scale_x*fit, scale_y*fit) . T(-ax*w, -ay*h)
export function layerMatrix(W, H, v, anchor, w, h, fit) {
  const [ax, ay] = anchor || [0.5, 0.5];
  return chain(T(W / 2 + v.x, H / 2 + v.y), R(v.rotation), K(v.skew_x, v.skew_y),
    S(v.scale_x * fit, v.scale_y * fit), T(-ax * w, -ay * h));
}

// final = T(shake) . M_cam . M_layer  (maps the layer's image pixels into composition pixels)
export function finalMatrix(W, H, cam, layer, v, w, h, fit, shake = [0, 0]) {
  return chain(T(shake[0], shake[1]), cameraMatrix(W, H, cam, layer.parallax), layerMatrix(W, H, v, layer.anchor, w, h, fit));
}

// ---- Drawings index ---------------------------------------------------------------------------------------
const EMPTY = new Map();
const indexCache = new WeakMap();
// layer id -> {frames: sorted frames with approved pixels, byFrame: Map(frame -> drawing)}
export function drawingIndex(drawings) {
  if (!drawings) return EMPTY;
  let idx = indexCache.get(drawings);
  if (idx) return idx;
  idx = new Map();
  for (const d of drawings) {
    if (!d.blob) continue;
    let e = idx.get(d.layer_id);
    if (!e) idx.set(d.layer_id, (e = { frames: [], byFrame: new Map() }));
    e.byFrame.set(d.frame, d);
  }
  for (const e of idx.values()) e.frames = [...e.byFrame.keys()].sort((a, b) => a - b);
  indexCache.set(drawings, idx);
  return idx;
}

// The frame a cycle maps f onto (same rule as exposure()).
export function cycledFrame(f, cycle) {
  for (const c of Array.isArray(cycle) ? cycle : cycle ? [cycle] : []) {
    if (!(c.end > c.start)) continue;
    const until = c.until || Infinity, p = c.end - c.start;
    const back = c.from != null && f >= c.from && f < c.start;
    const lo = Math.max(c.end, c.after ?? c.end);
    if ((f >= lo && f < until) || back) return c.start + ((((f - c.start) % p) + p) % p);
  }
  return f;
}

const DRAFT_PIXELS = 600000;   // size of a camera-mapped plate while playing, at most
const FX_PIXELS = 2400000, FX_DRAFT = 250000;   // the canvas a blur or glow is worked out on, at most (while playing: FX_DRAFT)
const sizeOf = (src) => [src.naturalWidth || src.width || 0, src.naturalHeight || src.height || 0];
const ONION_TINT = { prev: '#ff3b30', next: '#34c759' };

// The staging camera at a frame, remembered for the length of one render (several plates and blur samples ask for the same ones).
function staging(shot) {
  const memo = new Map();
  return (t) => { let c = memo.get(t); if (!c) memo.set(t, (c = cameraAt(shot, t))); return c; };
}

// The layer whose blur and motion blur a layer takes (compose.effect_layer): a mouth or eyes cel those of the drawing it is cut from.
export function effectLayer(shot, layer) {
  if (layer.cast_id && isFacePart(layer.part)) { const base = baseLayer(shot, layer); if (base) return base; }
  return layer;
}
// A layer's blur (frame pixels) and glow at frame f, or null when it has neither.
export function layerFx(shot, layer, f) {
  const blur = FX.blurAt(effectLayer(shot, layer), f), glow = FX.glowAt(layer, f);
  return blur > 0 || glow ? { blur, glow } : null;
}

// A layer's motion blur at frame f (compose.smear_plan): {times, deltas, pad} or null when it has none or nothing moves. The shutter is the
// motion_blur of effectLayer (frames, centred on f); the picture `src` is where the layer puts it at each time t: its shake, the 2D camera and its
// own transform at t, and for a character's cel showing a drawing or its stand-in (src.onFrame) the move of the rig's torso through the staging
// camera from f to t (carryMatrix). deltas: canvas affines in frame pixels, where the picture is at each time from where it is at f; pad: how far
// (frame pixels) a time reaches outside the frame for what it shows. cap: samples at most (16, as compose; fewer while playing).
const invertM = (m) => {
  const det = m[0] * m[3] - m[1] * m[2];
  if (!det || !Number.isFinite(det)) return null;
  return [m[3] / det, -m[1] / det, -m[2] / det, m[0] / det, (m[2] * m[5] - m[3] * m[4]) / det, (m[1] * m[4] - m[0] * m[5]) / det];
};
export function smearPlan(rig, shot, layer, f, src, W, H, cap = 16) {
  const shutter = Math.max(0, Number(effectLayer(shot, layer).motion_blur) || 0);
  if (!(shutter > 0)) return null;
  const fps = shot.fps || 24;
  const member = layer.kind === 'cel' && src.onFrame ? (shot.cast || []).find((c) => c.id === layer.cast_id) : null;
  const at = (t) => {
    let M = finalMatrix(W, H, cameraValues(shot, t), layer, layerValues(layer, t), src.w, src.h, src.fit, shakeOffset(layer, t, fps));
    if (member && rig && t !== f) { let R = null; try { R = carryMatrix(rig, shot, member, f, t, W, H); } catch (e) { console.warn('smear', layer.id, e); } if (R) M = mul(M, R); }
    return src.carry ? mul(M, src.carry) : M;
  };
  const [bx, by, bw, bh] = src.box || [0, 0, src.w, src.h];
  const pts = [[bx, by], [bx + bw, by], [bx + bw, by + bh], [bx, by + bh], [bx + bw / 2, by + bh / 2]];
  const a = f - shutter / 2, b = f + shutter / 2, Ma = at(a), Mf = at(f), Mb = at(b);
  let moved = 0;
  for (const [x, y] of pts) {
    const pa = apply(Ma, x, y), pf = apply(Mf, x, y), pb = apply(Mb, x, y);
    moved = Math.max(moved, Math.hypot(pf[0] - pa[0], pf[1] - pa[1]) + Math.hypot(pb[0] - pf[0], pb[1] - pf[1]));
  }
  if (!(moved >= 1)) return null;
  const back = invertM(Mf);
  if (!back) return null;
  const n = Math.min(cap, 16, Math.max(2, Math.ceil(moved / 4)));
  const times = Array.from({ length: n }, (_, i) => a + ((b - a) * i) / (n - 1));
  const deltas = times.map((t) => mul(at(t), back));
  let pad = 0;
  for (const D of deltas) {
    const Di = invertM(D);
    if (!Di) continue;
    for (const [x, y] of [[0, 0], [W, 0], [W, H], [0, H]]) { const q = apply(Di, x, y); pad = Math.max(pad, Math.hypot(q[0] - x, q[1] - y)); }
  }
  return { times, deltas, pad };
}

// ---- The compositor -------------------------------------------------------------------------------------
// options.webgl = false draws camera-mapped plates on the CPU (what happens without WebGL), for testing; options.lit = 'cpu' draws the lit animatic in software.
export function createCompositor(options = {}) {
  const plates = createPlateRenderer({ webgl: options.webgl !== false });
  const pictures = createLitPictures({ backend: options.lit });   // the lit animatic's pictures (opts.lit)
  const cache = new Map();    // url -> {img, state: loading|ready|error}
  const subs = new Set();
  const canvases = {};        // reusable offscreen canvases by slot
  const grids = new Map();    // fallback layout canvases
  const lastLayout = new Map(); // shot id -> last layout image that loaded (kept while the next one loads)
  const badPlates = new Set();  // mapped layers whose projection failed (reported once)

  const notify = () => subs.forEach((fn) => { try { fn(); } catch (e) { console.error(e); } });
  function load(url) {
    let e = cache.get(url);
    if (!e) {
      const img = new Image();
      e = { img, state: 'loading' };
      cache.set(url, e);
      img.decoding = 'async';
      img.onload = () => { e.state = 'ready'; if (e.onReady) e.onReady(); notify(); };
      img.onerror = () => { e.state = 'error'; notify(); };
      img.src = url;
    }
    return e;
  }
  function canvasOf(slot, w, h) {
    const c = canvases[slot] || (canvases[slot] = document.createElement('canvas'));
    if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
    return c;
  }
  // A canvas whose pixels are read back (blur and glow): its context is asked for as one that is read often, so it stays on the CPU.
  function readCanvas(slot, w, h) {
    const c = canvasOf(slot, w, h);
    if (!c._read) c._read = c.getContext('2d', { willReadFrequently: true });
    return c;
  }
  const fxKept = new Map();   // layer id -> {key, blur: ImageData placement, light} of the last frame (a layer that holds still)

  // Paint into an offscreen canvas of the frame (same pixel density as the display), using matrix M.
  // pad: room of that many canvas pixels around the frame (a smear draws from what is just outside it); `frame`: cut the picture to its own
  // nominal frame first (a vector layer's shapes, as compose draws them on a canvas of the frame's size).
  function group(env, slot, M, paint, pad = 0, frame = null) {
    const px = Math.max(1, Math.round(env.W * env.sc)), py = Math.max(1, Math.round(env.H * env.sc));
    const off = canvasOf(slot, px + 2 * pad, py + 2 * pad), og = off.getContext('2d');
    og.setTransform(1, 0, 0, 1, 0, 0);
    og.globalAlpha = 1; og.globalCompositeOperation = 'source-over';
    og.clearRect(0, 0, px + 2 * pad, py + 2 * pad);
    og.imageSmoothingEnabled = true; og.imageSmoothingQuality = env.smoothing;
    og.save();
    og.setTransform(px / env.W, 0, 0, py / env.H, pad, pad);
    og.transform(M[0], M[1], M[2], M[3], M[4], M[5]);
    if (frame) { og.beginPath(); og.rect(0, 0, frame[0], frame[1]); og.clip(); }
    paint(og);
    og.restore();
    og.setTransform(1, 0, 0, 1, 0, 0);
    return { off, og, px, py, pad };
  }
  function tint(grp, color, a) {
    grp.og.globalCompositeOperation = 'source-atop';
    grp.og.globalAlpha = a;
    grp.og.fillStyle = color;
    grp.og.fillRect(0, 0, grp.px, grp.py);
    grp.og.globalAlpha = 1; grp.og.globalCompositeOperation = 'source-over';
  }
  function blit(env, grp, alpha, op) {
    const g = env.g, pad = grp.pad || 0;
    g.save();
    g.globalAlpha = alpha; g.globalCompositeOperation = op;
    g.drawImage(grp.off, pad, pad, grp.px, grp.py, 0, 0, env.W, env.H);
    g.restore();
  }

  // ---- Where a layer's pixels come from -------------------------------------------------------------------
  // `nat` = logical [w, h] when the pixels are stored at a lower resolution (the stand-in canvas).
  // (`still`: what the picture is, for a picture that is the same whatever the frame: a layer's blur and glow are kept by it.)
  const fromImage = (env, layer, img, tag, frame = null, nat = null) => {
    const [w, h] = nat || sizeOf(img);
    if (!w || !h) return null;
    return { ready: true, tag, frame, w, h, fit: fitScale(layer.fit, env.W, env.H, w, h), still: img.src ? `${img.src}|${w}x${h}` : null, paint: (c) => c.drawImage(img, 0, 0, w, h) };
  };
  // A piece generated for a window of the shot frame (a character cut-out, a background plate): the layer acts as
  // a full-frame picture with the piece drawn at its window rect [x, y, w, h] (frame pixels).
  // (`onFrame`: a picture the layer holds as a full-frame one, a piece at its window or a stand-in, which a character's cel moves with the rig
  // over a shutter: compose._parts.)
  const placed = (env, img, rect, tag, frame = null) => {
    const [w, h] = sizeOf(img);
    if (!w || !h) return null;
    return { ready: true, tag, frame, w: env.W, h: env.H, fit: 1, box: rect, onFrame: true, still: img.src ? `${img.src}|${rect.join(',')}` : null, paint: (c) => c.drawImage(img, rect[0], rect[1], rect[2], rect[3]) };
  };
  // Full-frame helper pictures (layout guide, mannequin stand-ins) drawn straight in frame coordinates.
  const frameDrawn = (env, tag, paint) => ({ ready: true, tag, w: env.W, h: env.H, fit: 1, onFrame: true, paint });
  const waiting = (e, frame = null) => ({ ready: false, tag: e.state === 'error' ? 'missing' : 'loading', pending: e.state === 'loading', frame });

  // The layout guide at the shot frame's own size (the staging camera describes the shot frame): the lit scene, or the grey guide.
  const layoutSource = (env) => (env.lit ? litLayoutSource(env) : plainLayoutSource(env));
  function plainLayoutSource(env) {
    const { shot, f, W, H } = env;
    const size = [Math.round(W), Math.round(H)];
    const url = layoutUrl(shot, f, size), e = load(url);
    const full = (img, tag) => frameDrawn(env, tag, (c) => c.drawImage(img, 0, 0, W, H));
    if (e.state === 'ready') { lastLayout.set(shot.id, e.img); return full(e.img, 'layout'); }
    if (e.state === 'loading') {
      const prev = lastLayout.get(shot.id);
      return prev ? full(prev, 'layout') : waiting(e);
    }
    let c = grids.get(url);
    if (!c) {
      c = document.createElement('canvas'); c.width = size[0]; c.height = size[1];
      drawGridFallback(c.getContext('2d'), shot, f, size[0], size[1]);
      grids.set(url, c);
      if (grids.size > 24) grids.delete(grids.keys().next().value);
    }
    return full(c, 'grid');
  }

  // ---- The lit animatic: the pictures (lit-view.js) of what compositor-lit.js says each layer stands in for --------------------------------------
  const litOptions = (env, extra) => ({ mouths: mouthsAt(env.shot, env.f), eyes: eyesAt(env.shot, env.f), playing: !!env.opts.playing, ...extra });
  const litParts = (pic, W, H) => pic.parts.filter((p) => p.box).map((p) => ({ id: p.id, box: [p.box[0] * W / pic.w, p.box[1] * H / pic.h, p.box[2] * W / pic.w, p.box[3] * H / pic.h] }));
  // The 3D scene lit: sky, floor, blocks, and the characters standing in it when the plan is unified.
  function litLayoutPicture(env) {
    if (env.litLayout === undefined) {   // (the layout and each character's layer in it ask for it: it is made once a frame)
      const [w, h] = plateSize(env);
      env.litLayout = pictures.get(env.rig, env.shot, env.f, w, h, litOptions(env, { castIds: env.lit.unified ? [...env.lit.standing] : [], scene: true }));
    }
    return env.litLayout;
  }
  function litLayoutSource(env) {
    const { W, H } = env;
    const src = frameDrawn(env, 'layout', (c) => { const pic = litLayoutPicture(env); if (pic) c.drawImage(pic.canvas, 0, 0, W, H); });
    src.lit = true;
    if (env.lit.unified) src.shows = [...env.lit.standing];   // (the rig overlay leaves these out: they are in the picture)
    return src;
  }
  // The characters lit, alone on transparency, hidden by the blocks in front of them (castIds: null is all of them).
  function litStandIn(env, castIds) {
    const { shot, f, W, H } = env, [w, h] = plateSize(env);
    const src = frameDrawn(env, 'standin', (c) => {
      const pic = pictures.get(env.rig, shot, f, w, h, litOptions(env, { castIds, scene: false }));
      if (!pic) { src.parts = drawWithHeld(c, env.rig, shot, f, castIds, W, H, { mouths: mouthsAt(shot, f), eyes: eyesAt(shot, f) }); return; }   // (none can be had now: the grey mannequin)
      c.drawImage(pic.canvas, 0, 0, W, H);
      src.parts = litParts(pic, W, H);
    });
    src.lit = true;
    return src;
  }
  // A character that stands in the unified layout picture: its layer paints nothing (the picture under it has the character), but is there to click and move.
  function litCover(env, id) {
    const { shot, f, W, H } = env, layout = litLayoutPicture(env);
    if (!layout) return null;
    const [w, h] = plateSize(env);
    const src = frameDrawn(env, 'standin', (c) => {   // (to see where it has pixels: a click probes it)
      const pic = pictures.get(env.rig, shot, f, w, h, litOptions(env, { castIds: [id], scene: false }));
      if (pic) c.drawImage(pic.canvas, 0, 0, W, H);
    });
    src.lit = true; src.hitOnly = true;
    src.parts = litParts(layout, W, H).filter((p) => p.id === id);
    return src;
  }

  // The mannequin where the drawing will go: drawn straight into the shot frame through the staging camera (lit, when the animatic is).
  function standIn(env, castIds) {
    if (env.lit) return env.lit.unified ? (castIds && castIds.length === 1 ? litCover(env, castIds[0]) : null) : litStandIn(env, castIds);
    const { f, shot, W, H } = env;
    const src = frameDrawn(env, 'standin', (c) => { src.parts = drawWithHeld(c, env.rig, shot, f, castIds, W, H, { mouths: mouthsAt(shot, f), eyes: eyesAt(shot, f) }); });
    return src;
  }

  // The size of a plate picture: the display density but never above the frame's own size, like an export; while playing
  // (opts.playing) a picture over DRAFT_PIXELS is drawn smaller and stretched, because getting the pixels back from the GPU
  // costs about 20 ns each; the stage redraws at full density when playback stops.
  function plateSize(env) {
    const { W, H } = env, k = Math.min(env.sc, 1, env.opts.playing ? Math.sqrt(DRAFT_PIXELS / (W * H)) : 1);
    return [Math.max(8, Math.round(W * k)), Math.max(8, Math.round(H * k))];
  }

  // Draw what the plate renderer made (r.canvas holds the part r.rect of its ow x oh picture) into the shot frame.
  function drawPlate(c, r, W, H, ow, oh) {
    const [x, y, w, h] = r.rect;
    c.drawImage(r.canvas, (x * W) / ow, (y * H) / oh, (w * W) / ow, (h * H) / oh);
  }

  // A full-frame picture the plate renderer makes from `plan` (compositor-plate.js platePlan(), or a holdout's): made only
  // when the layer is painted.
  function plateSource(env, tag, key, img, plan, [ow, oh]) {
    const { W, H } = env;
    const src = frameDrawn(env, tag, (c) => {
      const r = plates.render(key, img, plan, W, H, ow, oh);
      if (!r) return;
      env.report.plates = r.backend;
      drawPlate(c, r, W, H, ow, oh);
    });
    src.blank = !plan.live;   // no sample of the blur shows the plate: nothing to draw
    src.plate = { key, img, plan, ow, oh };   // what flushPlates() needs to draw it together with its neighbors
    return src;
  }

  // A camera-mapped plate: what the staging camera sees of a picture pinned in the 3D world (docs/design.md "Camera-mapped
  // plates"), as a full-frame picture.
  function mappedSource(env, layer, img) {
    const { W, H } = env, iw = img.naturalWidth, ih = img.naturalHeight;
    if (!iw || !ih) return null;
    let plan;
    try { plan = platePlan(env.camAt, layer, iw, ih, env.f, W, H, MAX_SAMPLES); } catch (e) {   // a projection that cannot be evaluated
      if (!badPlates.has(layer.id)) { badPlates.add(layer.id); console.warn('camera-mapped plate', layer.id, e); }
      return null;
    }
    return plateSource(env, plan.live ? 'mapped' : 'offview', layer.blob, img, plan, plateSize(env));
  }

  // A holdout (docs/design.md "Holdouts"): the picture of another layer (a camera-mapped plate re-projected through the staging
  // camera, else the image placed at its window or covering the frame) where the listed layout blocks are, as a full-frame
  // picture. The blocks' mask is ray-cast through the staging camera at f on a half-resolution grid (compositor-matte.js),
  // smoothed up bilinearly like compose.block_matte does, and multiplied into the picture: by the plate renderer for a mapped
  // plate (so the layer costs what a mapped plate costs), on the 2D canvas for a placed image (which the layer under it draws
  // the same way). Like compose.matte_image it shows nothing when that layer, its picture or every block is missing, and it
  // ignores that layer's own visibility, fit and transform.
  function matteSource(env, layer) {
    const m = layer.matte, { shot, W, H } = env;
    try {
      const from = (shot.layers || []).find((l) => l.id === m.layer_id);
      const wanted = new Set(Array.isArray(m.objects) ? m.objects : []);
      const objects = objectsAt(shot, env.f).filter((o) => wanted.has(o.id));   // (a block that moves, where it is at f)
      if (!from || !from.blob || !objects.length) return null;
      const e = load(blobUrl(from.blob));
      if (e.state !== 'ready') return waiting(e);
      const iw = e.img.naturalWidth, ih = e.img.naturalHeight;
      if (!iw || !ih) return null;
      const size = plateSize(env), [ow, oh] = size;
      const mask = blockMask(matteBlocks(objects, m.grow), env.camAt(env.f), W, H, ow, oh);
      const invert = !!m.invert;
      let src;
      if (from.projection && from.projection.camera) {
        // only where the blocks are is drawn (and read back from the GPU), unless the holdout is the picture outside them
        const plan = { ...platePlan(env.camAt, from, iw, ih, env.f, W, H, MAX_SAMPLES), mask: { w: mask.w, h: mask.h, data: mask.data, invert }, rect: invert ? null : maskRect(mask, ow, oh) };
        src = plateSource(env, 'holdout', from.blob, e.img, plan, size);
        if (!plan.live) src.tag = 'holdoutoff';
      } else {
        const rect = from.placement || coverPlacement(W, H, iw, ih);
        src = frameDrawn(env, 'holdout', (c) => {
          const off = canvasOf('holdout', ow, oh), og = off.getContext('2d');
          og.setTransform(1, 0, 0, 1, 0, 0);
          og.globalAlpha = 1; og.globalCompositeOperation = 'source-over';
          og.clearRect(0, 0, ow, oh);
          og.imageSmoothingEnabled = true; og.imageSmoothingQuality = env.smoothing;
          og.setTransform(ow / W, 0, 0, oh / H, 0, 0);
          og.drawImage(e.img, rect[0], rect[1], rect[2], rect[3]);
          og.setTransform(1, 0, 0, 1, 0, 0);
          og.globalCompositeOperation = 'destination-in';
          og.drawImage(maskCanvas(mask, ow, oh, invert), 0, 0);
          og.globalCompositeOperation = 'source-over';
          c.drawImage(off, 0, 0, W, H);
        });
      }
      if (!mask.any && !invert) { src.blank = true; src.tag = 'holdoutoff'; }   // no block is in view
      return src;
    } catch (err) {   // a projection or a block that cannot be evaluated
      if (!badPlates.has(layer.id)) { badPlates.add(layer.id); console.warn('holdout', layer.id, err); }
      return null;
    }
  }

  // A drawing's source: placed at its window when it has one; legacy full-frame cels use the layer's fit.
  function drawingSource(env, layer, d, tag = 'drawing') {
    const e = load(blobUrl(d.blob));
    if (e.state !== 'ready') return waiting(e, d.frame);
    const src = d.placement ? placed(env, e.img, d.placement, tag, d.frame) : fromImage(env, layer, e.img, tag, d.frame);
    if (src && d.candidate) src.candidate = d.candidate;   // a drawing waiting for review (stage-review.js): its report entry says so
    return src;
  }

  // A mouth or eyes drawing (docs/design.md "Face layers"): a region edit of the base drawing it is cut from (the head layer's, else the whole
  // figure's). Its picture is in that drawing's pixels, so it is shown on that drawing only (face.on), where that drawing goes (its placement,
  // carried as its layer carries it) and cut to its outline (src.clipBase, see clipOf): compositor-plate.js faceStand, compose.face_stand.
  // Hidden while the face points away from the lens, and never replaced by a stand-in (the layers under it show the mannequin). A drawing
  // made before parts were cut from the head drawing (no face.cut) is a patch on a canvas of its own and is not shown.
  function faceSource(env, layer, entry, ef) {
    const rig = env.rig || rigDef();
    const member = (env.shot.cast || []).find((c) => c.id === layer.cast_id);
    if (ef == null || !member || !rig?.face) return null;
    const base = baseLayer(env.shot, layer), baseEntry = base ? env.index.get(base.id) : null;
    const d = entry.byFrame.get(ef);
    let stand = null;
    try {
      stand = faceStand(rig, env.shot, member, base, baseEntry ? baseEntry.frames : [], d.face?.cut ? d.face.on ?? null : null,
        env.f, env.W, env.H, env.mode === 'animatic' && !!env.rig);
    } catch (e) { console.warn('face', layer.id, e); }
    if (!stand) return null;
    const where = baseEntry?.byFrame.get(stand.hf)?.placement;   // (where the base drawing it is cut from is placed)
    const src = drawingSource(env, layer, where ? { ...d, placement: where } : d);
    if (src?.ready && src.box) {
      if (stand.matrix) src.carry = stand.matrix;
      if (stand.clip) src.clipBase = stand.clip;
    }
    return src;
  }

  // The picture of the base drawing a face part is cut from, placed as it is shown now, on a canvas of the frame's size (compose.render_frame
  // multiplies the part by its alpha). null when it is not there to cut by.
  function clipOf(env, base, pad = 0) {
    const src = celSource(env, base);
    if (!src || !src.ready || src.tag === 'standin') return null;
    let M = finalMatrix(env.W, env.H, env.cam, base, layerValues(base, env.f), src.w, src.h, src.fit, shakeOffset(base, env.f, env.fps));
    if (src.carry) M = mul(M, src.carry);
    return group(env, 'clip', M, src.paint, pad);
  }

  function celSource(env, layer) {
    const entry = env.index.get(layer.id);
    const ef = entry ? exposure(entry.frames, env.f, layer.cycle) : null;
    if (layer.cast_id && isFacePart(layer.part)) return faceSource(env, layer, entry, ef);
    if (ef != null && env.mode === 'animatic' && env.rig && layer.cast_id && ef !== env.f) {
      const member = (env.shot.cast || []).find((c) => c.id === layer.cast_id);
      let stale = false;
      try { stale = isStale(env.rig, env.shot, member, layer, ef, env.f, env.W, env.H); } catch (e) { console.warn('stale', layer.id, e); }
      if (stale) return standIn(env, [layer.cast_id]);
    }
    if (ef != null) {
      const src = drawingSource(env, layer, entry.byFrame.get(ef));
      // A drawing held (or looped) from another frame rides along with the rig until the next one is exposed.
      if (layer.carry && layer.cast_id && ef !== env.f && src.ready && src.box) {
        const member = (env.shot.cast || []).find((c) => c.id === layer.cast_id);
        let C = null;
        try { C = member && carryMatrix(env.rig, env.shot, member, ef, env.f, env.W, env.H); } catch (e) { console.warn('carry', layer.id, e); }
        if (C) src.carry = C;
      }
      return src;
    }
    return env.mode === 'animatic' && env.rig && layer.cast_id ? standIn(env, [layer.cast_id]) : null;
  }

  function resolve(env, layer) {
    switch (layer.kind) {
      case 'vector':
        return { ready: true, vector: true, tag: 'shapes', w: env.W, h: env.H, fit: 1, paint: (c) => drawShapes(c, layer, env.f, env.W, env.H) };
      case 'cel': return celSource(env, layer);
      case 'background': case 'image': case 'guide': {
        if (layer.kind === 'guide' && env.mode === 'final') return null;
        if (layer.matte) return matteSource(env, layer);   // a holdout shows another layer's picture, never its own
        if (layer.blob) {
          const e = load(blobUrl(layer.blob));
          if (e.state !== 'ready') return waiting(e);
          if (layer.projection && layer.projection.camera) return mappedSource(env, layer, e.img);
          return layer.placement ? placed(env, e.img, layer.placement, 'image') : fromImage(env, layer, e.img, 'image');
        }
        if (env.mode !== 'animatic') return null;
        if (layer.kind === 'background') {   // the layout stands in only while no background layer has a picture
          const painted = (env.shot.layers || []).some((l) => l.kind === 'background' && l.blob && l.visible !== false);
          return painted ? null : layoutSource(env);
        }
        return layer.kind === 'guide' && env.rig ? standIn(env, null) : null; // guide: every mannequin
      }
      default: return null;
    }
  }

  // Previous drawing tinted red, next drawing tinted green, both faint (classic onion skin).
  function drawOnion(env, layer, v, shake) {
    const entry = env.index.get(layer.id);
    if (!entry) return;
    const fe = cycledFrame(env.f, layer.cycle);
    let cur = null, next = null;
    for (const x of entry.frames) { if (x <= fe) cur = x; else { next = x; break; } }
    let prev = null;
    for (const x of entry.frames) { if (x < (cur ?? fe)) prev = x; else break; }
    for (const [fr, color] of [[prev, ONION_TINT.prev], [next, ONION_TINT.next]]) {
      if (fr == null) continue;
      const src = drawingSource(env, layer, entry.byFrame.get(fr), 'onion');
      if (!src || !src.ready) continue;
      const M = finalMatrix(env.W, env.H, env.cam, layer, v, src.w, src.h, src.fit, shake);
      const grp = group(env, 'ghost', M, src.paint);
      tint(grp, color, 0.7);
      blit(env, grp, env.opts.onion.opacity ?? 0.25, 'source-over');
    }
  }

  // Paint a layer's picture through M (picture pixels -> composition pixels) at `alpha`, with the layer's blend, flashes, motion blur (smearPlan)
  // and effects (layerFx).
  function paintSource(env, layer, src, M, alpha, op, flashes, fx = null, smear = null) {
    const { g } = env;
    const pad = smear ? Math.min(Math.round(Math.max(env.W, env.H) * env.sc), Math.ceil(smear.pad * env.sc) + 2) : 0;
    const clip = src.clipBase ? clipOf(env, src.clipBase, pad) : null;   // a face part is cut to the outline of the drawing it is laid on
    if (!fx && !smear && !flashes.length && !clip && !(src.vector && (alpha < 1 || op !== 'source-over'))) {
      g.save();
      g.globalAlpha = alpha; g.globalCompositeOperation = op;
      g.transform(M[0], M[1], M[2], M[3], M[4], M[5]);
      src.paint(g);
      g.restore();
      return;
    }
    let grp = group(env, 'layer', M, src.paint, pad, smear && src.vector ? [src.w, src.h] : null);
    if (clip) {   // keep the part only where the base drawing is (multiplied by its alpha)
      grp.og.globalCompositeOperation = 'destination-in';
      grp.og.drawImage(clip.off, 0, 0);
      grp.og.globalCompositeOperation = 'source-over';
    }
    if (smear) grp = smeared(env, grp, smear);
    const light = fx ? effects(env, layer, grp, src, M, fx, !clip && !smear, smear) : null;   // blur in place; the glow's light to add
    for (const fl of flashes) tint(grp, fl.color, fl.a);
    blit(env, grp, alpha, op);
    if (light) blit(env, light, alpha, 'lighter');
  }

  // Blur and glow (compositor-fx.js applyFx, compose._effects) on a layer painted on its canvas `grp`: the blur in place, and the glow's light
  // returned as a canvas to add (or null). Worked out on a copy at most FX_PIXELS big (FX_DRAFT while playing), stretched back when smaller.
  function effects(env, layer, grp, src, M, fx, keep, smear = null) {
    const { px, py } = grp;
    const q = Math.min(1, Math.sqrt((env.opts.playing ? FX_DRAFT : FX_PIXELS) / (px * py)));
    const cw = Math.max(1, Math.round(px * q)), ch = Math.max(1, Math.round(py * q)), sx = (cw / env.W), sy = (ch / env.H);
    const blur = fx.blur * sx, glow = fx.glow ? { ...fx.glow, radius: fx.glow.radius * sx } : null;
    // where the picture is on the working canvas: the corners of its box through M (compose._warp's box), and through each of a smear's times
    const [bx, by, bw, bh] = src.box || [0, 0, src.w, src.h];
    const pts = [];
    for (const D of smear ? smear.deltas : [[1, 0, 0, 1, 0, 0]]) for (const [x, y] of [[bx, by], [bx + bw, by], [bx + bw, by + bh], [bx, by + bh]]) pts.push(apply(mul(D, M), x, y));
    const x0 = Math.max(0, Math.floor(Math.min(...pts.map((p) => p[0])) * sx)), x1 = Math.min(cw, Math.ceil(Math.max(...pts.map((p) => p[0])) * sx));
    const y0 = Math.max(0, Math.floor(Math.min(...pts.map((p) => p[1])) * sy)), y1 = Math.min(ch, Math.ceil(Math.max(...pts.map((p) => p[1])) * sy));
    if (!(x1 > x0 && y1 > y0)) return null;
    const work = readCanvas('fx', cw, ch), wg = work._read;
    const key = keep && src.still ? `${src.still}|${M.map((v) => v.toFixed(6)).join(',')}|${cw}x${ch}|${blur.toFixed(4)}|${glow ? `${glow.threshold}|${glow.radius.toFixed(4)}|${glow.tint}` : ''}` : null;
    let got = key && fxKept.get(layer.id)?.key === key ? fxKept.get(layer.id) : null;
    if (!got) {
      wg.setTransform(1, 0, 0, 1, 0, 0); wg.globalAlpha = 1; wg.globalCompositeOperation = 'copy';
      wg.imageSmoothingEnabled = true; wg.imageSmoothingQuality = env.smoothing;
      wg.drawImage(grp.off, 0, 0, px, py, 0, 0, cw, ch);
      wg.globalCompositeOperation = 'source-over';
      const id = wg.getImageData(x0, y0, x1 - x0, y1 - y0), d = id.data, pre = new Uint8Array(d.length);
      for (let i = 0; i < d.length; i += 4) {   // the canvas hands out straight alpha; the effects work premultiplied
        const a = d[i + 3];
        if (!a) continue;
        pre[i] = (d[i] * a + 127) / 255; pre[i + 1] = (d[i + 1] * a + 127) / 255; pre[i + 2] = (d[i + 2] * a + 127) / 255; pre[i + 3] = a;
      }
      const r = FX.applyFx(x0, y0, pre, x1 - x0, y1 - y0, cw, ch, blur, glow);
      got = { key, blurred: blur >= FX.BLUR_MIN ? { x: r.x, y: r.y, data: straight(r.px, r.w, r.h) } : null,
        light: r.light ? { x: r.light.x, y: r.light.y, w: r.light.w, h: r.light.h, rgb: r.light.rgb } : null };
      if (key) fxKept.set(layer.id, got); else fxKept.delete(layer.id);
    }
    if (got.blurred) {   // the layer's canvas now holds the blurred picture
      wg.clearRect(0, 0, cw, ch);
      wg.putImageData(got.blurred.data, got.blurred.x, got.blurred.y);
      grp.og.setTransform(1, 0, 0, 1, 0, 0);
      grp.og.globalAlpha = 1; grp.og.globalCompositeOperation = 'copy';
      grp.og.drawImage(work, 0, 0, cw, ch, 0, 0, px, py);
      grp.og.globalCompositeOperation = 'source-over';
    }
    if (!got.light) return null;
    const lc = readCanvas('fxlight', cw, ch), lg = lc._read;
    lg.clearRect(0, 0, cw, ch);
    const L = got.light;
    lg.putImageData(new ImageData(FX.lightPixels({ ...L, strength: fx.glow.strength }), L.w, L.h), L.x, L.y);
    return { off: lc, og: lg, px: cw, py: ch };
  }
  // Motion blur (compose._smeared): the layer's picture, painted with room around the frame on `grp`, drawn again where it is at each time of
  // the shutter (smear.deltas, frame pixels) at 1/n each, added up ('lighter' sums the premultiplied pixels: their mean). A canvas of the frame.
  function smeared(env, grp, smear) {
    const { px, py, pad } = grp, k = px / env.W, n = smear.deltas.length;
    const out = canvasOf('smear', px, py), sg = out.getContext('2d');
    sg.setTransform(1, 0, 0, 1, 0, 0);
    sg.globalAlpha = 1; sg.globalCompositeOperation = 'source-over';
    sg.clearRect(0, 0, px, py);
    sg.imageSmoothingEnabled = true; sg.imageSmoothingQuality = env.smoothing;
    sg.globalCompositeOperation = 'lighter'; sg.globalAlpha = 1 / n;
    for (const D of smear.deltas) {   // canvas pixels of the frame: S(k) . D . S(1/k), the room's corner at (-pad, -pad)
      sg.setTransform(D[0], D[1], D[2], D[3], D[4] * k, D[5] * k);
      sg.drawImage(grp.off, -pad, -pad);
    }
    sg.setTransform(1, 0, 0, 1, 0, 0);
    sg.globalAlpha = 1; sg.globalCompositeOperation = 'source-over';
    return { off: out, og: sg, px, py, pad: 0 };
  }

  // Premultiplied bytes (w x h) as ImageData, which has straight alpha.
  function straight(px, w, h) {
    const out = new ImageData(w, h), d = out.data;
    for (let i = 0; i < px.length; i += 4) {
      const a = px[i + 3];
      if (!a) continue;
      d[i] = (px[i] * 255) / a; d[i + 1] = (px[i + 1] * 255) / a; d[i + 2] = (px[i + 2] * 255) / a; d[i + 3] = a;
    }
    return out;
  }

  // Camera-mapped plates that follow each other in the stack with the same placement, normal blend and no flash are drawn
  // over each other on the GPU and handed to the 2D canvas once: what costs is getting the pixels back, not drawing them.
  // gatherPlate() collects them; the first thing drawn after them, or the end of the stack, flushes them first, so the order holds.
  const sameMatrix = (a, b) => a.every((v, i) => Math.abs(v - b[i]) < 1e-9);
  function gatherPlate(env, layer, src, M, alpha) {
    let b = env.batch;
    if (b && !sameMatrix(b.M, M)) { flushPlates(env); b = null; }
    if (!b) b = env.batch = { M, items: [] };
    b.items.push({ layer, src, M, alpha });
  }
  function flushPlates(env) {
    const b = env.batch;
    if (!b) return;
    env.batch = null;
    const { g, W, H } = env, { ow, oh } = b.items[0].src.plate;
    const r = plates.renderStack(b.items.map(({ src, alpha }) => ({ ...src.plate, opacity: alpha })), W, H, ow, oh);
    if (!r) {   // no WebGL: one by one
      for (const { layer, src, M, alpha } of b.items) paintSource(env, layer, src, M, alpha, 'source-over', []);
      return;
    }
    env.report.plates = r.backend;
    g.save();
    g.globalAlpha = 1; g.globalCompositeOperation = 'source-over';
    g.transform(b.M[0], b.M[1], b.M[2], b.M[3], b.M[4], b.M[5]);
    drawPlate(g, r, W, H, ow, oh);
    g.restore();
  }

  function drawLayer(env, layer) {
    const { W, H, f, fps, cam, report } = env;
    const v = layerValues(layer, f);
    const shake = shakeOffset(layer, f, fps);
    const alpha = clamp01((layer.opacity ?? 1) * v.opacity);
    if (env.opts.onion && env.opts.onion.layerId === layer.id && layer.kind === 'cel' && alpha > 0) { flushPlates(env); drawOnion(env, layer, v, shake); }
    const src = resolve(env, layer);
    // (candidate: the job of a drawing waiting for review the layer shows, or of a plate standing on it: review-model.js withPlates)
    const entry = { id: layer.id, name: layer.name, kind: layer.kind, source: src ? src.tag : 'none', frame: src?.frame ?? null, carried: !!src?.carry, candidate: src?.candidate ?? (src && layer.candidate) ?? null, lit: !!src?.lit };
    report.layers.push(entry);
    if (!src) return;
    if (src.pending) report.pending++;
    if (!src.ready) return;
    let M = finalMatrix(W, H, cam, layer, v, src.w, src.h, src.fit, shake);
    if (src.carry) M = mul(M, src.carry);   // M_layer . C . (the piece at its window)
    if (env.opts.selectedLayerId === layer.id) {
      const [bx, by, bw, bh] = src.box || [0, 0, src.w, src.h];
      report.outline = [[bx, by], [bx + bw, by], [bx + bw, by + bh], [bx, by + bh]].map(([x, y]) => apply(M, x, y));
    }
    recordPlacement(entry, { layer, src, M, outer: mul(T(shake[0], shake[1]), cameraMatrix(W, H, cam, layer.parallax)), v, W, H, f, alpha });
    if (alpha <= 0 || src.blank) return;
    if (src.shows) for (const id of src.shows) env.standCast.add(id);
    if (src.hitOnly) { if (src.parts) refit(entry, src.parts); return; }   // (its pixels are in the picture of the layer under it)
    if (src.tag === 'standin') env.standCast.add(layer.kind === 'guide' ? '*' : layer.cast_id);   // the rig overlay can skip it
    const op = BLEND[layer.blend] || 'source-over';
    const flashes = flashOverlays(layer, f);
    const fx = layerFx(env.shot, layer, f);
    let smear = null;
    try { smear = smearPlan(env.rig, env.shot, layer, f, src, W, H, env.opts.playing ? 8 : 16); } catch (e) { console.warn('motion blur', layer.id, e); }
    if (smear) entry.smear = { times: smear.times, deltas: smear.deltas };
    if (src.plate && op === 'source-over' && !flashes.length && !fx && !smear) { gatherPlate(env, layer, src, M, alpha); return; }
    flushPlates(env);
    paintSource(env, layer, src, M, alpha, op, flashes, fx, smear);
    if (src.parts) refit(entry, src.parts);   // a stand-in is as big as the figures it drew
  }

  // Paint figures into the 'rig' offscreen canvas (the same size and transform as the visible canvas, so the blit is exactly
  // pixel for pixel), copy back only the area they cover at `alpha`, and wipe that area again: the canvas is clear for the
  // next use and a frame costs in proportion to the figures, not to the picture.
  function flatRig(env, M, alpha, ids) {
    const { g, W, H, shot, f, rig, base: B } = env;
    const cw = g.canvas.width, ch = g.canvas.height;
    const off = canvasOf('rig', cw, ch), og = off.getContext('2d');
    og.globalAlpha = 1; og.globalCompositeOperation = 'source-over';
    og.setTransform(B.a, B.b, B.c, B.d, B.e, B.f);
    og.transform(M[0], M[1], M[2], M[3], M[4], M[5]);
    let parts;
    try { parts = drawWithHeld(og, rig, shot, f, ids, W, H, { mouths: mouthsAt(shot, f), eyes: eyesAt(shot, f) }); } catch (e) { og.setTransform(1, 0, 0, 1, 0, 0); og.clearRect(0, 0, cw, ch); throw e; }
    og.setTransform(1, 0, 0, 1, 0, 0);
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const { box } of parts) {
      for (const [x, y] of [[box[0], box[1]], [box[2], box[1]], [box[2], box[3]], [box[0], box[3]]]) {
        const [u, v] = apply(M, x, y);
        const dx = B.a * u + B.c * v + B.e, dy = B.b * u + B.d * v + B.f;
        x0 = Math.min(x0, dx); x1 = Math.max(x1, dx); y0 = Math.min(y0, dy); y1 = Math.max(y1, dy);
      }
    }
    if (!(x1 >= x0)) return;
    const bx = Math.max(0, Math.floor(x0) - 3), by = Math.max(0, Math.floor(y0) - 3);
    const bw = Math.min(cw, Math.ceil(x1) + 3) - bx, bh = Math.min(ch, Math.ceil(y1) + 3) - by;
    if (bw <= 0 || bh <= 0) return;
    g.save();
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.globalAlpha = alpha; g.globalCompositeOperation = 'source-over';
    g.drawImage(off, bx, by, bw, bh, bx, by, bw, bh);
    g.restore();
    og.clearRect(bx, by, bw, bh);
  }

  // The rig overlay: each cast member's mannequin through the staging camera at frame f, on top of the layers. It goes
  // through the same matrix as that member's cel layer (2D camera move with the layer's parallax, the layer's own
  // transform and shake), so it sits exactly where the drawing is, and it follows the layer's visibility and opacity.
  // Figures that share a matrix are drawn together (all facets sorted far to near); below full strength each group is
  // flattened first so the figure itself stays solid and only the figure as a whole is see-through.
  function drawRigOverlay(env) {
    const { g, shot, f, W, H, fps, cam, rig } = env;
    const opacity = clamp01(env.opts.rigOverlay.opacity ?? 1);
    if (!rig || opacity <= 0) return 0;
    const groups = new Map();
    for (const c of shot.cast || []) {
      if (env.standCast.has('*') || env.standCast.has(c.id)) continue;   // the stand-in already shows this one
      const layer = (shot.layers || []).find((l) => l.kind === 'cel' && l.cast_id === c.id);
      if (layer && layer.visible === false) continue;
      const v = layer ? layerValues(layer, f) : null;
      const alpha = opacity * (layer ? clamp01((layer.opacity ?? 1) * v.opacity) : 1);
      if (alpha <= 0) continue;
      const M = layer ? finalMatrix(W, H, cam, layer, v, W, H, 1, shakeOffset(layer, f, fps)) : cameraMatrix(W, H, cam, 1);
      const key = `${alpha.toFixed(3)}|${M.map((x) => x.toFixed(4)).join(',')}`;
      if (!groups.has(key)) groups.set(key, { M, alpha, ids: [] });
      groups.get(key).ids.push(c.id);
    }
    for (const { M, alpha, ids } of groups.values()) {
      if (alpha >= 0.999) { g.save(); g.transform(M[0], M[1], M[2], M[3], M[4], M[5]); drawWithHeld(g, rig, shot, f, ids, W, H, { mouths: mouthsAt(shot, f), eyes: eyesAt(shot, f) }); g.restore(); }
      else flatRig(env, M, alpha, ids);
    }
    let n = 0;
    for (const { ids } of groups.values()) n += ids.length;
    return n;
  }

  function render(g, shot, f, opts = {}) {
    const W = opts.W || shot.width || 1920, H = opts.H || shot.height || 1080;
    const report = { layers: [], pending: 0, outline: null, rig: 0, plates: null };
    g.save();
    const base = g.getTransform();
    const sc = Math.min(opts.pixelScale || Math.hypot(base.a, base.b) || 1, 4096 / Math.max(W, H));
    g.beginPath(); g.rect(0, 0, W, H); g.clip();
    g.globalAlpha = 1; g.globalCompositeOperation = 'source-over';
    g.imageSmoothingEnabled = true; g.imageSmoothingQuality = opts.smoothing || 'high';
    g.fillStyle = '#000000'; g.fillRect(0, 0, W, H);
    const env = {
      g, W, H, f, shot, fps: shot.fps || 24, sc, base, report, opts, rig: opts.rig,
      mode: opts.mode === 'final' ? 'final' : 'animatic', cam: cameraValues(shot, f), index: drawingIndex(opts.drawings),
      smoothing: opts.smoothing || 'high', standCast: new Set(), camAt: staging(shot), lit: null,
    };
    if (opts.lit && env.mode === 'animatic' && env.rig && pictures.can(opts.playing)) {   // the animatic is lit: what each picture holds
      try {
        const staleOf = (layer, shown) => {
          const member = (shot.cast || []).find((c) => c.id === layer.cast_id);
          try { return isStale(env.rig, shot, member, layer, shown, f, W, H); } catch (e) { console.warn('stale', layer.id, e); return false; }
        };
        env.lit = litPlan(shot, f, { frames: (l) => env.index.get(l.id)?.frames || [], stale: staleOf });
      } catch (e) { console.warn('lit plan', e); }
    }
    for (const layer of plateOrder(shot.layers || [], f, shot, opts.rig)) {   // bottom plates painted for this frame are drawn last of their run
      if (layer.visible === false) continue;
      try { drawLayer(env, layer); } catch (e) { console.error('layer', layer.id, e); }
    }
    try { flushPlates(env); } catch (e) { console.error('plates', e); }
    if (opts.rigOverlay && env.rig) {
      try { report.rig = drawRigOverlay(env); } catch (e) { console.error('rig overlay', e); }
    }
    const fa = fadeAlpha(shot, f);
    if (fa > 0) { g.globalAlpha = fa; g.fillStyle = '#000000'; g.fillRect(0, 0, W, H); }
    g.restore();
    return report;
  }

  // Start loading every image the shot can show so playback does not stutter.
  function preload(shot, drawings) {
    for (const l of shot?.layers || []) {
      if (!l.blob) continue;
      const e = load(blobUrl(l.blob));
      if (l.projection && l.projection.camera) {   // a plate's texture is made now, not when it first comes into view
        const warm = () => plates.warm(l.blob, e.img);
        if (e.state === 'ready') warm(); else e.onReady = warm;
      }
    }
    for (const d of drawings || []) if (d.blob) load(blobUrl(d.blob));
  }

  return {
    render, preload, load,
    onLoad(fn) { subs.add(fn); return () => subs.delete(fn); },
    clear() { cache.clear(); grids.clear(); lastLayout.clear(); plates.clear(); pictures.clear(); },
  };
}
