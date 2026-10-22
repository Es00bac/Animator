// Rig & staging tab: a canvas viewport on the 3D mannequin rig, with a side inspector.
// Two views of the same scene: "Shot camera" (through the staging camera, letterboxed to the pose
// guide frame) and "Orbit" (a free camera). Math and mannequin drawing come from rig3d.js.
import { el } from './ui.js';
import { cameraAt, cameraBasis, drawMannequins, evaluatePose, loadRig, project, rigDef, solve } from './rig3d.js';
import { createActions } from './viewport-actions.js';
import { JOINT_LABEL, keyState, makeKey, onionFrames, upsertKey } from './viewport-data.js';
import { showGuide } from './viewport-guide.js';
import { mountInspector } from './viewport-inspector.js';
import { clamp, distToSegment, fitPoints, floorHit, inPoly, orbitCamera, panOrbit } from './viewport-math.js';
import { blockOccluders, dotColor, drawAxes, drawBlock, drawBlocks, drawCameraPath, drawFloor, drawFloorTone, drawFrustum, drawHalo, drawMotionPath, drawShadow, hexRgb, jointPoints, sortBlocks } from './viewport-scene.js';
import { buildToolbar } from './viewport-toolbar.js';
import { store } from './viewport-ui.js';

const ORBIT_FOV = 40;
const PRESETS = { orbit34: [32, 16], front: [0, 3], side: [90, 3], top: [0, 84] };

