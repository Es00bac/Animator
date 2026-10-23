// The browser's side of the lit animatic (docs/design.md "Lit look"): the person's choice of Lit or Plain, and the lit pictures the Composite and the Rig & staging
// view draw. A picture is made by the GPU (lit-gl.js) or, without WebGL2, by the software twin (lit-cpu.js) at a much smaller size; either way it is remembered
// for as long as nothing in it changes, so a hover or a selection does not draw it again.
import { cameraAt, evaluatePose, objectsAt } from './rig3d.js';
import { MODES, isLit } from './lit-data.js';
import { createLitGL } from './lit-gl.js';
import { renderLitCPU } from './lit-cpu.js';

export const CPU_PIXELS = 60000;   // the software twin draws about this many pixels (a bit over half a second); it is not used while playing
const GPU_PIXELS = 2.4e6;          // the GPU draws at most this many (the multisampled float targets of a bigger picture would take half a gigabyte), and
const GPU_SIDE = 4096;             // at most this many on a side: a bigger picture is drawn smaller and stretched
const KEEP_PIXELS = 16e6;          // the pictures kept, together

// ---- The choice: Lit, Plain, or neither (auto: the studio's setting animatic_look, which by default lights a shot that has a look or lights) ----
const KEY = 'animator.look';
const listeners = new Set();
let chosen = null;
const readChoice = () => { try { const v = localStorage.getItem(KEY); return MODES.includes(v) ? v : 'auto'; } catch { return 'auto'; } };
export const lookChoice = {
  get() { return chosen ?? (chosen = readChoice()); },
  set(v) {
    v = MODES.includes(v) ? v : 'auto';
    if (v === lookChoice.get()) return;
    chosen = v;
    try { localStorage.setItem(KEY, v); } catch { /* storage unavailable */ }
    for (const fn of [...listeners]) { try { fn(v); } catch (e) { console.error(e); } }
  },
  on(fn) { listeners.add(fn); return () => listeners.delete(fn); },
};

// Whether the animatic of a shot is drawn lit now. setting: the studio's animatic_look.
export function litNow(shot, setting = null) {
  const c = lookChoice.get();
  return isLit(shot, c === 'auto' ? null : c, setting);
}

// A click on Lit (wantLit) or on Plain: what the studio would do anyway is "auto" again, so a shot that is given a look later follows it.
export function chooseLook(shot, setting, wantLit) {
  lookChoice.set(wantLit === isLit(shot, null, setting) ? 'auto' : wantLit ? 'lit' : 'plain');
}

// ---- The pictures ------------------------------------------------------------------------------------------------------------------------
// What a picture is made of: the view, the look and lights, the blocks at f and the characters at f (their pose, build, markers, palette, place in the cast).
function signature(backend, shot, f, w, h, camera, o) {
  const cast = shot.cast || [];
  const mine = cast.map((c, i) => [c, i]).filter(([c]) => !o.castIds || o.castIds.includes(c.id));
  return JSON.stringify([backend, w, h, f, o.scene !== false, camera, o.view || null, o.lightCam || null, shot.look || null, shot.lights || null, objectsAt(shot, f),
    mine.map(([c, i]) => [c.id, i, evaluatePose(c.keys || [], f), c.body || null, c.markers || null, c.palette || null,
      o.mouths ? o.mouths[c.id] ?? null : null, o.eyes ? o.eyes[c.id] ?? null : null])]);
}

// options.backend: 'gl', 'cpu' or 'auto' (the GPU when there is WebGL2).
export function createLitPictures(options = {}) {
  const want = options.backend || 'auto';
  let gl;   // undefined: not tried yet; null: there is none (or it failed)
  const kept = new Map();   // signature -> {canvas, parts, w, h}, the least recently used first
  const spare = [];         // the canvases of pictures let go, to draw the next ones on (playing makes one picture a frame)
  const backend = () => {
    if (want !== 'cpu' && gl === undefined) {
      try { gl = createLitGL(); } catch (e) { console.warn('lit: WebGL2 failed, drawing in software', e); gl = null; }
    }
    return want !== 'cpu' && gl ? 'gl' : 'cpu';
  };
  const trim = () => {
    let px = 0;
    for (const e of kept.values()) px += e.w * e.h;
    for (const [k, e] of kept) {
      if (px <= KEEP_PIXELS || kept.size <= 1) break;
      kept.delete(k); px -= e.w * e.h;
      if (spare.length < 3) spare.push(e.canvas);
    }
  };
  const canvasFor = (w, h) => {
    const c = spare.pop() || document.createElement('canvas');
    if (c.width !== w) c.width = w;
    if (c.height !== h) c.height = h;
    return c;
  };
  return {
    backend,
    // Whether a picture can be had now: always on the GPU, and in software only while still (a picture takes a good half second).
    can(playing = false) { return backend() === 'gl' || !playing; },
    // The picture of frame f at about w x h: {canvas, parts: [{id, box}] (the characters' boxes in the canvas's pixels), w, h} or null when it cannot be had now.
    // o: castIds (null: every character), scene (false: the characters alone), camera, view ({focal, cx, cy}: the part of the camera's picture drawn),
    // lightCam (see lit-cpu.js), mouths, eyes, playing.
    get(rig, shot, f, w, h, o = {}) {
      const be = backend();
      if (be === 'cpu' && o.playing) return null;
      const k = Math.min(1, Math.sqrt((be === 'cpu' ? CPU_PIXELS : GPU_PIXELS) / (w * h)), be === 'cpu' ? 1 : GPU_SIDE / Math.max(w, h));
      if (k < 1) {   // smaller; a window of the camera's picture keeps its place in it
        const w2 = Math.max(8, Math.round(w * k)), h2 = Math.max(8, Math.round(h * k));
        if (o.view) o = { ...o, view: { focal: o.view.focal * h2 / h, cx: o.view.cx * w2 / w, cy: o.view.cy * h2 / h } };
        w = w2; h = h2;
      }
      const camera = o.camera || cameraAt(shot, f);
      const key = signature(be, shot, f, w, h, camera, o);
      let e = kept.get(key);
      if (e) { kept.delete(key); kept.set(key, e); return e; }
      const parts = [], opts = { castIds: o.castIds ?? null, scene: o.scene !== false, camera, view: o.view, lightCam: o.lightCam, mouths: o.mouths, eyes: o.eyes, parts };
      const canvas = canvasFor(w, h);
      const g = canvas.getContext('2d');
      if (be === 'gl') {
        try {
          const src = gl.render(rig, shot, f, w, h, opts);
          g.globalCompositeOperation = 'copy';   // (a canvas used before holds an older picture: this one replaces it, transparency and all)
          g.drawImage(src, 0, 0);
          g.globalCompositeOperation = 'source-over';
        } catch (err) {
          console.warn('lit: WebGL2 failed, drawing in software', err);
          gl = null;
          spare.push(canvas);
          return o.playing ? null : this.get(rig, shot, f, w, h, o);
        }
      } else {
        const img = renderLitCPU(rig, shot, f, w, h, opts);
        g.putImageData(new ImageData(img.data, w, h), 0, 0);
      }
      e = { canvas, parts, w, h };
      kept.set(key, e);
      trim();
      return e;
    },
    clear() { kept.clear(); spare.length = 0; },
    dispose() { kept.clear(); spare.length = 0; if (gl) gl.dispose(); gl = undefined; },
  };
}
