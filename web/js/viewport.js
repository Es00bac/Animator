// Rig & staging tab: a canvas viewport on the 3D mannequin rig, with a side inspector.
// Two kinds of view of the same scene. The editor views are the person's own: "Orbit" turns around the scene and "Fly" moves
// freely through it (viewport-fly.js); there the shot camera is an object in the scene (a body, its view cone, its path:
// viewport-camera.js). "Look through camera" shows exactly what the shot camera sees at this frame, masked to the shot's frame.
// "Set camera from view" turns the editor view into a camera key. Math and mannequin drawing come from rig3d.js.
import { el } from './ui.js';
import { cameraAt, cameraBasis, drawMannequins, evaluatePose, focalPx, isAnimated, loadRig, objectsAt, project, rigDef, solve } from './rig3d.js';
import { chooseLook, createLitPictures, litNow, lookChoice } from './lit-view.js';
import { mouthsAt } from './sound-math.js';
import { eyesAt } from './faces.js';
import { createActions } from './viewport-actions.js';
import { coneDepth, drawCone, drawConeWash, drawGuides, drawTrail, lookCamera, shotCameras } from './viewport-camera.js';
import * as SC from './scene-cams.js';
import { JOINT_LABEL, keyState, makeKey, onionFrames, upsertKey } from './viewport-data.js';
import { createMotion } from './motion.js';
import { floorPoint } from './motion-math.js';
import { LOOK_DEG_PER_PX, createFlyKeys, dolly, eyePos, isFlyKey, lookAround, lookDir, seat, slide, wheelMeters } from './viewport-fly.js';
import { showGuide } from './viewport-guide.js';
import { mountInspector } from './viewport-inspector.js';
import { clamp, distToSegment, fitPoints, floorHit, inPoly, orbitCamera, panOrbit, v3 } from './viewport-math.js';
import { blockOccluders, dotColor, drawAxes, drawBlock, drawBlocks, drawFloor, drawFloorTone, drawHalo, drawMotionPath, drawObjectPath, drawShadow, hexRgb, jointPoints, objectPath, sortBlocks } from './viewport-scene.js';
import { buildToolbar } from './viewport-toolbar.js';
import { fmt, store } from './viewport-ui.js';

const EDITOR_FOV = 40;   // the lens of the editor views (the shot camera has its own)
const PRESETS = { orbit34: [32, 16], front: [0, 3], side: [90, 3], top: [0, 84] };
const VIEWS = ['shot', 'orbit', 'fly'];