export async function mount(container, ctx) {
  const root = el('div', { class: 'rg-root' });
  container.replaceChildren(root);
  let rig;
  try { rig = await loadRig(ctx.api); } catch (e) {
    root.append(el('div', { class: 'empty error' }, `Could not load the rig: ${e.message}`));
    return;
  }

  const S = {
    view: store.get('view', 'shot'), orbit: { target: [0, 0.9, 0], dist: 7, az: 32, el: 16 },
    onion: store.get('onion', { on: true, mode: 'keys', n: 3 }),
    joints: store.get('joints', true), paths: store.get('paths', true), inspector: store.get('inspector', true),
    joint: null, object: null, hover: null,
    pv: { cast: null, cam: null },   // local previews while a slider or the floor ring is being dragged
  };
  const act = createActions(ctx);
  const canvas = el('canvas', { class: 'rg-canvas', tabindex: '0', 'aria-label': '3D rig viewport' });
  const hudTop = el('div', { class: 'rg-hud rg-hud-top' });
  const hudHelp = el('div', { class: 'rg-hud rg-hud-help' });
  const stage = el('div', { class: 'rg-stage' }, canvas, hudTop, hudHelp);
  const inspEl = el('aside', { class: 'rg-inspector' });
  let size = { w: 0, h: 0, dpr: 1 };
  let hit = { joints: [], tags: [], ring: null, bodies: [], blocks: [] };
  let lastView = null, drag = null, raf = 0, shotId = null, needsFit = false, hudKey = '', narrowChecked = false;
  const g = canvas.getContext('2d');

  // Host interface for the inspector and toolbar ---------------------------------------------------
  const H = {
    ctx, act,
    get shot() { return ctx.state.shot; },
    get frame() { return ctx.state.frame; },
    get member() { return selectedMember(); },
    get view() { return S.view; },
    get joint() { return S.joint; },
    get object() { return S.object; },
    setView(v) { S.view = v; store.set('view', v); changed(); },
    selectJoint(n) { S.joint = n; changed(); },
    selectObject(id) { S.object = id; changed(); },
    stopPlayback() { if (ctx.state.playing) { ctx.state.playing = false; ctx.emit('playing', false); } },
    preview(castId, patch) { S.pv.cast = { castId, f: ctx.state.frame, patch }; schedule(); },
    previewCamera(c) { S.pv.cam = { f: ctx.state.frame, ...c }; schedule(); },
    endPreview() { S.pv = { cast: null, cam: null }; schedule(); },
    orbitCam: () => orbitCamera(S.orbit, ORBIT_FOV),
    effectiveCamera: () => cameraAt(effectiveShot(), ctx.state.frame),
    jointWorld: (member, joint) => solve(rigDef(), evaluatePose(member.keys, ctx.state.frame), member.body)[joint].pos,
    orbitPreset(k) { [S.orbit.az, S.orbit.el] = PRESETS[k]; changed(); },
    fitOrbit: () => fitOrbit(), frameCamera,
    setOnion(p) { Object.assign(S.onion, p); store.set('onion', S.onion); changed(); },
    toggle(k) { S[k] = !S[k]; store.set(k, S[k]); changed(); },
    toggleInspector() { S.inspector = !S.inspector; store.set('inspector', S.inspector); applyLayout(); if (S.inspector) inspector.update(); changed(); },
    showGuide: () => showGuide(ctx, S, selectedMember()),
  };
  ctx.rigViewport = { state: S, canvas, hits: () => hit, host: H };   // handy for debugging in the console
  const toolbar = buildToolbar(S, H);
  const inspector = mountInspector(inspEl, H);
  root.append(toolbar.el, el('div', { class: 'rg-body' }, stage, inspEl));
  const applyLayout = () => root.classList.toggle('rg-no-inspector', !S.inspector);
  applyLayout();

  function selectedMember() {
    const s = ctx.state.shot;
    return s?.cast.find((c) => c.id === ctx.state.selection.castId) || null;
  }

  // The shot as the person currently sees it: stored data plus any in-progress drag preview.
  function effectiveShot() {
    const shot = ctx.state.shot;
    if (!shot) return shot;
    let out = shot;
    const { cast, cam } = S.pv;
    if (cast) out = { ...out, cast: out.cast.map((c) => (c.id === cast.castId ? { ...c, keys: upsertKey(c.keys, makeKey(c, cast.f, cast.patch)) } : c)) };
    if (cam) {
      const cur = cameraAt(shot, cam.f);
      const ex = shot.camera3d.keys.find((k) => k.f === cam.f);
      out = { ...out, camera3d: { keys: upsertKey(shot.camera3d.keys, { ...cur, ...cam, ease: ex?.ease || 'ease_in_out' }) } };
    }
    return out;
  }

  // Theme --------------------------------------------------------------------------------------------
  let themeCache = null, themeAt = 0;
  function theme() {
    const now = performance.now();
    if (themeCache && now - themeAt < 500) return themeCache;
    const cs = getComputedStyle(canvas);
    const v = (n, d) => cs.getPropertyValue(n).trim() || d;
    const accent = v('--accent', '#4f5bd5');
    themeCache = {
      paper: v('--vp-paper', '#f2f1ee'), orbitBg: v('--vp-orbit-bg', '#e6e4de'),
      floorNear: hexRgb(v('--vp-floor-near', '#f0eee9')), floorFar: hexRgb(v('--vp-floor-far', '#dcdad3')),
      gridMinor: v('--vp-grid', 'rgba(0,0,0,.09)'), gridMajor: v('--vp-grid-major', 'rgba(0,0,0,.17)'),
      text: v('--text', '#1d1d1f'), muted: v('--muted', '#6b6a66'), panel: v('--panel', '#fff'), line: v('--line-2', '#d0cdc5'),
      accent, accentRgb: hexRgb(accent), dark: v('--vp-dark', '0') === '1', font: cs.fontFamily || 'system-ui, sans-serif',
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

  function makeView(shot, f) {
    const { w, h } = size;
    if (S.view === 'orbit') {
      const cam = orbitCamera(S.orbit, ORBIT_FOV);
      return { kind: 'orbit', cam, basis: cameraBasis(cam), W: w, H: h, tx: 0, ty: 0, s: 1, w, h };
    }
    const [GW, GH] = frameSize();
    const pad = 20, cap = 22;
    const s = Math.max(0.05, Math.min((w - pad * 2) / GW, (h - pad * 2 - cap) / GH));
    const cam = cameraAt(shot, f);
    return { kind: 'shot', cam, basis: cameraBasis(cam), W: GW, H: GH, tx: (w - GW * s) / 2, ty: (h - cap - GH * s) / 2 + 4, s, w, h };
  }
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
    const shot = effectiveShot();
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (!shot) { drawEmpty(T, 'No shot open', 'Create a project and a shot from the top bar, then cast a character to pose it here.'); hudTop.textContent = ''; hudKey = ''; if (S.inspector) inspector.update(); return; }
    if (needsFit) { needsFit = false; fitOrbit(true); }
    const f = ctx.state.frame;
    const sel = shot.cast.find((c) => c.id === ctx.state.selection.castId) || null;
    const V = makeView(shot, f);
    lastView = V;
    g.fillStyle = V.kind === 'shot' ? T.paper : T.orbitBg;
    g.fillRect(0, 0, w, h);

    g.save();
    g.setTransform(dpr * V.s, 0, 0, dpr * V.s, dpr * V.tx, dpr * V.ty);
    const world = drawWorld(V, T, shot, sel, f);
    g.restore();
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (V.kind === 'shot') { drawFrameMask(V, T); drawCutout(V, world, sel); }
    if (!shot.cast.length && !(shot.objects || []).length) drawHint(V, T);
    drawOverlays(V, T, shot, sel, f, world);
    updateHud(shot, sel, f);
    if (S.inspector) inspector.update();
    canvas.style.cursor = drag ? (drag.mode === 'orbit' || drag.mode === 'pan' ? 'grabbing' : 'default') : S.hover ? 'pointer' : V.kind === 'orbit' ? 'grab' : 'default';
  }

  function drawEmpty(T, title, sub) {
    g.fillStyle = T.orbitBg; g.fillRect(0, 0, size.w, size.h);
    g.fillStyle = T.text; g.font = `600 15px ${T.font}`; g.textAlign = 'center'; g.fillText(title, size.w / 2, size.h / 2 - 6);
    g.fillStyle = T.muted; g.font = `13px ${T.font}`; g.fillText(sub, size.w / 2, size.h / 2 + 16);
  }

  // A friendly nudge on an empty set.
  function drawHint(V, T) {
    const cx = V.kind === 'shot' ? V.tx + (V.W * V.s) / 2 : size.w / 2, cy = V.kind === 'shot' ? V.ty + (V.H * V.s) * 0.42 : size.h * 0.4;
    g.save(); g.textAlign = 'center'; g.fillStyle = V.kind === 'shot' ? 'rgba(40,40,48,.62)' : T.muted;
    g.font = `600 15px ${T.font}`; g.fillText('Nothing staged yet', cx, cy);
    g.font = `13px ${T.font}`; g.fillText('Cast a character from the Library, then pose it here.', cx, cy + 22);
    g.restore();
  }

  function drawWorld(V, T, shot, sel, f) {
    const px = 1 / V.s;
    const isShot = V.kind === 'shot';
    const dark = !isShot && T.dark;
    // Floor: tone toward the horizon, then the 0.5 m grid (the same look as the pose guide).
    const area = { x0: -V.tx / V.s - 4, x1: (size.w - V.tx) / V.s + 4, y0: -V.ty / V.s - 4, y1: (size.h - V.ty) / V.s + 4 };
    drawFloorTone(g, V, { ...area, near: isShot ? [242, 241, 238] : T.floorNear, far: isShot ? [228, 227, 223] : T.floorFar });
    drawFloor(g, V, { extent: isShot ? 12 : 10, px, fade: isShot ? 34 : 40, rgb: dark ? [255, 255, 255] : [0, 0, 0], aMinor: dark ? 0.08 : 0.1, aMajor: dark ? 0.16 : 0.2, axes: !isShot, axisX: 'rgba(217,72,59,.7)', axisZ: 'rgba(59,123,217,.7)' });
    // Things lying on the floor first (shadows, the walked path), so blocks can stand over them.
    for (const c of shot.cast) drawShadow(g, V, rig, c, evaluatePose(c.keys, f), { shadow: 'rgba(0,0,0,.15)' });
    if (S.paths && sel) drawMotionPath(g, V, sel, shot, { px, color: alpha(T, 0.8) });
    if (S.paths && !isShot) drawCameraPath(g, V, shot, { px, color: alpha(T, 0.75) });
    // Blocks next; a block that hides part of a figure is painted again at the right moment while the figure is drawn.
    const ordered = sortBlocks(V, shot.objects || []);
    const bo = { px, accent: T.accent, selectedId: S.object };
    const blocks = drawBlocks(g, V, ordered, bo);
    const occlude = blockOccluders(V, ordered, (gg, ob) => drawBlock(gg, V, ob, bo), 3 * px);
    if (sel) drawHalo(g, V, rig, sel, evaluatePose(sel.keys, f), { color: 'rgba(255,196,0,.5)', grow: 9 * px });
    const ghosts = S.onion.on && sel ? onionFrames(sel, f, S.onion.mode, S.onion.n, shot.duration) : [];
    const edge = Math.max(1, 1.1 * px);
    for (const o of ghosts) drawMannequins(g, rig, shot, o.f, [sel.id], V.W, V.H, { camera: V.cam, ghost: true, alpha: 0.3, outline: edge, interleave: occlude });
    const drawn = drawMannequins(g, rig, shot, f, null, V.W, V.H, { camera: V.cam, outline: edge, interleave: occlude });
    let camPoint = null;
    if (!isShot) {
      const stag = cameraAt(shot, f);
      camPoint = drawFrustum(g, V, stag, frameSize()[0] / frameSize()[1], { px, color: T.accent, fill: alpha(T, 0.07), depth: clamp(S.orbit.dist * 0.13, 0.5, 2.2) });
    }
    return { blocks, drawn, ghosts, camPoint };
  }

  // Dim everything outside the pose guide frame and outline it.
  function drawFrameMask(V, T) {
    const x = V.tx, y = V.ty, fw = V.W * V.s, fh = V.H * V.s;
    g.save();
    g.beginPath(); g.rect(0, 0, size.w, size.h); g.rect(x, y, fw, fh);
    g.fillStyle = 'rgba(24,25,30,.5)'; g.fill('evenodd');
    g.strokeStyle = 'rgba(30,30,40,.7)'; g.lineWidth = 1; g.strokeRect(x - 0.5, y - 0.5, fw + 1, fh + 1);
    g.fillStyle = 'rgba(255,255,255,.78)'; g.font = `11px ${T.font}`; g.textAlign = 'left';
    g.fillText(`Shot frame · ${V.W} × ${V.H} · what the audience sees`, x, y + fh + 15);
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

  function pill(text, x, y, { bg, fg, border, font = 11, align = 'center', pad = 6 }) {
    g.save();
    g.font = `600 ${font}px system-ui, sans-serif`;
    const tw = g.measureText(text).width, bw = tw + pad * 2, bh = font + 7;
    const bx = align === 'center' ? x - bw / 2 : align === 'left' ? x : x - bw;
    g.beginPath(); g.roundRect(bx, y - bh / 2, bw, bh, bh / 2);
    g.fillStyle = bg; g.fill();
    if (border) { g.strokeStyle = border; g.lineWidth = 1.5; g.stroke(); }
    g.fillStyle = fg; g.textAlign = 'center'; g.textBaseline = 'middle';
    g.fillText(text, bx + bw / 2, y + 0.5);
    g.restore();
    return { x: bx, y: y - bh / 2, w: bw, h: bh };
  }

  function drawOverlays(V, T, shot, sel, f, world) {
    hit = { joints: [], tags: [], ring: null, bodies: [], blocks: [] };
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
    if (S.joints) {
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
    if (V.kind === 'orbit') {
      drawAxes(g, 46, size.h - 52, V.basis, { axisX: '#d9483b', axisZ: '#3b7bd9' });
      if (world.camPoint) { const [x, y] = toCanvas(V, world.camPoint); pill('Staging camera', x, y - 14, { bg: alpha(T, 0.9), fg: '#fff', font: 10 }); }
    }
  }

  function updateHud(shot, sel, f) {
    const fps = shot.fps || 24;
    let line2 = '';
    if (sel) {
      const ks = keyState(sel, f);
      line2 = ks.key ? `${sel.name} · pose key at frame ${f}` : `${sel.name} · in between${ks.prev && ks.next ? ` (frames ${ks.prev.f} → ${ks.next.f})` : ''}`;
    }
    const mode = S.view === 'shot' ? 'Shot camera — through the staging camera' : 'Orbit — free view';
    const text = `${mode}  ·  frame ${f}  ·  ${(f / fps).toFixed(2)} s`;
    if (`${text}|${line2}` === hudKey) return;
    hudKey = `${text}|${line2}`;
    hudTop.replaceChildren(...[el('div', {}, text), line2 ? el('div', { class: 'rg-hud-sub' }, line2) : null].filter(Boolean));
    hudHelp.hidden = S.view !== 'orbit';
    hudHelp.textContent = 'Drag to turn · shift-drag or right-drag to pan · wheel to zoom · double-click empty space to fit';
  }

  // Orbit helpers ------------------------------------------------------------------------------------
  function fitOrbit(quiet) {
    const shot = ctx.state.shot;
    if (!shot) return;
    const pts = [];
    for (const c of shot.cast) {
      const h = c.body?.height_m ?? 1.7;
      for (const k of c.keys) { pts.push([k.root.pos[0], k.root.pos[1], k.root.pos[2]], [k.root.pos[0], k.root.pos[1] + h, k.root.pos[2]]); }
    }
    for (const o of shot.objects || []) pts.push(o.pos, [o.pos[0], o.pos[1] + o.size[1], o.pos[2]]);
    const aspect = Math.max(0.6, size.w / Math.max(1, size.h));
    const fit = fitPoints(pts, ORBIT_FOV, aspect);
    S.orbit.target = fit.target; S.orbit.dist = fit.dist;
    if (quiet !== true) changed();
  }

  // Look at the staging camera from the side, with what it is aimed at.
  function frameCamera() {
    const shot = effectiveShot();
    if (!shot) return;
    const cam = cameraAt(shot, ctx.state.frame);
    const off = [cam.pos[0] - cam.target[0], cam.pos[2] - cam.target[2]];
    const fit = fitPoints([cam.pos, cam.target, [cam.target[0], 0, cam.target[2]]], ORBIT_FOV, Math.max(0.6, size.w / Math.max(1, size.h)));
    S.orbit.target = fit.target;
    S.orbit.dist = Math.max(fit.dist, 3.5);
    S.orbit.az = (Math.atan2(off[0], off[1]) * 180) / Math.PI + 70;
    S.orbit.el = 18;
    changed();
  }

  // Picking and pointer handling ---------------------------------------------------------------------
  function pick(x, y) {
    for (const j of hit.joints) if (Math.hypot(x - j.x, y - j.y) <= j.r) return { type: 'joint', name: j.name };
    for (const t of hit.tags) if (x >= t.x && x <= t.x + t.w && y >= t.y && y <= t.y + t.h) return { type: 'tag', id: t.id };
    if (hit.ring && inPoly([x, y], hit.ring.poly)) return { type: 'ring' };
    for (let i = hit.bodies.length - 1; i >= 0; i--) {
      const b = hit.bodies[i];
      if (distToSegment(x, y, b.ax, b.ay, b.bx, b.by) <= b.r) return { type: 'body', id: b.id };
    }
    for (let i = hit.blocks.length - 1; i >= 0; i--) if (inPoly([x, y], hit.blocks[i].poly)) return { type: 'block', id: hit.blocks[i].id };
    return null;
  }
  const local = (e) => { const r = canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  const toView = (V, x, y) => [(x - V.tx) / V.s, (y - V.ty) / V.s];

  function selectCast(id) {
    ctx.select('castId', id);
    const m = ctx.state.shot?.cast.find((c) => c.id === id);
    if (m?.layer_id && ctx.state.selection.layerId !== m.layer_id) ctx.select('layerId', m.layer_id);
  }

  canvas.addEventListener('pointerdown', (e) => {
    if (!ctx.state.shot || !lastView) return;
    const [x, y] = local(e);
    const h = e.button === 0 ? pick(x, y) : null;
    drag = { x0: x, y0: y, x, y, moved: false, hit: h, mode: null, orbit0: { az: S.orbit.az, el: S.orbit.el } };
    if (h?.type === 'ring') {
      const m = selectedMember();
      const V = lastView, [vx, vy] = toView(V, x, y);
      const p0 = floorHit(V.cam, V.basis, vx, vy, V.W, V.H, 0);
      const root = evaluatePose(m.keys, ctx.state.frame).root;
      if (p0) { drag.mode = 'ring'; drag.grab = [root.pos[0] - p0[0], root.pos[2] - p0[2]]; drag.root = root; H.stopPlayback(); }
    } else if (h) drag.mode = 'click';
    else if (S.view === 'orbit') drag.mode = e.button === 0 && !e.shiftKey ? 'orbit' : 'pan';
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
      return;
    }
    const dx = x - drag.x, dy = y - drag.y;
    if (!drag.moved && Math.hypot(x - drag.x0, y - drag.y0) < 4) return;
    drag.moved = true; drag.x = x; drag.y = y;
    if (drag.mode === 'orbit') {
      S.orbit.az = drag.orbit0.az - (x - drag.x0) * 0.45;
      S.orbit.el = clamp(drag.orbit0.el + (y - drag.y0) * 0.45, -10, 86);
      schedule();
    } else if (drag.mode === 'pan') { panOrbit(S.orbit, ORBIT_FOV, size.h, dx, dy); schedule(); }
    else if (drag.mode === 'ring') {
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
      if (h?.type === 'joint') { S.joint = h.name; }
      else if (h?.type === 'tag' || h?.type === 'body') selectCast(h.id);
      else if (h?.type === 'block') S.object = h.id;
      else if (!h && e.button === 0) { S.joint = null; S.object = null; }
      changed();
    }
    schedule();
  };
  canvas.addEventListener('pointerup', endDrag);
  canvas.addEventListener('pointercancel', endDrag);
  canvas.addEventListener('pointerleave', () => { if (!drag && S.hover) { S.hover = null; schedule(); } });
  canvas.addEventListener('contextmenu', (e) => e.preventDefault());
  canvas.addEventListener('dblclick', (e) => { if (S.view === 'orbit' && !pick(...local(e))) fitOrbit(); });
  canvas.addEventListener('wheel', (e) => {
    if (S.view !== 'orbit') return;
    e.preventDefault();
    const k = e.deltaMode === 1 ? 16 : 1;
    S.orbit.dist = clamp(S.orbit.dist * Math.exp(e.deltaY * k * 0.0015), 0.8, 60);
    schedule();
  }, { passive: false });

  // Shared state events ------------------------------------------------------------------------------
  ctx.on('frame', schedule);
  ctx.on('select', () => {
    const s = ctx.state.shot;
    if (s && !s.cast.some((c) => c.id === ctx.state.selection.castId) && s.cast.length) { ctx.state.selection.castId = s.cast[0].id; }
    schedule();
  });
  ctx.on('overview', schedule);
  ctx.on('tab', (e) => { if (e.area === 'center' && e.tab === 'rig') requestAnimationFrame(() => { resize(); changed(); }); });
  ctx.on('shot', (shot) => {
    if (shot?.id !== shotId) {
      shotId = shot?.id || null;
      S.joint = null; S.object = null; S.pv = { cast: null, cam: null };
      needsFit = true; hudKey = '';
    } else if (shot && !shot.cast.some((c) => c.id === ctx.state.selection.castId) && shot.cast.length) ctx.state.selection.castId = shot.cast[0].id;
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

  // Development shortcuts: #rig opens this tab; #rig,orbit,f=36,joint=r_elbow,az=40,el=20,hideinspector.
  let devOpts = null;
  const applyDev = () => {
    const o = devOpts, shot = ctx.state.shot;
    if (!o || !shot) return;
    devOpts = null;
    if ('orbit' in o) { S.view = 'orbit'; store.set('view', 'orbit'); }
    if ('shotview' in o) { S.view = 'shot'; store.set('view', 'shot'); }
    if (o.az) S.orbit.az = +o.az;
    if (o.el) S.orbit.el = +o.el;
    if (o.dist) S.orbit.dist = +o.dist;
    if (o.f) ctx.setFrame(+o.f);
    if (o.cast) selectCast(shot.cast[+o.cast]?.id);
    if (o.joint) S.joint = o.joint;
    if (o.obj != null) S.object = shot.objects[+o.obj]?.id || null;
    if ('hideinspector' in o) { S.inspector = false; applyLayout(); }
    if ('showinspector' in o) { S.inspector = true; applyLayout(); }
    if ('noonion' in o) S.onion.on = false;
    changed();
  };
  const dev = () => {
    const parts = location.hash.slice(1).split(/[,&]/);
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