export async function mount(container, ctx) {
  const root = el('div', { class: 'rg-root' });
  container.replaceChildren(root);
  let rig;
  try { rig = await loadRig(ctx.api); } catch (e) {
    root.append(el('div', { class: 'empty error' }, `Could not load the rig: ${e.message}`));
    return;
  }

  const S = {
    view: store.get('view', 'shot'),    // 'shot' = look through the shot camera; 'orbit' and 'fly' are the person's own editor view
    nav: store.get('nav', 'orbit'),     // the editor view to come back to after looking through the camera
    orbit: { target: [0, 0.9, 0], dist: 7, az: 32, el: 16 },   // the editor camera, shared by Orbit and Fly (viewport-fly.js)
    onion: store.get('onion', { on: true, mode: 'keys', n: 3 }),
    joints: store.get('joints', true), paths: store.get('paths', true), inspector: store.get('inspector', true),
    guides: store.get('guides', false),
    joint: null, object: null, hover: null,
    flown: false,                       // Fly moved the camera since Orbit last chose its pivot
    pv: { cast: null, cam: null },   // local previews while a slider or the floor ring is being dragged
  };
  // The picked block is shared with the timeline (a block that moves has a row there): picking one here selects its row, and picking its
  // row picks it here.
  let pickedObject = null;
  Object.defineProperty(S, 'object', { enumerable: true, get: () => pickedObject, set: (id) => {
    id = id || null;
    if (id === pickedObject) return;
    pickedObject = id; ctx.state.selection.objectId = id; ctx.emit('select', { kind: 'objectId', id });
  } });
  if (!VIEWS.includes(S.view)) S.view = 'shot';
  if (S.view !== 'shot') S.nav = S.view;
  if (S.nav !== 'fly') S.nav = 'orbit';
  const act = createActions(ctx);
  const flyKeys = createFlyKeys();
  const canvas = el('canvas', { class: 'rg-canvas', tabindex: '0', 'aria-label': '3D rig viewport' });
  const hudTop = el('div', { class: 'rg-hud rg-hud-top' });
  const hudHelp = el('div', { class: 'rg-hud rg-hud-help' });
  const stage = el('div', { class: 'rg-stage' }, canvas, hudTop, hudHelp);
  const inspEl = el('aside', { class: 'rg-inspector' });
  let size = { w: 0, h: 0, dpr: 1 };
  let hit = { joints: [], tags: [], ring: null, bodies: [], blocks: [], cams: [], camBodies: [] };
  let lastView = null, drag = null, raf = 0, flyRaf = 0, flyT = 0, shotId = null, sceneId = null, needsFit = false, hudKey = '', narrowChecked = false, pointerOver = false;
  const g = canvas.getContext('2d');

  // Lit or Plain (lit-view.js): the staged scene in color and light, as the Composite's animatic draws it, by WebGL2. Without it the view stays plain.
  const pictures = createLitPictures({ backend: 'gl' });
  const litSetting = () => ctx.state.overview?.settings?.animatic_look ?? null;
  const litWanted = () => !!ctx.state.shot && litNow(ctx.state.shot, litSetting());
  let litWarned = false;
  const litActive = () => {
    if (!litWanted()) return false;
    if (pictures.can(false) && pictures.backend() === 'gl') return true;
    if (!litWarned) { litWarned = true; ctx.toast?.('The lit view needs WebGL2, which this browser does not offer: the Rig & staging view stays plain', 'warn', 6000); }
    return false;
  };

  // Host interface for the inspector and toolbar ---------------------------------------------------
  const H = {
    ctx, act,
    get shot() { return camShot(); },   // the open shot with the camera being worked on as its camera3d (the shot itself unless another camera of its scene is picked)
    get scene() { return ctx.sceneDoc(); },
    get frame() { return ctx.state.frame; },
    get member() { return selectedMember(); },
    get view() { return S.view; },
    get lit() { return litActive(); },   // the scene is drawn lit now
    setLook(wantLit) { if (ctx.state.shot) chooseLook(ctx.state.shot, litSetting(), wantLit); },
    get joint() { return S.joint; },
    get object() { return S.object; },
    selectedObject: () => (camShot()?.objects || []).find((o) => o.id === S.object) || null,
    setView(v) {
      if (v === S.view || !VIEWS.includes(v)) return;
      if (v === 'orbit') settle();   // turn about what Fly was looking at
      S.view = v; S.hover = null;
      if (v !== 'shot') { S.nav = v; store.set('nav', v); }
      store.set('view', v);
      flyKeys.clear();
      changed();
    },
    toggleLook() { H.setView(S.view === 'shot' ? S.nav : 'shot'); },
    setCameraFromView: () => setCameraFromView(),
    selectJoint(n) { S.joint = n; changed(); },
    selectObject(id) { S.object = id; changed(); },
    stopPlayback() { if (ctx.state.playing) { ctx.state.playing = false; ctx.emit('playing', false); } },
    redraw() { toolbar.sync(); schedule(); },   // (for the Motion tools: their state changed)
    repaint() { schedule(); },                  // (and where their clicks would land)
    showMotionPanel() { if (!S.inspector) H.toggleInspector(); inspector.openMotion(); },
    preview(castId, patch) { S.pv.cast = { castId, f: ctx.state.frame, patch }; schedule(); },
    previewCamera(c) { S.pv.cam = { f: ctx.state.frame, ...c }; schedule(); },
    endPreview() { S.pv = { cast: null, cam: null }; schedule(); },
    effectiveCamera: () => cameraAt(camShot(), ctx.state.frame),
    // The cameras of the scene for the picker: [{id, name, index, live, own, selected}] (empty for a shot that is not in a scene).
    cameras: () => { const { shot, scene } = effective(); return shotCameras(shot, scene, { frame: ctx.state.frame, selected: ctx.activeCameraId() }).filter((c) => c.scene); },
    pickCamera(id) { ctx.selectCamera(id); },
    lookThrough(id) { if (id) ctx.selectCamera(id); H.setView('shot'); },
    addCamera: () => addCameraFromView(),
    jointWorld: (member, joint) => solve(rigDef(), evaluatePose(member.keys, ctx.state.frame), member.body)[joint].pos,
    orbitPreset(k) { settle(); [S.orbit.az, S.orbit.el] = PRESETS[k]; changed(); },
    fitOrbit: () => fitOrbit(), frameCamera,
    setOnion(p) { Object.assign(S.onion, p); store.set('onion', S.onion); changed(); },
    toggle(k) { S[k] = !S[k]; store.set(k, S[k]); changed(); },
    toggleInspector() { S.inspector = !S.inspector; store.set('inspector', S.inspector); applyLayout(); if (S.inspector) inspector.update(); changed(); },
    showGuide: () => showGuide(ctx, S, selectedMember()),
  };
  // Handy for debugging in the console and for driving the viewport from a test: pixelOf(x, z) is where the floor point (x, z) is on the page.
  ctx.rigViewport = { state: S, canvas, hits: () => hit, host: H, pixelOf: (x, z, y = 0) => {
    const p = lastView && project(lastView.cam, [x, y, z], lastView.W, lastView.H, lastView.basis);
    const r = canvas.getBoundingClientRect(), c = p && toCanvas(lastView, p);
    return c ? [Math.round(r.left + c[0]), Math.round(r.top + c[1])] : null;
  } };
  H.motion = createMotion(H);   // the Motion tools: Walk / Run, Turn, Sit, Jump (motion.js)
  const toolbar = buildToolbar(S, H);
  const inspector = mountInspector(inspEl, H);
  root.append(toolbar.el, el('div', { class: 'rg-body' }, stage, inspEl));
  const applyLayout = () => root.classList.toggle('rg-no-inspector', !S.inspector);
  applyLayout();

  function selectedMember() {
    const s = ctx.state.shot;
    return s?.cast.find((c) => c.id === ctx.state.selection.castId) || null;
  }

  // The shot (and its scene) as the person currently sees it: stored data plus any in-progress drag preview. A lens or roll slider being
  // dragged previews on the camera being worked on: the shot's own (its camera3d) or another camera of the scene (the scene's keys).
  function effective() {
    const shot = ctx.state.shot;
    let scene = ctx.sceneDoc();
    if (!shot) return { shot, scene };
    let out = shot;
    const { cast, cam } = S.pv;
    if (cast) out = { ...out, cast: out.cast.map((c) => (c.id === cast.castId ? { ...c, keys: upsertKey(c.keys, makeKey(c, cast.f, cast.patch)) } : c)) };
    if (cam) {
      const id = ctx.activeCameraId();
      if (!scene || !id || id === shot.scene.camera_id) {
        const cur = cameraAt(shot, cam.f);
        const ex = shot.camera3d.keys.find((k) => k.f === cam.f);
        out = { ...out, camera3d: { keys: upsertKey(shot.camera3d.keys, { ...cur, ...cam, ease: ex?.ease || 'ease_in_out' }) } };
      } else {
        const view = SC.withCamera(shot, scene, id), start = SC.sceneStart(shot);
        const cur = cameraAt(view, cam.f), ex = view.camera3d.keys.find((k) => k.f === cam.f);
        const key = { ...cur, ...cam, f: start + cam.f, ease: ex?.ease || 'ease_in_out' };
        scene = { ...scene, cameras: scene.cameras.map((c) => (c.id === id ? { ...c, keys: upsertKey(c.keys, key) } : c)) };
      }
    }
    return { shot: out, scene };
  }
  // The same with the camera being worked on as camera3d: what the lens slider, the camera readout and Look through read.
  function camShot() {
    const { shot, scene } = effective();
    return SC.withCamera(shot, scene, ctx.activeCameraId());
  }

  // Theme --------------------------------------------------------------------------------------------
  let themeCache = null, themeAt = 0;
  function theme() {
    const now = performance.now();
    if (themeCache && now - themeAt < 500) return themeCache;
    const cs = getComputedStyle(canvas);
    const v = (n, d) => cs.getPropertyValue(n).trim() || d;
    const accent = v('--accent', '#4f5bd5'), cam = v('--tl-cam', '#178a99');   // the camera's color is the one its keys have on the timeline
    const cams = SC.camColors(v);   // a scene's cameras: each its own color, the same on the timeline's Cuts row
    themeCache = {
      cams, camsRgb: cams.map(hexRgb),
      paper: v('--vp-paper', '#f2f1ee'), orbitBg: v('--vp-orbit-bg', '#e6e4de'),
      floorNear: hexRgb(v('--vp-floor-near', '#f0eee9')), floorFar: hexRgb(v('--vp-floor-far', '#dcdad3')),
      gridMinor: v('--vp-grid', 'rgba(0,0,0,.09)'), gridMajor: v('--vp-grid-major', 'rgba(0,0,0,.17)'),
      text: v('--text', '#1d1d1f'), muted: v('--muted', '#6b6a66'), panel: v('--panel', '#fff'), line: v('--line-2', '#d0cdc5'),
      accent, accentRgb: hexRgb(accent), cam, camRgb: hexRgb(cam), camInk: v('--vp-cam-ink', '#fff'), dark: v('--vp-dark', '0') === '1', font: cs.fontFamily || 'system-ui, sans-serif',
    };
    themeAt = now;
    return themeCache;
  }
  const alpha = (T, a) => `rgba(${T.accentRgb[0]},${T.accentRgb[1]},${T.accentRgb[2]},${a})`;

  // Views --------------------------------------------------------------------------------------------
  // The shot frame: the staging camera's field of view describes it.
  function frameSize() {
    const shot = ctx.state.shot;
    return shot ? [shot.width || 1920, shot.height || 1080] : [1920, 1080];
  }

  // Looking through a camera shows the one being worked on (picked, else the shot's own); `info` says which, for the labels.
  function makeView(shot, scene, f) {
    const { w, h } = size;
    if (S.view !== 'shot') {
      const cam = orbitCamera(S.orbit, EDITOR_FOV);
      return { kind: 'editor', cam, basis: cameraBasis(cam), W: w, H: h, tx: 0, ty: 0, s: 1, w, h };
    }
    const [GW, GH] = frameSize();
    const pad = 20, cap = 22;
    const s = Math.max(0.05, Math.min((w - pad * 2) / GW, (h - pad * 2 - cap) / GH));
    const cams = shotCameras(shot, scene, { frame: f, selected: ctx.activeCameraId() });
    const info = lookCamera(cams), cam = info.at(f);
    return { kind: 'shot', cam, info, liveName: cams.find((c) => c.live)?.name || null, basis: cameraBasis(cam), W: GW, H: GH, tx: (w - GW * s) / 2, ty: (h - cap - GH * s) / 2 + 4, s, w, h };
  }
  // The palette slot of a camera: a plain shot's one camera has the first, the staging camera's own color.
  const slot = (c) => (c?.index || 0) % 8;
  const toCanvas = (V, p) => [p[0] * V.s + V.tx, p[1] * V.s + V.ty];

  // Rendering ----------------------------------------------------------------------------------------
  function schedule() { if (!raf) raf = requestAnimationFrame(render); }
  function changed() { toolbar.sync(); schedule(); }

  function resize() {
    const r = stage.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(0, Math.floor(r.width)), h = Math.max(0, Math.floor(r.height));
    if (w === size.w && h === size.h && dpr === size.dpr) return;
    size = { w, h, dpr };
    canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
    canvas.style.width = `${w}px`; canvas.style.height = `${h}px`;
    schedule();
  }

  function render() {
    raf = 0;
    resize();
    const { w, h, dpr } = size;
    if (!w || !h || !stage.offsetParent) return;
    const T = theme();
    const { shot, scene } = effective();
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (!shot) { drawEmpty(T, 'No shot open', 'Create a project and a shot from the top bar, then cast a character to pose it here.'); hudTop.textContent = ''; hudKey = ''; if (S.inspector) inspector.update(); return; }
    if (needsFit) { needsFit = false; fitOrbit(true); }
    const f = ctx.state.frame;
    const sel = shot.cast.find((c) => c.id === ctx.state.selection.castId) || null;
    const V = makeView(shot, scene, f);
    lastView = V;
    g.fillStyle = V.kind === 'shot' ? T.paper : T.orbitBg;
    g.fillRect(0, 0, w, h);

    g.save();
    g.setTransform(dpr * V.s, 0, 0, dpr * V.s, dpr * V.tx, dpr * V.ty);
    const world = drawWorld(V, T, shot, scene, sel, f, litActive());
    g.restore();
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (V.kind === 'shot') {
      drawFrameMask(V, T);
      drawCutout(V, world, sel);
      if (S.guides) drawGuides(g, V.tx, V.ty, V.W * V.s, V.H * V.s, { color: T.cams[slot(V.info)], font: T.font });
    }
    if (!shot.cast.length && !(shot.objects || []).length) drawHint(V, T);
    drawOverlays(V, T, shot, sel, f, world);
    updateHud(shot, scene, sel, f);
    if (S.inspector) inspector.update();
    const tool = H.motion.tool;   // a Motion tool is active: the pointer is a crosshair, a pointer only over what still takes clicks
    canvas.style.cursor = drag ? (drag.mode === 'look' ? 'crosshair' : drag.mode === 'orbit' || drag.mode === 'pan' ? 'grabbing' : 'default') : S.hover && (!tool || ['tag', 'cam'].includes(S.hover.type)) ? 'pointer' : tool ? 'crosshair' : V.kind === 'editor' ? 'grab' : 'default';
  }

  function drawEmpty(T, title, sub) {
    g.fillStyle = T.orbitBg; g.fillRect(0, 0, size.w, size.h);
    g.fillStyle = T.text; g.font = `600 15px ${T.font}`; g.textAlign = 'center'; g.fillText(title, size.w / 2, size.h / 2 - 6);
    g.fillStyle = T.muted; g.font = `13px ${T.font}`; g.fillText(sub, size.w / 2, size.h / 2 + 16);
  }

  // A friendly nudge on an empty set.
  function drawHint(V, T) {
    const cx = V.kind === 'shot' ? V.tx + (V.W * V.s) / 2 : size.w / 2, cy = V.kind === 'shot' ? V.ty + (V.H * V.s) * 0.42 : size.h * 0.68;
    g.save(); g.textAlign = 'center'; g.fillStyle = V.kind === 'shot' ? 'rgba(40,40,48,.62)' : T.muted;
    g.font = `600 15px ${T.font}`; g.fillText('Nothing staged yet', cx, cy);
    g.font = `13px ${T.font}`; g.fillText('Cast a character from the Library, then pose it here.', cx, cy + 22);
    g.restore();
  }

  // The path of each block that moves, worked out once per change of the shot (a held block needs its holder solved at every sample).
  const pathCache = new Map();
  function pathOf(shot, ob) {
    let p = pathCache.get(ob.id);
    if (!p) { p = objectPath(shot, ob, Math.max(1, shot.duration - 1), Math.max(2, Math.ceil(shot.duration / 90))); pathCache.set(ob.id, p); }
    return p;
  }
  const hexCss = (hex) => { const c = hexRgb(hex).map((v) => Math.round(v * 0.55)); return `rgb(${c[0]},${c[1]},${c[2]})`; };

  // The lit picture of the scene for the whole canvas, as the view V sees it (the camera's picture, the part of it the canvas shows): null when it cannot be had.
  function litPicture(V, shot, f) {
    const dpr = size.dpr, lightCam = V.kind === 'editor' ? H.effectiveCamera() : V.cam;   // (a shot without lights is lit from the shot camera's side, not from where you look)
    const view = { focal: focalPx(V.cam, V.H) * V.s * dpr, cx: (V.tx + (V.W * V.s) / 2) * dpr, cy: (V.ty + (V.H * V.s) / 2) * dpr };
    return pictures.get(rig, shot, f, Math.round(size.w * dpr), Math.round(size.h * dpr), { camera: V.cam, view, lightCam, mouths: mouthsAt(shot, f), eyes: eyesAt(shot, f), playing: ctx.state.playing });
  }
  // A 1 x 1 canvas with the transform of the view: what the lit picture stands in for is still drawn there, to know where it is (for picking).
  let dry = null;
  function dryContext(V) {
    dry = dry || document.createElement('canvas').getContext('2d');
    dry.canvas.width = dry.canvas.height = 1;
    dry.setTransform(size.dpr * V.s, 0, 0, size.dpr * V.s, size.dpr * V.tx, size.dpr * V.ty);
    return dry;
  }
  // The glow of the selected character in a lit view: the ring of the plain halo outside the character, since the figure is in the picture.
  let haloCanvas = null;
  function litHalo(V, shot, sel, f, px) {
    haloCanvas = haloCanvas || document.createElement('canvas');
    if (haloCanvas.width !== canvas.width || haloCanvas.height !== canvas.height) { haloCanvas.width = canvas.width; haloCanvas.height = canvas.height; }
    const og = haloCanvas.getContext('2d');
    og.setTransform(1, 0, 0, 1, 0, 0); og.clearRect(0, 0, haloCanvas.width, haloCanvas.height);
    og.setTransform(size.dpr * V.s, 0, 0, size.dpr * V.s, size.dpr * V.tx, size.dpr * V.ty);
    drawHalo(og, V, rig, sel, evaluatePose(sel.keys, f), { color: 'rgba(255,196,0,.55)', grow: 9 * px });
    og.globalCompositeOperation = 'destination-out';
    drawMannequins(og, rig, shot, f, [sel.id], V.W, V.H, { camera: V.cam });
    og.globalCompositeOperation = 'source-over';
    g.save(); g.setTransform(1, 0, 0, 1, 0, 0); g.drawImage(haloCanvas, 0, 0); g.restore();
  }

  function drawWorld(V, T, shot, scene, sel, f, lit = false) {
    const px = 1 / V.s;
    const isShot = V.kind === 'shot';
    const dark = !isShot && T.dark;
    // Lit: the picture of the scene in color and light stands in for the floor, the shadows, the blocks and the characters (what it stands in for is walked through on
    // a canvas nothing shows of, for what can be picked); everything that is not the scene itself is drawn over it as before.
    const pic = lit ? litPicture(V, shot, f) : null;
    const paint = pic ? dryContext(V) : g;
    if (pic) { g.save(); g.setTransform(1, 0, 0, 1, 0, 0); g.drawImage(pic.canvas, 0, 0, canvas.width, canvas.height); g.restore(); }
    // Floor: tone toward the horizon, then the 0.5 m grid (the same look as the pose guide).
    const area = { x0: -V.tx / V.s - 4, x1: (size.w - V.tx) / V.s + 4, y0: -V.ty / V.s - 4, y1: (size.h - V.ty) / V.s + 4 };
    if (pic) {   // (the lit floor has its own grid: only the colored axes of the editor views are kept)
      if (!isShot) drawFloor(g, V, { extent: 0.5, px, fade: 40, rgb: [0, 0, 0], aMinor: 0, aMajor: 0, axes: true, axisExtent: 24, axisX: 'rgba(217,72,59,.7)', axisZ: 'rgba(59,123,217,.7)', center: [0, 0] });
    } else {
      drawFloorTone(g, V, { ...area, near: isShot ? [242, 241, 238] : T.floorNear, far: isShot ? [228, 227, 223] : T.floorFar });
      // The editor views' grid follows the camera (whole meters), so it never ends under a view that has flown away from the origin.
      drawFloor(g, V, { extent: 12, px, fade: isShot ? 34 : 40, rgb: dark ? [255, 255, 255] : [0, 0, 0], aMinor: dark ? 0.08 : 0.1, aMajor: dark ? 0.16 : 0.2, axes: !isShot, axisExtent: 24, axisX: 'rgba(217,72,59,.7)', axisZ: 'rgba(59,123,217,.7)',
        center: isShot ? [0, 0] : [Math.round(V.cam.pos[0]), Math.round(V.cam.pos[2])] });
      // Things lying on the floor first (shadows, the walked path), so blocks can stand over them.
      for (const c of shot.cast) drawShadow(g, V, rig, c, evaluatePose(c.keys, f), { shadow: 'rgba(0,0,0,.15)' });
    }
    if (S.paths && sel) drawMotionPath(g, V, sel, shot, { px, color: alpha(T, 0.8) });
    H.motion.drawUnder(g, V, T, px);   // the path being laid, the planned footsteps, the facing arrow, the seat, the landing
    // The cameras, in the editor views only (looking through one, it is the view): the floor each covers and the path it travels. A shot
    // in a scene shows every camera of the scene, each in its own color: the live one (by the cut list) at full strength, the others dimmed,
    // the picked one outlined. Their paths cover the whole scene, with the keys named by scene frame.
    const [GW, GH] = frameSize();
    const inScene = SC.inScene(shot, scene);
    const span = inScene ? { duration: Math.max(scene.duration, SC.sceneStart(shot) + shot.duration), first: -SC.sceneStart(shot), offset: SC.sceneStart(shot) } : { duration: shot.duration, first: 0, offset: 0 };
    const list = isShot ? [] : shotCameras(shot, scene, { frame: f, selected: ctx.activeCameraId() });
    const cams = list.map((c) => {
      const cam = c.at(f), i = slot(c);
      return { c, cam, o: { px, rgb: T.camsRgb[i], color: T.cams[i], halo: T.dark ? 'rgba(20,21,24,.85)' : 'rgba(255,255,255,.85)', live: c.live || !c.scene, selected: c.scene && c.selected, multi: list.length > 1, dim: 0.4, far: coneDepth(cam), aspect: GW / GH, duration: span.duration, first: span.first, offset: span.offset, unit: clamp(Math.hypot(...cam.pos.map((v, k) => v - V.cam.pos[k])) * 0.04, 0.1, 0.75) } };
    }).sort((a, b) => (a.o.live - b.o.live) || (a.o.selected - b.o.selected));   // the live camera is drawn last, over the others
    for (const { c, o } of cams) if (S.paths) drawTrail(g, V, c, o);
    // Where the blocks that move go (the selected one stronger), then the blocks as they are at the playhead; a block that hides part
    // of a figure is painted again at the right moment while the figure is drawn.
    if (S.paths) {
      for (const ob of shot.objects || []) {
        if (!isAnimated(ob)) continue;
        const p = pathOf(shot, ob);
        drawObjectPath(g, V, p.pts, p.keys, { px, color: hexCss(ob.color), alpha: ob.id === S.object ? 0.95 : 0.5, selected: ob.id === S.object });
      }
    }
    const ordered = sortBlocks(V, objectsAt(shot, f));
    const bo = { px, accent: T.accent, selectedId: S.object };
    const blocks = drawBlocks(paint, V, ordered, bo);
    if (pic && S.object) {   // (the picked block's dashed outline, which the blocks draw for themselves)
      const picked = blocks.find((b) => b.id === S.object);
      if (picked) {
        g.save(); g.beginPath(); picked.poly.forEach((p, i) => (i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1]))); g.closePath();
        g.strokeStyle = T.accent; g.lineWidth = 2.2 * px; g.lineJoin = 'round'; g.setLineDash([6 * px, 3 * px]); g.stroke(); g.restore();
      }
    }
    for (const { cam, o } of cams) drawConeWash(g, V, cam, o);   // what the shot camera sees, under the figures
    const occlude = pic ? null : blockOccluders(V, ordered, (gg, ob) => drawBlock(gg, V, ob, bo), 3 * px);   // (the lit picture has the blocks in front of the figures)
    if (sel) { if (pic) litHalo(V, shot, sel, f, px); else drawHalo(g, V, rig, sel, evaluatePose(sel.keys, f), { color: 'rgba(255,196,0,.5)', grow: 9 * px }); }
    const ghosts = S.onion.on && sel ? onionFrames(sel, f, S.onion.mode, S.onion.n, shot.duration) : [];
    const edge = Math.max(1, 1.1 * px);
    for (const o of ghosts) drawMannequins(g, rig, shot, o.f, [sel.id], V.W, V.H, { camera: V.cam, ghost: true, alpha: 0.3, outline: edge, interleave: occlude });
    const drawn = drawMannequins(paint, rig, shot, f, null, V.W, V.H, { camera: V.cam, outline: edge, interleave: occlude, mouths: mouthsAt(shot, f), eyes: eyesAt(shot, f) });
    const cones = cams.map(({ c, cam, o }) => ({ c, cam, ...drawCone(g, V, cam, o) }));
    return { blocks, drawn, ghosts, cones };
  }

  // Looking through a camera: dim everything outside the shot's frame and outline it in the camera's color, the same color the camera
  // has in the editor views. In a scene the caption names the camera and says whether the cut list has it live at this frame.
  function drawFrameMask(V, T) {
    const x = V.tx, y = V.ty, fw = V.W * V.s, fh = V.H * V.s, info = V.info;
    g.save();
    g.beginPath(); g.rect(0, 0, size.w, size.h); g.rect(x, y, fw, fh);
    g.fillStyle = 'rgba(24,25,30,.5)'; g.fill('evenodd');
    g.strokeStyle = T.cams[slot(info)]; g.lineWidth = 2; g.strokeRect(x - 1, y - 1, fw + 2, fh + 2);
    g.fillStyle = 'rgba(255,255,255,.78)'; g.font = `11px ${T.font}`; g.textAlign = 'left';
    const who = !info?.scene ? 'Shot camera' : info.live ? `${info.name} (live now)` : `${info.name} (${V.liveName ? `${V.liveName} is live here` : 'not in the edit here'})`;
    g.fillText(`${who} · ${V.W} × ${V.H} · what the audience sees`, x, y + fh + 15);
    g.restore();
  }

  // The selected character's cut-out window: the canvas a drawing at this frame is generated on (same rule as
  // animator/framing.py fit_window), drawn as a dashed box with its canvas size.
  const CANVASES = [[1024, 1536], [1024, 1024], [1536, 1024]];
  function drawCutout(V, world, sel) {
    if (!sel || !world?.drawn) return;
    const parts = world.drawn.filter((d) => d.cast.id === sel.id);
    if (!parts.length) return;
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const d of parts) {
      const pts = d.pc ? [[d.pc[0], d.pc[1], Math.max(d.r, d.ry) * 1.3]] : [[d.pa[0], d.pa[1], d.r], [d.pb[0], d.pb[1], d.r]];
      for (const [px, py, r] of pts) { x0 = Math.min(x0, px - r); y0 = Math.min(y0, py - r); x1 = Math.max(x1, px + r); y1 = Math.max(y1, py + r); }
    }
    let bw = Math.max(x1 - x0, 48), bh = Math.max(y1 - y0, 48);
    const pad = 0.08 * Math.max(bw, bh);
    bw += 2 * pad; bh += 2 * pad;
    const a = bw / bh;
    const canvasWH = CANVASES.reduce((best, c) => (Math.abs(Math.log(c[0] / c[1] / a)) < Math.abs(Math.log(best[0] / best[1] / a)) ? c : best));
    const ca = canvasWH[0] / canvasWH[1];
    if (a > ca) bh = bw / ca; else bw = bh * ca;
    const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
    const [sx, sy] = toCanvas(V, [cx - bw / 2, cy - bh / 2]);
    g.save();
    g.setLineDash([5, 4]); g.strokeStyle = 'rgba(255,170,0,.9)'; g.lineWidth = 1.2;
    g.strokeRect(sx, sy, bw * V.s, bh * V.s); g.setLineDash([]);
    g.font = '600 11px system-ui, sans-serif'; g.fillStyle = 'rgba(200,120,0,.95)'; g.textAlign = 'left';
    g.fillText(`Drawn as a ${canvasWH[0]}×${canvasWH[1]} cut-out`, sx + 4, sy - 5);
    g.restore();
  }

  // keep: a tag whose anchor is on screen is slid sideways to stay fully on screen.
  function pill(text, x, y, { bg, fg, border, font = 11, align = 'center', pad = 6, keep = false }) {
    g.save();
    g.font = `600 ${font}px system-ui, sans-serif`;
    const tw = g.measureText(text).width, bw = tw + pad * 2, bh = font + 7;
    let bx = align === 'center' ? x - bw / 2 : align === 'left' ? x : x - bw;
    if (keep && x > 0 && x < size.w) bx = clamp(bx, 4, Math.max(4, size.w - bw - 4));
    g.beginPath(); g.roundRect(bx, y - bh / 2, bw, bh, bh / 2);
    g.fillStyle = bg; g.fill();
    if (border) { g.strokeStyle = border; g.lineWidth = 1.5; g.stroke(); }
    g.fillStyle = fg; g.textAlign = 'center'; g.textBaseline = 'middle';
    g.fillText(text, bx + bw / 2, y + 0.5);
    g.restore();
    return { x: bx, y: y - bh / 2, w: bw, h: bh };
  }

  function drawOverlays(V, T, shot, sel, f, world) {
    hit = { joints: [], tags: [], ring: null, bodies: [], blocks: [], cams: [], camBodies: [] };
    for (const d of world.drawn) {
      if (d.b.kind !== 'bone') continue;
      const a = toCanvas(V, d.pa), b = toCanvas(V, d.pb);
      hit.bodies.push({ id: d.cast.id, ax: a[0], ay: a[1], bx: b[0], by: b[1], r: Math.max(4, d.r * V.s) });
    }
    hit.blocks = world.blocks.map((bk) => ({ id: bk.id, poly: bk.poly.map((p) => toCanvas(V, p)) }));
    // Ghost labels: which frame each ghost shows.
    for (const o of world.ghosts) {
      const pose = evaluatePose(sel.keys, o.f);
      const jp = jointPoints(V, rig, sel, pose);
      if (!jp.tag) continue;
      const [x, y] = toCanvas(V, jp.tag);
      pill(`${o.dir < 0 ? '◂' : ''} f${o.f} ${o.dir > 0 ? '▸' : ''}`, x, y - 4, { bg: 'rgba(60,64,80,.55)', fg: '#fff', font: 10 });
    }
    // Name tags for every character.
    for (const c of shot.cast) {
      const jp = jointPoints(V, rig, c, evaluatePose(c.keys, f));
      if (!jp.tag) continue;
      const [x, y] = toCanvas(V, jp.tag);
      const on = sel && c.id === sel.id;
      const box = pill(c.name, x, y - 8, { bg: on ? T.accent : T.panel, fg: on ? '#fff' : T.text, border: on ? null : T.line, font: 11 });
      hit.tags.push({ id: c.id, ...box });
    }
    // The cameras (editor views): a tag with each one's name and lens. One camera: click it to look through it. Several (a scene): click
    // to pick one (Look through, Set camera from view and the timeline's camera row then act on it), click the picked one to look through.
    if (V.kind === 'editor') {
      drawAxes(g, 46, size.h - 76, V.basis, { axisX: '#d9483b', axisZ: '#3b7bd9' });
      for (const cn of world.cones) {
        const hov = S.hover?.type === 'cam' && S.hover.id === cn.c.id, many = cn.c.scene;
        if (cn.box) { const [x0, y0] = toCanvas(V, [cn.box[0], cn.box[1]]), [x1, y1] = toCanvas(V, [cn.box[2], cn.box[3]]); hit.camBodies.push({ id: cn.c.id, x: x0, y: y0, w: x1 - x0, h: y1 - y0 }); }
        if (!cn.label) continue;
        const [x, y] = toCanvas(V, cn.label), i = slot(cn.c), dim = many && !cn.c.live;
        const roll = cn.cam.roll ? ` · roll ${fmt(cn.cam.roll, 0)}°` : '';
        const name = many ? `${cn.c.name}${cn.c.live ? ' · live' : ''}` : cn.c.name;
        const bg = dim ? `rgba(${T.camsRgb[i].join(',')},.62)` : T.cams[i];
        const box = pill(`${name} · ${fmt(cn.cam.fov, 0)}° fov${roll}`, x, y - 4, { bg, fg: T.camInk, font: 10, border: hov || (many && cn.c.selected) ? (T.dark ? '#fff' : '#1d1d1f') : null, keep: true });
        hit.cams.push({ id: cn.c.id, ...box });
        if (hov) pill(many ? (cn.c.selected ? 'Click to look through this camera' : 'Click to pick this camera') : 'Click to look through this camera', x, y - 24, { bg: 'rgba(24,25,30,.88)', fg: '#fff', font: 11, keep: true });
      }
    }
    H.motion.drawAbove(g, V, T, 1, { pill, toCanvas, hover: S.hover, width: size.w });   // waypoint numbers, the arc of a jump, the seat's top
    if (!sel) return;
    const jp = jointPoints(V, rig, sel, evaluatePose(sel.keys, f));
    // Floor ring: grab it to slide the character around the set.
    const root = evaluatePose(sel.keys, f).root.pos;
    const r = 0.34 * (sel.body?.height_m ?? 1.7) / 1.7;
    const ring = Array.from({ length: 28 }, (_, i) => project(V.cam, [root[0] + r * Math.cos((i / 28) * 6.2832), 0.003, root[2] + r * Math.sin((i / 28) * 6.2832)], V.W, V.H, V.basis));
    if (ring.every(Boolean)) {
      const poly = ring.map((p) => toCanvas(V, p));
      const active = S.hover?.type === 'ring' || drag?.mode === 'ring';
      g.save(); g.beginPath(); poly.forEach((p, i) => (i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1]))); g.closePath();
      g.fillStyle = alpha(T, active ? 0.2 : 0.08); g.fill(); g.strokeStyle = alpha(T, active ? 1 : 0.7); g.lineWidth = 2; g.setLineDash(active ? [] : [5, 4]); g.stroke(); g.restore();
      hit.ring = { poly };
    }
    if (S.joints && !H.motion.tool) {
      for (const j of jp.joints) {
        const [x, y] = toCanvas(V, [j.x, j.y]);
        const on = j.name === S.joint, hov = S.hover?.type === 'joint' && S.hover.name === j.name;
        const rad = on ? 7.5 : hov ? 7 : 5;
        g.save();
        g.beginPath(); g.arc(x, y, rad, 0, 6.2832); g.fillStyle = dotColor(j.side); g.fill();
        g.lineWidth = 2; g.strokeStyle = '#fff'; g.stroke();
        if (on) { g.beginPath(); g.arc(x, y, rad + 3.5, 0, 6.2832); g.strokeStyle = T.accent; g.lineWidth = 2; g.stroke(); }
        g.restore();
        hit.joints.push({ name: j.name, x, y, r: rad + 4 });
        if (on || hov) pill(JOINT_LABEL[j.name] || j.name, x + rad + 8, y - 2, { bg: 'rgba(24,25,30,.88)', fg: '#fff', align: 'left', font: 11 });
      }
    }
    if (S.hover?.type === 'ring') pill('Drag to move on the floor', hit.ring.poly[0][0], hit.ring.poly[0][1] - 14, { bg: 'rgba(24,25,30,.88)', fg: '#fff', font: 11 });
  }

  // The label that says which kind of view this is: the person's own (Orbit, Fly), or a camera. In a scene it also says which camera the
  // cut list has live at this frame (the one the audience sees), whatever the view.
  function updateHud(shot, scene, sel, f) {
    const fps = shot.fps || 24, look = S.view === 'shot', multi = SC.inScene(shot, scene), sf = SC.sceneFrame(shot, f);
    let line2 = '';
    if (sel) {
      const ks = keyState(sel, f);
      line2 = ks.key ? `${sel.name} · pose key at frame ${f}` : `${sel.name} · in between${ks.prev && ks.next ? ` (frames ${ks.prev.f} → ${ks.next.f})` : ''}`;
    }
    const info = look ? lastView.info : null, cam = look ? lastView.cam : null;
    const key = look ? (info.keys || []).find((k) => k.f === f) : null;
    const where = `frame ${f}  ·  ${(f / fps).toFixed(2)} s${multi ? `  ·  scene frame ${sf}` : ''}`;
    const who = look && multi ? info.name : 'the shot camera';
    const text = look
      ? `Through ${who}  ·  ${fmt(cam.fov, 0)}° fov  ·  ${key ? '◆ camera key  ·  ' : ''}${where}`
      : `${S.view === 'fly' ? 'Fly' : 'Orbit'}: your own view, not ${multi ? 'a shot camera' : 'the shot camera'}  ·  ${where}`;
    // The live camera by the cut list.
    let live = '', liveSlot = 0;
    if (multi) {
      const i = SC.cutIndexAt(scene, sf), cut = scene.cuts[i], lc = cut && SC.cameraOf(scene, cut.camera_id);
      live = lc ? `Live now: ${lc.name} · cut ${i + 1} of ${scene.cuts.length}` : 'Live now: nothing (this frame is not in the edit)';
      liveSlot = lc ? SC.camIndex(scene, lc.id) : 0;
      if (look && lc && lc.id !== info.id) live += `  ·  you are looking through ${info.name}, which is not live here`;
    }
    const tool = H.motion.tool ? H.motion.prompt() : '';
    const sig = `${look}|${text}|${line2}|${S.view}|${live}|${look ? slot(info) : ''}|${H.motion.tool}|${tool}`;
    if (sig === hudKey) return;
    hudKey = sig;
    hudTop.classList.toggle('is-cam', look);
    hudTop.style.borderLeftColor = look && multi ? SC.camVar(slot(info)) : '';
    const badge = look
      ? el('span', { class: 'rg-badge cam', style: multi ? { background: SC.camVar(slot(info)) } : null }, multi ? info.name : 'Shot camera')
      : el('span', { class: 'rg-badge ed' }, 'Editor view');
    hudTop.replaceChildren(...[
      el('div', { class: 'rg-hud-row' }, badge, el('span', {}, text)),
      live ? el('div', { class: 'rg-hud-live' }, el('i', { style: { background: SC.camVar(liveSlot) } }), live) : null,
      line2 ? el('div', { class: 'rg-hud-sub' }, line2) : null,
      tool ? el('div', { class: 'rg-hud-tool' }, el('b', {}, 'Motion tool'), tool) : null].filter(Boolean));
    hudHelp.replaceChildren(...(H.motion.tool ? H.motion.help(cap, item) : helpItems(S.view)));
  }

  // The controls of the current view, as keycaps and what they do.
  const cap = (...names) => el('span', { class: 'rg-keys' }, names.map((n) => el('kbd', {}, n)));
  const item = (keysEl, what) => el('span', { class: 'rg-hint' }, keysEl, what);
  function helpItems(view) {
    if (view === 'fly') {
      return [item(cap('right-drag'), 'look'), item(cap('Alt', 'drag'), 'look'), item(cap('W', 'A', 'S', 'D'), 'move'), item(cap('Q'), 'down'), item(cap('E'), 'up'),
        item(cap('Shift'), 'faster'), item(cap('wheel'), 'dolly'), item(cap('drag'), 'slide'), item(cap('double-click'), 'fit')];
    }
    if (view === 'orbit') return [item(cap('drag'), 'turn'), item(cap('Shift', 'drag'), 'pan'), item(cap('right-drag'), 'pan'), item(cap('wheel'), 'zoom'), item(cap('double-click'), 'fit')];
    return [el('span', { class: 'rg-hint' }, 'The frame the pose guide, and so every drawing, is made from.'), item(cap('Esc'), 'back to your view')];
  }

  // The staged scene: where the cast stands and moves, the blocks, and (for Fit) the cameras' positions (every camera of a scene).
  function scenePoints(shot, withCamera) {
    const pts = [], sc = ctx.sceneDoc();
    for (const c of shot.cast) {
      const h = c.body?.height_m ?? 1.7;
      for (const k of c.keys) { pts.push([k.root.pos[0], k.root.pos[1], k.root.pos[2]], [k.root.pos[0], k.root.pos[1] + h, k.root.pos[2]]); }
    }
    for (const o of shot.objects || []) {
      pts.push(o.pos, [o.pos[0], o.pos[1] + o.size[1], o.pos[2]]);
      for (const k of o.keys || []) if (k.pos) pts.push(k.pos);   // where a block that moves goes
    }
    if (withCamera) for (const k of sc ? sc.cameras.flatMap((c) => c.keys) : shot.camera3d?.keys || []) pts.push(k.pos);
    return pts;
  }
  // The middle and half-size of the staged scene (without the camera); null when nothing is staged. Kept until the shot changes.
  let sceneBox;
  function stagedBox() {
    if (sceneBox !== undefined) return sceneBox;
    const shot = ctx.state.shot, pts = shot ? scenePoints(shot, false) : [];
    sceneBox = null;
    if (pts.length) {
      const lo = [0, 1, 2].map((i) => Math.min(...pts.map((p) => p[i]))), hi = [0, 1, 2].map((i) => Math.max(...pts.map((p) => p[i])));
      sceneBox = { center: [0, 1, 2].map((i) => (lo[i] + hi[i]) / 2), radius: Math.max(0.8, Math.hypot(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) / 2) };
    }
    return sceneBox;
  }
  // How far the middle of the scene is along the view; sets how fast panning and the wheel move in Fly.
  function focusDist() {
    const c = stagedBox()?.center;
    if (!c) return S.orbit.dist;
    return clamp(v3.dot(v3.sub(c, eyePos(S.orbit)), lookDir(S.orbit)), 1.5, 40);
  }
  // Fly speed grows with the size of the scene: a street takes longer to cross than a table.
  const flyScale = () => clamp((stagedBox()?.radius ?? 3) / 4, 0.5, 5);

  // Editor view helpers ---------------------------------------------------------------------------------
  // After flying, the target is just a point ahead: pick a better pivot before Orbit (or a preset) turns about it.
  function settle() {
    if (!S.flown) return;
    Object.assign(S.orbit, seat(S.orbit, stagedBox()?.center));
    S.flown = false;
  }

  // Frame the whole staged scene and the shot camera.
  function fitOrbit(quiet) {
    const shot = ctx.state.shot;
    if (!shot) return;
    const aspect = Math.max(0.6, size.w / Math.max(1, size.h));
    const fit = fitPoints(scenePoints(shot, true), EDITOR_FOV, aspect, 1.15);   // room for the camera's name tag too
    S.orbit.target = fit.target; S.orbit.dist = fit.dist; S.flown = false;
    if (quiet !== true) changed();
  }

  // Look at the camera being worked on (the staging camera, or the picked camera of the scene) from the side, with what it is aimed at.
  function frameCamera() {
    const shot = camShot();
    if (!shot) return;
    const cam = cameraAt(shot, ctx.state.frame);
    const off = [cam.pos[0] - cam.target[0], cam.pos[2] - cam.target[2]];
    const fit = fitPoints([cam.pos, cam.target, [cam.target[0], 0, cam.target[2]]], EDITOR_FOV, Math.max(0.6, size.w / Math.max(1, size.h)));
    S.orbit.target = fit.target;
    S.orbit.dist = Math.max(fit.dist, 3.5);
    S.orbit.az = (Math.atan2(off[0], off[1]) * 180) / Math.PI + 70;
    S.orbit.el = 18;
    S.flown = false;
    changed();
  }

  // Where the editor view is: its eye, and the point it looks at (in Orbit the pivot is what the person is looking at; after flying, the
  // depth of the staged scene).
  function editorView() {
    const r3 = (c) => +c.toFixed(3), eye = eyePos(S.orbit), dir = lookDir(S.orbit);
    const target = S.view === 'orbit' && !S.flown ? S.orbit.target : v3.add(eye, v3.mul(dir, focusDist()));
    return { pos: eye.map(r3), target: target.map(r3) };
  }

  // Make the camera being worked on look as the editor view does, as a camera key at this frame. The lens (and any dutch angle) stay; a key
  // that tracked or chased a character is freed, or the camera would still aim where that character is instead of where you look.
  function setCameraFromView() {
    const shot = camShot(), scene = ctx.sceneDoc();
    if (!shot) return;
    const name = scene ? SC.cameraOf(scene, ctx.activeCameraId())?.name : null;
    if (S.view === 'shot') {
      H.setView(S.nav);
      ctx.toast(`This is already ${name || 'the shot camera'}. Move to the angle you want, then press Set camera from view.`, 'info', 5000);
      return;
    }
    const f = ctx.state.frame;
    const had = (shot.camera3d?.keys || []).find((k) => k.f === f) || {};
    const patch = editorView();
    if (had.look_at) patch.look_at = false;
    if (had.follow) patch.follow = false;
    H.stopPlayback();
    act.setCamera(f, patch).then((saved) => {   // undefined when saving failed (the person has been told why)
      if (saved) ctx.toast(`${name ? `${name} keyed` : 'Camera key set'} at frame ${f}${scene ? ` (scene frame ${ctx.sceneNow()})` : ''}` + (had.look_at || had.follow ? ' (it no longer follows the character)' : ''), 'ok');
    });
  }

  // A new camera of the scene where the editor view is (looking through a camera: where that camera is). A shot that is not in a scene
  // is made one first, after asking.
  function addCameraFromView() {
    if (!ctx.state.shot) return;
    const cam = cameraAt(camShot(), ctx.state.frame);
    const view = S.view === 'shot' ? { pos: cam.pos.map((c) => +c.toFixed(3)), target: cam.target.map((c) => +c.toFixed(3)) } : editorView();
    H.stopPlayback();
    ctx.sceneOps.addCamera({ ...view, fov: cam.fov });
  }

  // Picking and pointer handling ---------------------------------------------------------------------
  function pick(x, y) {
    for (const j of hit.joints) if (Math.hypot(x - j.x, y - j.y) <= j.r) return { type: 'joint', name: j.name };
    const inBox = (b) => x >= b.x && x <= b.x + b.w && y >= b.y && y <= b.y + b.h;
    for (const t of hit.tags) if (inBox(t)) return { type: 'tag', id: t.id };
    for (const c of hit.cams) if (inBox(c)) return { type: 'cam', id: c.id };
    if (hit.ring && inPoly([x, y], hit.ring.poly)) return { type: 'ring' };
    for (let i = hit.bodies.length - 1; i >= 0; i--) {
      const b = hit.bodies[i];
      if (distToSegment(x, y, b.ax, b.ay, b.bx, b.by) <= b.r) return { type: 'body', id: b.id };
    }
    for (const c of hit.camBodies) if (inBox(c)) return { type: 'cam', id: c.id };
    for (let i = hit.blocks.length - 1; i >= 0; i--) if (inPoly([x, y], hit.blocks[i].poly)) return { type: 'block', id: hit.blocks[i].id };
    return null;
  }
  const local = (e) => { const r = canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  const toView = (V, x, y) => [(x - V.tx) / V.s, (y - V.ty) / V.s];
  // The floor point (meters, [x, z]) under a canvas pixel, or null above the horizon.
  const floorAtPixel = (x, y) => (lastView ? floorPoint(floorHit, lastView, ...toView(lastView, x, y)) : null);

  function selectCast(id) {
    ctx.select('castId', id);
    const m = ctx.state.shot?.cast.find((c) => c.id === id);
    if (m?.layer_id && ctx.state.selection.layerId !== m.layer_id) ctx.select('layerId', m.layer_id);
  }

  canvas.addEventListener('pointerdown', (e) => {
    if (!ctx.state.shot || !lastView) return;
    const [x, y] = local(e);
    // Fly: right-drag or Alt-drag looks around; a plain drag on empty space slides the view. Orbit: drag turns, Shift-drag or right-drag pans.
    const looking = S.view === 'fly' && (e.button === 2 || (e.button === 0 && e.altKey));
    const h = e.button === 0 && !looking ? pick(x, y) : null;
    const viewMode = looking ? 'look' : S.view === 'orbit' ? (e.button === 0 && !e.shiftKey ? 'orbit' : 'pan') : S.view === 'fly' ? 'pan' : null;
    drag = { x0: x, y0: y, x, y, moved: false, hit: h, mode: null, orbit0: { az: S.orbit.az, el: S.orbit.el } };
    if (h?.type === 'ring') {
      const m = selectedMember();
      const V = lastView, [vx, vy] = toView(V, x, y);
      const p0 = floorHit(V.cam, V.basis, vx, vy, V.W, V.H, 0);
      const root = evaluatePose(m.keys, ctx.state.frame).root;
      if (p0) { drag.mode = 'ring'; drag.grab = [root.pos[0] - p0[0], root.pos[2] - p0[2]]; drag.root = root; H.stopPlayback(); }
    } else if (h?.type === 'cam') drag.mode = viewMode || 'click';   // a click looks through it; a drag still moves the view
    else if (h && H.motion.tool && ['block', 'body'].includes(h.type)) drag.mode = viewMode || 'click';   // with a Motion tool a click on them is the tool's, a drag still moves the view
    else if (h) drag.mode = 'click';
    else drag.mode = viewMode;
    if (drag.mode) canvas.setPointerCapture(e.pointerId);
    canvas.focus({ preventScroll: true });
    e.preventDefault();
  });

  canvas.addEventListener('pointermove', (e) => {
    const [x, y] = local(e);
    if (!drag || !drag.mode) {
      const h = lastView ? pick(x, y) : null;
      const same = JSON.stringify(h) === JSON.stringify(S.hover);
      if (!same) { S.hover = h; schedule(); }
      if (H.motion.tool && lastView) H.motion.hover(h && h.type !== 'ring' ? null : floorAtPixel(x, y));   // where a click would land
      return;
    }
    const dx = x - drag.x, dy = y - drag.y;
    if (!drag.moved && Math.hypot(x - drag.x0, y - drag.y0) < 4) return;
    drag.moved = true; drag.x = x; drag.y = y;
    if (drag.mode === 'orbit') {
      const el0 = drag.orbit0.el;   // never forced back into the usual range at the first move (Fly can leave it)
      S.orbit.az = drag.orbit0.az - (x - drag.x0) * 0.45;
      S.orbit.el = clamp(el0 + (y - drag.y0) * 0.45, Math.min(-10, el0), Math.max(86, el0));
      schedule();
    } else if (drag.mode === 'pan') {
      if (S.view === 'fly') { slide(S.orbit, EDITOR_FOV, size.h, dx, dy, focusDist()); S.flown = true; } else panOrbit(S.orbit, EDITOR_FOV, size.h, dx, dy);
      schedule();
    } else if (drag.mode === 'look') {
      lookAround(S.orbit, dx * LOOK_DEG_PER_PX, -dy * LOOK_DEG_PER_PX); S.flown = true;
      schedule();
    } else if (drag.mode === 'ring') {
      const V = lastView, [vx, vy] = toView(V, x, y);
      const p = floorHit(V.cam, V.basis, vx, vy, V.W, V.H, 0);
      if (p) {
        const pos = [p[0] + drag.grab[0], drag.root.pos[1], p[2] + drag.grab[1]];
        H.preview(selectedMember().id, { root: { pos, yaw: drag.root.yaw } });
      }
    }
  });

  const endDrag = (e) => {
    if (!drag) return;
    const d = drag;
    drag = null;
    if (d.mode === 'ring' && d.moved && S.pv.cast) {
      const m = selectedMember(), { patch } = S.pv.cast;
      act.setPose(m.id, S.pv.cast.f, { root: { pos: patch.root.pos.map((c) => +c.toFixed(3)), yaw: patch.root.yaw } });
      H.endPreview();
    } else if (d.mode === 'ring') H.endPreview();
    if (!d.moved) {
      const h = d.hit;
      if (e.type === 'pointerup' && e.button === 0 && H.motion.tool && H.motion.click({ point: floorAtPixel(d.x0, d.y0), hit: h })) { changed(); return; }   // the active Motion tool took the click
      if (h?.type === 'joint') { S.joint = h.name; }
      else if (h?.type === 'tag' || h?.type === 'body') selectCast(h.id);
      else if (h?.type === 'block') S.object = h.id;
      else if (h?.type === 'cam') {
        // One camera: click to look through it. In a scene: click picks it, and clicking the picked one looks through it.
        if (ctx.sceneDoc() && ctx.activeCameraId() !== h.id) { ctx.selectCamera(h.id); changed(); return; }
        H.setView('shot'); return;
      } else if (!h && e.button === 0) { S.joint = null; S.object = null; }
      changed();
    }
    schedule();
  };
  canvas.addEventListener('pointerup', endDrag);
  canvas.addEventListener('pointercancel', endDrag);
  canvas.addEventListener('pointerleave', () => { if (!drag && S.hover) { S.hover = null; schedule(); } });
  canvas.addEventListener('contextmenu', (e) => e.preventDefault());
  canvas.addEventListener('dblclick', (e) => {
    if (H.motion.tool) { H.motion.doubleClick(); return; }   // (a path is finished; nothing is fitted)
    if (S.view !== 'shot' && !pick(...local(e))) fitOrbit();
  });
  canvas.addEventListener('wheel', (e) => {
    if (S.view === 'shot') return;
    e.preventDefault();
    if (S.view === 'fly') { dolly(S.orbit, wheelMeters(e, focusDist())); S.flown = true; }
    else {
      const k = e.deltaMode === 1 ? 16 : 1;
      S.orbit.dist = clamp(S.orbit.dist * Math.exp(e.deltaY * k * 0.0015), 0.8, 60);
    }
    schedule();
  }, { passive: false });
  stage.addEventListener('pointerenter', () => { pointerOver = true; });
  stage.addEventListener('pointerleave', () => { pointerOver = false; });

  // Fly: W A S D move, Q down, E up, Shift faster. The keys count only while the pointer is over the viewport and never while typing,
  // so they do not take shortcuts away from the other panels. The loop runs only while the camera is moving.
  const typing = (e) => {
    const t = e.target, tag = t?.tagName;
    if (!tag) return false;
    if (tag === 'TEXTAREA' || tag === 'SELECT' || t.isContentEditable) return true;
    return tag === 'INPUT' && !['range', 'checkbox', 'radio', 'button'].includes(t.type);
  };
  const modalOpen = () => (document.getElementById('modal-root')?.children.length || 0) > 0;
  const mine = () => !!ctx.state.shot && !!stage.offsetParent && pointerOver && !modalOpen();   // only while the pointer is over the viewport

  function flyTick(t) {
    flyRaf = 0;
    if (S.view !== 'fly' || !stage.offsetParent) { flyKeys.clear(); return; }
    const dt = Math.min(0.05, Math.max(0, (t - flyT) / 1000));
    flyT = t;
    if (!flyKeys.step(S.orbit, dt, flyScale())) return;
    S.flown = true;
    flyRaf = requestAnimationFrame(flyTick);
    if (raf) { cancelAnimationFrame(raf); raf = 0; }
    render();
  }
  const startFly = () => { if (!flyRaf) { flyT = performance.now(); flyRaf = requestAnimationFrame(flyTick); } };

  const onKey = (e, down) => {
    flyKeys.setFast(e.shiftKey);
    // An active Motion tool takes Esc (leave), Enter (finish the path) and Backspace (remove the last point), but not while typing, in a dialog or on a button.
    if (down && H.motion.tool && !!stage.offsetParent && !typing(e) && !modalOpen() && !(e.key === 'Enter' && ['BUTTON', 'A', 'SUMMARY'].includes(e.target?.tagName)) && H.motion.key(e)) { e.preventDefault(); e.stopPropagation(); return; }
    if (down && e.key === 'Escape' && S.view === 'shot' && !e.defaultPrevented && !typing(e) && mine()) { H.setView(S.nav); e.preventDefault(); return; }
    if (!isFlyKey(e.code)) return;
    if (!down) { flyKeys.release(e.code); return; }
    if (S.view !== 'fly' || e.ctrlKey || e.metaKey || e.altKey || typing(e) || !mine()) return;
    flyKeys.press(e.code); startFly();
    e.preventDefault(); e.stopPropagation();   // so no other shortcut sees it (Review uses A to approve and R to reject)
  };
  document.addEventListener('keydown', (e) => onKey(e, true), true);
  document.addEventListener('keyup', (e) => onKey(e, false), true);
  window.addEventListener('blur', () => flyKeys.clear());

  // Shared state events ------------------------------------------------------------------------------
  ctx.on('frame', schedule);
  ctx.on('select', ({ kind } = {}) => {
    const s = ctx.state.shot;
    if (s && !s.cast.some((c) => c.id === ctx.state.selection.castId) && s.cast.length) { ctx.state.selection.castId = s.cast[0].id; }
    if (kind === 'cameraId') { hudKey = ''; toolbar.sync(); }   // another camera is being worked on: the labels and the camera section follow
    if (kind === 'objectId' && ctx.state.selection.objectId !== pickedObject) { pickedObject = ctx.state.selection.objectId; toolbar.sync(); }   // picked on the timeline
    schedule();
  });
  ctx.on('scene', () => { sceneBox = undefined; pathCache.clear(); hudKey = ''; toolbar.sync(); schedule(); });
  ctx.on('overview', () => { toolbar.sync(); schedule(); });   // (the studio's setting animatic_look may have changed)
  lookChoice.on(() => { toolbar.sync(); schedule(); });   // (the Composite's Lit and Plain are this choice too)
  ctx.on('tab', (e) => {
    if (e.area !== 'center') return;
    if (e.tab === 'rig') requestAnimationFrame(() => { resize(); changed(); });
    else flyKeys.clear();
  });
  ctx.on('shot', (shot) => {
    sceneBox = undefined; pathCache.clear();
    if (shot?.id !== shotId) {
      // Another shot of the scene we are in is the same set and action, so the view, the picked joint and block stay (playing the whole
      // scene crosses shots all the time).
      const sameScene = !!shot?.scene && shot.scene.id === sceneId;
      shotId = shot?.id || null; sceneId = shot?.scene?.id || null;
      S.pv = { cast: null, cam: null };
      if (!sameScene) { S.joint = null; S.object = null; needsFit = true; }
      hudKey = '';
    } else if (shot && !shot.cast.some((c) => c.id === ctx.state.selection.castId) && shot.cast.length) ctx.state.selection.castId = shot.cast[0].id;
    toolbar.sync();
    if (S.object && !(shot?.objects || []).some((o) => o.id === S.object)) S.object = null;
    schedule();
  });
  new ResizeObserver(() => {
    resize();
    // On a narrow pane the inspector starts collapsed (unless the person has chosen otherwise).
    if (!narrowChecked && root.offsetWidth > 0) {
      narrowChecked = true;
      if (root.offsetWidth < 760 && store.get('inspector', null) === null) { S.inspector = false; applyLayout(); toolbar.sync(); }
    }
    schedule();
  }).observe(stage);
  window.addEventListener('resize', schedule);
  matchMedia('(prefers-color-scheme: dark)').addEventListener?.('change', () => { themeCache = null; schedule(); });
  new MutationObserver(() => { themeCache = null; schedule(); }).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

  // Development shortcuts (the Motion tools: tool=walk|turn|sit|jump, pts=x:z;x:z, face=x:z, land=x:z, seat=floor|<block number>, style, pace, height): #rig opens this tab; #rig,orbit,f=36,joint=r_elbow,az=40,el=20,hideinspector. Also fly, look (through
  // the camera), guides and tx, ty, tz (the editor camera's target), cam=<n> (pick the nth camera of the scene). The studio's own
  // #shot=…&f=… can follow: #rig,fly&shot=sht_1&f=12.
  let devOpts = null;
  const applyDev = () => {
    const o = devOpts, shot = ctx.state.shot;
    if (!o || !shot) return;
    devOpts = null;
    for (const v of ['orbit', 'fly']) if (v in o) { S.view = S.nav = v; store.set('view', v); store.set('nav', v); }
    if ('shotview' in o || 'look' in o) { S.view = 'shot'; store.set('view', 'shot'); }
    if ('guides' in o) { S.guides = true; store.set('guides', true); }
    if (o.lit) lookChoice.set(o.lit);   // lit=lit|plain|auto
    if (o.az) S.orbit.az = +o.az;
    if (o.el) S.orbit.el = +o.el;
    if (o.dist) S.orbit.dist = +o.dist;
    if (o.tx != null || o.ty != null || o.tz != null) S.orbit.target = [+(o.tx ?? S.orbit.target[0]), +(o.ty ?? S.orbit.target[1]), +(o.tz ?? S.orbit.target[2])];
    if (o.dist || o.tx != null || o.ty != null || o.tz != null) needsFit = false;   // a view given in the address is kept, not fitted over
    if (o.f) ctx.setFrame(+o.f);
    if (o.cast) selectCast(shot.cast[+o.cast]?.id);
    if (o.cam != null && ctx.sceneDoc()) ctx.selectCamera(ctx.sceneDoc().cameras[+o.cam]?.id || null);   // the nth camera of the scene
    if (o.joint) S.joint = o.joint;
    if (o.obj != null) S.object = shot.objects[+o.obj]?.id || null;
    if ('hideinspector' in o) { S.inspector = false; applyLayout(); }
    if ('showinspector' in o) { S.inspector = true; applyLayout(); }
    if ('noonion' in o) S.onion.on = false;
    if (o.tool) H.motion.dev(o);   // tool=walk&pts=1:-1;3:1&style=tired …
    changed();
  };
  const dev = () => {
    // (the workspaces module may already have written the hash back in its own encoding: rig%2Corbit…, so it is decoded first)
    let hash = location.hash.slice(1);
    try { hash = decodeURIComponent(hash); } catch { /* not encoded */ }
    const parts = hash.split(/[,&]/);
    if (parts[0] !== 'rig') return;
    devOpts = Object.fromEntries(parts.slice(1).map((p) => p.split('=')));
    ctx.showTab('center', 'rig');
    applyDev();
  };
  ctx.on('shot', applyDev);
  window.addEventListener('hashchange', dev);
  dev();
  toolbar.sync();
  schedule();
}
