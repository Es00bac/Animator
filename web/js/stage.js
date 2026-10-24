// "Composite" tab: live preview of the current shot (browser compositor), annotation tool and overlays.
// Playback is driven by ctx (app.js tick emits 'frame'); this module only draws what it is told to.
// Direct manipulation lives in two modules: stage-layers.js (the layers palette) and stage-gizmo.js (click a layer on the picture to
// select it; move, scale, rotate and skew the selected one, keyed at the playhead on release).
import { el } from './ui.js';
import { createCompositor, GEN_SIZE } from './compositor.js';
import { loadRig } from './rig3d.js';
import { createNotes } from './stage-notes.js';
import { createGizmo } from './stage-gizmo.js';
import { createPalette } from './stage-layers.js';
import { onLockChange } from './layer-lock.js';
import * as SC from './scene-cams.js';
import { applyDraft } from './titles.js';
import { MOUTH_NAME, mouthAt } from './sound-math.js';
import { createReview } from './stage-review.js';
import { createLive } from './stage-live.js';
import { chooseLook, litNow, lookChoice } from './lit-view.js';

const PAD = 18;
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const pad2 = (n) => String(n).padStart(2, '0');
const store = {
  get(k, d) { try { const v = localStorage.getItem(`animator.stage.${k}`); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(`animator.stage.${k}`, JSON.stringify(v)); } catch { /* storage unavailable */ } },
};

export function timecode(f, fps) {
  const s = Math.floor(f / fps);
  return `${pad2(Math.floor(s / 60))}:${pad2(s % 60)}:${pad2(f % fps)}`;
}

// How each layer's picture is sourced: [chip style, label, tooltip].
const SOURCE_LABEL = {
  drawing: (l) => (l.candidate ? ['review', `in review f${l.frame}${l.carried ? ' · carried' : ''}`, `A drawing waiting for your approval, shown where it will sit once approved (from frame ${l.frame}).`]
    : ['ok', `drawing f${l.frame}${l.carried ? ' · carried' : ''}`, l.carried
      ? `Approved drawing from frame ${l.frame}, carried along with the rig until the next one.` : `Approved drawing from frame ${l.frame}, held until the next one.`]),
  image: () => ['ok', 'image', 'An approved or uploaded picture.'],
  mapped: () => ['ok', 'mapped plate', 'A picture pinned in the 3D world, re-projected through the staging camera on every frame.'],
  offview: () => ['muted', 'out of view', 'A camera-mapped plate the staging camera is not looking at on this frame.'],
  holdout: () => ['ok', 'holdout', 'Another layer\'s picture, shown only where the chosen layout blocks are, so set pieces painted in it stand in front of the characters.'],
  holdoutoff: () => ['muted', 'out of view', 'None of this holdout\'s layout blocks (or none of the picture it shows) is in view on this frame.'],
  shapes: () => ['ok', 'shapes', 'Vector shapes and effects drawn live.'],
  standin: (l) => (l.lit ? ['standin', 'lit mannequin stand-in', 'No approved drawing yet, so the posed mannequin shows where the character will be, lit by the shot’s lights in its palette. Final mode leaves it out.']
    : ['standin', 'mannequin stand-in', 'No approved drawing yet, so the posed mannequin shows where the character will be. Final mode leaves it out.']),
  layout: (l) => (l.lit ? ['standin', 'lit layout stand-in', 'No painted background yet, so the 3D scene stands in, lit: the shot’s look and lights, the blocks’ colors. Final mode leaves it out.']
    : ['standin', 'layout stand-in', 'No painted background yet, so the layout guide stands in. Final mode leaves it out.']),
  grid: () => ['standin', 'grid stand-in', 'No painted background yet, so a simple floor grid stands in. Final mode leaves it out.'],
  loading: () => ['muted', 'loading…', 'The picture is still loading.'],
  missing: () => ['bad', 'image missing', 'The picture file could not be loaded.'],
};

export async function mount(container, ctx) {
  const comp = createCompositor();
  let rig = null;
  // The rig overlay is remembered per mode: on in Animatic, off in Final unless the person turned it on there.
  const S = {
    mode: store.get('mode', 'animatic'), onion: store.get('onion', false), safe: store.get('safe', false), outline: store.get('outline', false),
    rigAnimatic: store.get('rigAnimatic', true), rigFinal: store.get('rigFinal', false), rigOpacity: clamp(Number(store.get('rigOpacity', 0.6)) || 0.6, 0.35, 1), tool: 'view',
    transform: store.get('transform', true) !== false,
  };
  const rigOn = () => (S.mode === 'final' ? S.rigFinal : S.rigAnimatic);
  const V = { fit: true, scale: 1, dx: 0, dy: 0 };
  let frame = { x: 0, y: 0, w: 0, h: 0, W: 1920, H: 1080 };
  let raf = 0, hudSig = '', lastShotId = null, lastRep = null;

  // ---- DOM -------------------------------------------------------------------------------------------
  const btn = (label, title, onclick, cls = '') => el('button', { type: 'button', class: `stg-btn ${cls}`, title, onclick }, label);
  const modeBtns = {
    animatic: btn('Animatic', 'Animatic: unfinished pieces show stand-ins (layout guide, mannequin) so you can judge timing and camera.', () => setMode('animatic')),
    final: btn('Final', 'Final: only approved art, exactly what an export will contain. (Drawings waiting for review still show here, outlined, while “In review” is on: an export never has them.)', () => setMode('final')),
  };
  // Lit or Plain: the 3D stand-ins in color and light (the shot's look, lights and palettes), or the grey guide. Remembered for both 3D views (lit-view.js).
  const litBtns = {
    lit: btn('Lit', 'Lit: the layout and the mannequin stand-ins are drawn in color and light, as the shot’s look, lights, block colors and the characters’ palettes say. A shot with none of them is lit by a default key, fill and rim light. Shots that have a look or lights are lit unless you choose Plain.', () => setLook(true)),
    plain: btn('Plain', 'Plain: the grey guide, as the pose guide draws the layout and the mannequins.', () => setLook(false)),
  };
  const onionBtn = btn('Onion skin', 'Onion skin: faint red = the previous drawing, green = the next drawing of the selected character.', () => toggle('onion'), 'tog');
  const safeBtn = btn('Safe areas', 'Safe areas: outer line = action-safe, inner line = title-safe (what TVs may crop).', () => toggle('safe'), 'tog');
  const outlineBtn = btn('Layer outline', 'Outline the selected layer so you can see where it sits and how big it is.', () => toggle('outline'), 'tog');
  const rigBtn = btn('Rig', 'Rig overlay: draw each character\'s 3D mannequin over the picture on every frame, even where its drawings are held (twos, threes) or missing, so you can judge the motion at full frame rate. A preview aid, never part of an export. Remembered separately for Animatic and Final.', () => toggleRig(), 'tog');
  const rigOp = el('input', { type: 'range', class: 'stg-rig-op', min: '35', max: '100', step: '5', title: 'Rig overlay opacity', 'aria-label': 'Rig overlay opacity',
    oninput: () => { S.rigOpacity = clamp(Number(rigOp.value) / 100, 0.35, 1); store.set('rigOpacity', S.rigOpacity); paintToolbar(); draw(); } });
  const rigVal = el('span', { class: 'stg-rig-val muted' });
  const palette = createPalette(ctx);
  const layersBtn = btn('Layers', 'Show or hide the layers palette: every layer front to back with a thumbnail, visibility, a lock and drag to reorder.', () => palette.toggle(), 'tog');
  const xformBtn = btn('Transform', 'Select layers on the picture and move them. Click a layer to select it (Ctrl-click: the one underneath); then drag inside its box to move it, '
    + 'a corner to scale, an edge to stretch, the dot above to rotate. Shift: straight line, each axis on its own, 15° steps · Alt: about the center · Ctrl on an edge: skew · Esc: cancel. '
    + 'Letting go keys the change at the playhead. Off: dragging the picture only pans the view.', () => toggle('transform'), 'tog');
  const fitBtn = btn('Fit', 'Fit the whole frame in view (double-click the picture too)', () => zoomFit());
  const oneBtn = btn('100%', 'Show at actual size (scroll to zoom, drag to move)', () => zoom100());
  const zoomLabel = el('span', { class: 'stg-zoom muted' });
  const noteBtn = btn('Note', 'Pin a review note on the picture: click the frame where the problem is.', () => setTool(S.tool === 'note' ? 'view' : 'note'), 'tog');
  const hint = el('span', { class: 'stg-hint muted', hidden: true }, 'Click the picture where you want to leave a note · Esc to stop');
  const toolbar = el('div', { class: 'stg-toolbar' },
    el('div', { class: 'stg-seg', role: 'group', 'aria-label': 'Preview mode' }, modeBtns.animatic, modeBtns.final),
    el('div', { class: 'stg-seg', role: 'group', 'aria-label': 'Animatic look' }, litBtns.lit, litBtns.plain),
    onionBtn, safeBtn, outlineBtn, el('span', { class: 'stg-rig' }, rigBtn, rigOp, rigVal), el('span', { class: 'stg-sep' }), layersBtn, xformBtn,
    el('span', { class: 'stg-sep' }), fitBtn, oneBtn, zoomLabel,
    el('span', { class: 'stg-sep' }), noteBtn, hint);

  const canvas = el('canvas', { class: 'stg-canvas', 'aria-label': 'Composite preview' });
  const shadow = el('div', { class: 'stg-shadow' });
  const safeEl = el('div', { class: 'stg-safe', hidden: true }, el('i', { class: 'act' }), el('i', { class: 'ttl' }), el('i', { class: 'cx' }));
  const hudFrame = el('span', { class: 'stg-chip dark' });
  const hudBusy = el('span', { class: 'stg-chip busy', hidden: true }, el('i'), el('span'));
  const hudCam = el('span', { class: 'stg-chip cam', hidden: true }, el('i'), el('span'));   // a shot in a scene: the camera live in this picture
  const hudMode = el('span', { class: 'stg-chip dark' });
  const hudTL = el('div', { class: 'stg-hud tl' }, hudFrame, hudCam, hudBusy);
  const hudTR = el('div', { class: 'stg-hud tr' }, hudMode);
  const hudBL = el('div', { class: 'stg-hud bl' });
  const pins = el('div', { class: 'stg-pins' });
  const frameEl = el('div', { class: 'stg-frame' }, safeEl, hudTL, hudTR, hudBL, pins);
  const pop = el('div', { class: 'stg-pop', hidden: true });
  const emptyTitle = el('b'), emptyText = el('span', { class: 'muted' });
  const empty = el('div', { class: 'stg-empty' }, el('div', { class: 'stg-empty-box' }, emptyTitle, emptyText));
  const gizmo = createGizmo(ctx, { view: () => view, enabled: () => S.transform && S.tool === 'view' && !rv.active(), geo: () => ({ x: frame.x, y: frame.y, s: V.scale }), redraw: () => invalidate() });
  const view = el('div', { class: 'stg-view checker', tabindex: '0' }, shadow, canvas, frameEl, gizmo.svg, gizmo.readout, pop, empty);
  // Reviewing in the shot (stage-review.js) and what is happening (stage-live.js): the rows above the picture, the layers over it.
  const hostFor = { view: () => view, geo: () => ({ x: frame.x, y: frame.y, s: V.scale }), comp, redraw: () => invalidate(), selectedCel, focusBox: (box, right) => focusBox(box, right) };
  const rv = createReview(ctx, hostFor), live = createLive(ctx, hostFor);
  toolbar.append(el('span', { class: 'stg-sep' }), ...rv.buttons);
  view.insertBefore(live.layer, pop); view.insertBefore(rv.layer, pop);
  container.replaceChildren(el('div', { class: 'stg-root' }, toolbar, live.row, rv.bar, el('div', { class: 'stg-body' }, palette.root, view)));
  const notes = createNotes(ctx, { view, pins, pop });

  // ---- State helpers ---------------------------------------------------------------------------------
  function paintToolbar() {
    for (const [k, b] of Object.entries(modeBtns)) { b.classList.toggle('on', S.mode === k); b.setAttribute('aria-pressed', String(S.mode === k)); }
    const lit = litOn();
    for (const [k, b] of Object.entries(litBtns)) {
      const on = (k === 'lit') === lit;
      b.classList.toggle('on', on); b.setAttribute('aria-pressed', String(on));
      b.disabled = S.mode === 'final';
    }
    for (const [b, k] of [[onionBtn, 'onion'], [safeBtn, 'safe'], [outlineBtn, 'outline']]) { b.classList.toggle('on', !!S[k]); b.setAttribute('aria-pressed', String(!!S[k])); }
    for (const [b, on] of [[layersBtn, palette.shown], [xformBtn, S.transform]]) { b.classList.toggle('on', !!on); b.setAttribute('aria-pressed', String(!!on)); }
    rigBtn.classList.toggle('on', rigOn()); rigBtn.setAttribute('aria-pressed', String(rigOn()));
    rigOp.disabled = !rigOn(); rigOp.value = String(Math.round(S.rigOpacity * 100)); rigVal.textContent = `${Math.round(S.rigOpacity * 100)}%`;
    rigVal.classList.toggle('off', !rigOn());
    noteBtn.classList.toggle('on', S.tool === 'note');
    noteBtn.setAttribute('aria-pressed', String(S.tool === 'note'));
    hint.hidden = S.tool !== 'note';
    safeEl.hidden = !S.safe;
    view.classList.toggle('note-tool', S.tool === 'note');
    zoomLabel.textContent = `${Math.round(V.scale * 100)}%`;
  }
  // Whether the animatic is drawn lit now: the choice of Lit or Plain, else the studio's setting animatic_look, else whether the shot has a look or lights.
  const litSetting = () => ctx.state.overview?.settings?.animatic_look ?? null;
  const litOn = () => !!ctx.state.shot && litNow(ctx.state.shot, litSetting());
  function setLook(wantLit) { if (ctx.state.shot) chooseLook(ctx.state.shot, litSetting(), wantLit); }
  function setMode(m) { S.mode = m; store.set('mode', m); paintToolbar(); draw(); }
  function toggle(k) { S[k] = !S[k]; store.set(k, S[k]); paintToolbar(); draw(); }
  function toggleRig() { const k = S.mode === 'final' ? 'rigFinal' : 'rigAnimatic'; S[k] = !S[k]; store.set(k, S[k]); paintToolbar(); draw(); }
  function setTool(t) { S.tool = t; if (t !== 'note') notes.close(); paintToolbar(); }
  function zoomFit() { V.fit = true; draw(); }
  function zoom100() { V.fit = false; V.scale = 1; V.dx = 0; V.dy = 0; draw(); }
  // Zoom to a box [x0, y0, x1, y1] of the composition, leaving `right` pixels of the view free (the region tool's panel); returns the
  // function that puts the view back as it was.
  function focusBox(box, right = 0) {
    const was = { fit: V.fit, scale: V.scale, dx: V.dx, dy: V.dy };
    const vw = view.clientWidth - right, vh = view.clientHeight;
    V.fit = false; V.scale = clamp(Math.min((vw - PAD * 2) / (box[2] - box[0]), (vh - PAD * 2) / (box[3] - box[1])), 0.05, 8);
    V.dx = vw / 2 - ((box[0] + box[2]) / 2) * V.scale - (view.clientWidth - frame.W * V.scale) / 2;
    V.dy = vh / 2 - ((box[1] + box[3]) / 2) * V.scale - (vh - frame.H * V.scale) / 2;
    invalidate();
    return () => { Object.assign(V, was); invalidate(); };
  }
  function invalidate() { if (!raf) raf = requestAnimationFrame(() => { raf = 0; draw(); }); }

  // The cel layer onion skin and "layer outline" refer to: the selected cel layer, else the selected cast member's.
  function selectedCel(shot) {
    const sel = ctx.state.selection;
    return shot.layers.find((l) => l.id === sel.layerId && l.kind === 'cel') || shot.layers.find((l) => sel.castId && l.cast_id === sel.castId) || null;
  }

  // ---- Layout and drawing ------------------------------------------------------------------------------
  function layout() {
    const shot = ctx.state.shot;
    const vw = view.clientWidth, vh = view.clientHeight;
    if (!shot || !vw || !vh) return false;
    const W = shot.width || 1920, H = shot.height || 1080;
    if (V.fit) { V.scale = clamp(Math.min((vw - PAD * 2) / W, (vh - PAD * 2) / H), 0.02, 8); V.dx = 0; V.dy = 0; }
    const dpr = window.devicePixelRatio || 1;
    const w = W * V.scale, h = H * V.scale;
    const x = Math.round(((vw - w) / 2 + V.dx) * dpr) / dpr, y = Math.round(((vh - h) / 2 + V.dy) * dpr) / dpr;
    const moved = x !== frame.x || y !== frame.y || w !== frame.w || h !== frame.h;
    frame = { x, y, w, h, W, H };
    const cw = Math.round(vw * dpr), ch = Math.round(vh * dpr);
    if (canvas.width !== cw || canvas.height !== ch) { canvas.width = cw; canvas.height = ch; }
    if (moved) for (const n of [frameEl, shadow]) Object.assign(n.style, { left: `${x}px`, top: `${y}px`, width: `${w}px`, height: `${h}px` });
    return true;
  }

  function showEmpty() {
    const g = canvas.getContext('2d');
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.clearRect(0, 0, canvas.width, canvas.height);
    frameEl.hidden = shadow.hidden = true;
    gizmo.update(null);
    empty.hidden = false;
    zoomLabel.textContent = '';
    noteBtn.disabled = fitBtn.disabled = oneBtn.disabled = true;
    const p = ctx.state.project;
    emptyTitle.textContent = p ? 'This project has no shots yet' : 'Nothing on the stage yet';
    emptyText.textContent = p ? 'Use + Shot above, or ask the director to stage one.' : 'Ask the director to start a project, or use + Project above.';
  }

  function draw() {
    const shot = ctx.state.shot;
    if (!shot) { showEmpty(); return; }
    empty.hidden = true; frameEl.hidden = shadow.hidden = false;
    noteBtn.disabled = fitBtn.disabled = oneBtn.disabled = false;
    if (!layout()) return;
    const dpr = window.devicePixelRatio || 1;
    const f = ctx.state.frame;
    const g = canvas.getContext('2d');
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.clearRect(0, 0, canvas.width, canvas.height);
    g.setTransform(dpr * V.scale, 0, 0, dpr * V.scale, dpr * frame.x, dpr * frame.y);
    const cel = selectedCel(shot);
    const rep = comp.render(g, rv.plates(applyDraft(gizmo.preview(shot, f), ctx.state.draft)), f, {   // (plates waiting for review on their layers)
      W: frame.W, H: frame.H, mode: S.mode, drawings: rv.drawings(ctx.state.drawings), rig, playing: ctx.state.playing,
      genSize: ctx.state.overview?.settings?.gen_size || GEN_SIZE,
      onion: S.onion && cel ? { layerId: cel.id, opacity: 0.25 } : null,
      selectedLayerId: S.outline ? ctx.state.selection.layerId : null,
      rigOverlay: rigOn() && rig ? { opacity: S.rigOpacity } : null,
      lit: S.mode === 'animatic' && litOn(),
    });
    lastRep = rep;
    rv.update(rep, shot, f); live.update(rep);
    gizmo.update(rep);
    if (rep.outline && !gizmo.shown()) outline(g, rep.outline);   // the gizmo's box is the outline when it is up
    g.setTransform(1, 0, 0, 1, 0, 0);
    const z = `${Math.round(V.scale * 100)}%`;
    if (zoomLabel.textContent !== z) zoomLabel.textContent = z;
    hud(shot, f, rep);
  }

  function outline(g, pts) {
    g.save();
    g.beginPath();
    pts.forEach(([x, y], i) => (i ? g.lineTo(x, y) : g.moveTo(x, y)));
    g.closePath();
    g.lineWidth = 3 / V.scale; g.strokeStyle = 'rgba(0,0,0,.55)'; g.setLineDash([]); g.stroke();
    g.lineWidth = 1.5 / V.scale; g.strokeStyle = '#8fa2ff'; g.setLineDash([6 / V.scale, 4 / V.scale]); g.stroke();
    g.restore();
  }

  // Small overlay badges: timecode, background jobs, and where each layer's picture comes from.
  function hud(shot, f, rep) {
    const fps = shot.fps || 24;
    const busy = (ctx.state.jobs || []).filter((j) => j.shot_id === shot.id && j.status === 'running'
      && (j.type === 'background' || j.frame === f || rep.layers.some((l) => l.id === j.layer_id && l.frame === j.frame)));
    const chips = rep.layers.filter((l) => l.kind !== 'vector').slice(-6).map((l) => {
      const [kind, text, tip] = (SOURCE_LABEL[l.source] || (() => ['muted', l.kind === 'cel' ? 'no drawing yet' : 'no image', 'Nothing to show for this layer here.']))(l);
      return [kind, `${l.name || l.kind} · ${text}`, tip];
    });
    // A shot in a scene: which camera is live here, by the scene's cut list (the badge also follows the scene while it plays).
    const scene = ctx.sceneDoc?.();
    let cam = null;
    if (scene) {
      const sf = SC.sceneFrame(shot, f), i = SC.cutIndexAt(scene, sf), cut = scene.cuts[i], c = SC.cameraOf(scene, (cut || { camera_id: shot.scene.camera_id }).camera_id);
      cam = { text: `${c?.name || 'Camera'}${cut ? ` · cut ${i + 1} of ${scene.cuts.length}` : ' · not in the edit'}`, slot: c ? SC.camIndex(scene, c.id) % 8 : 0,
        title: `${c?.name || 'This camera'} is live in this picture${cut ? `: cut ${i + 1} of ${scene.cuts.length} of the scene “${scene.name}”, scene frame ${sf}` : ', though this frame is not in the scene’s edit'}. The shot you are in is filmed by ${SC.cameraOf(scene, shot.scene.camera_id)?.name || 'its camera'}.` };
    }
    const d = ctx.state.draft;
    if (d && d.shotId === shot.id && !d.layerId) chips.push(['muted', 'Title preview · not added yet', 'A title you are typing in the Shot tab. It shows here until you add it or clear its words.']);
    // Who is speaking at this frame (an approved take of a spoken line), and the mouth the lip sync gives them.
    const speaking = (shot.audio || []).filter((c) => c.kind === 'dialog' && c.take && f >= c.start && f < c.start + Math.ceil(c.take.seconds * fps))
      .map((c) => [shot.cast.find((m) => m.id === c.cast_id)?.name || 'Someone', c.text, mouthAt(shot, c.cast_id, f)]);
    const lit = rep.layers.some((l) => l.lit);   // (some stand-in is drawn lit)
    const sig = [f, shot.duration, fps, S.mode, rigOn(), lit, busy.map((j) => j.id).join(), chips.map((c) => `${c[0]}:${c[1]}`).join('|'), cam?.text, speaking.map((x) => x.join(':')).join('|')].join('#');
    if (sig === hudSig) return;
    hudSig = sig;
    hudCam.hidden = !cam;
    if (cam) { hudCam.lastChild.textContent = cam.text; hudCam.title = cam.title; hudCam.style.setProperty('--chip-cam', `var(--cam-${cam.slot})`); }
    hudFrame.textContent = `Frame ${f} / ${shot.duration - 1} · ${timecode(f, fps)} · ${fps} fps`;
    hudMode.textContent = (S.mode === 'final' ? 'FINAL' : 'ANIMATIC') + (lit ? ' · LIT' : '') + (rigOn() ? ' + RIG' : '');
    hudMode.title = rigOn() ? 'The rig overlay is a preview aid; it is never part of an export.' : lit ? 'The 3D stand-ins are drawn in color and light (the shot’s look, lights and palettes).' : '';
    hudBusy.hidden = !busy.length;
    if (busy.length) hudBusy.lastChild.textContent = busy.some((j) => j.type === 'background') ? 'Painting background…' : 'Drawing…';
    hudBusy.title = busy.map((j) => j.title).join('\n');
    hudBL.replaceChildren(...speaking.map(([name, text, shape]) => el('span', { class: 'stg-chip voice', title: `${name} is speaking this line; the mannequin’s mouth follows the recording${shape ? `: ${MOUTH_NAME[shape] || shape}` : ''}.` },
      el('i'), `${name}: “${text.length > 40 ? `${text.slice(0, 39)}…` : text}”${shape ? ` · mouth ${MOUTH_NAME[shape] || shape}` : ''}`)),
    ...chips.map(([kind, text, tip]) => el('span', { class: `stg-chip ${kind}`, title: tip }, el('i'), text)));
  }

  // ---- Pointer: select and move layers, pan, wheel zoom, note tool ---------------------------------------------------
  // A left press on a layer selects it (the gizmo may then move it); a press on nothing, or any middle-button press, pans the view,
  // and a plain click on nothing clears the selection. With Transform off the picture only pans.
  let drag = null;
  view.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 && e.button !== 1) return;
    if (e.target.closest('.stg-pop, .stg-pin, .stg-gz-read')) return;
    view.focus({ preventScroll: true });
    const r = view.getBoundingClientRect();
    const nx = (e.clientX - r.left - frame.x) / frame.w, ny = (e.clientY - r.top - frame.y) / frame.h;
    notes.close();
    if (S.tool === 'note' && e.button === 0) {
      if (ctx.state.shot && nx >= 0 && nx <= 1 && ny >= 0 && ny <= 1) notes.showNew(nx, ny);
      return;
    }
    if (!ctx.state.shot) return;
    const pick = e.button === 0 && S.tool === 'view' && S.transform;
    if (pick && gizmo.press(e)) return;
    drag = { id: e.pointerId, x: e.clientX, y: e.clientY, dx: V.dx, dy: V.dy, moved: false, clear: pick };
    view.setPointerCapture(e.pointerId);
  });
  view.addEventListener('pointermove', (e) => {
    if (!drag) { gizmo.hover(e); return; }
    if (drag.id !== e.pointerId) return;
    const mx = e.clientX - drag.x, my = e.clientY - drag.y;
    if (!drag.moved && Math.hypot(mx, my) < 3) return;
    drag.moved = true; V.fit = false; view.classList.add('panning');
    V.dx = drag.dx + mx; V.dy = drag.dy + my;
    invalidate();
  });
  const endDrag = (e) => {
    if (!drag || drag.id !== e.pointerId) return;
    if (drag.clear && !drag.moved && e.type === 'pointerup' && ctx.state.selection.layerId) ctx.select('layerId', null);   // clicked on nothing
    drag = null; view.classList.remove('panning');
  };
  view.addEventListener('pointerup', endDrag);
  view.addEventListener('pointercancel', endDrag);
  view.addEventListener('pointerleave', () => view.classList.remove('gz-over'));
  view.addEventListener('dblclick', (e) => { if (S.tool === 'view' && !e.target.closest('.stg-pop, .stg-pin')) zoomFit(); });
  view.addEventListener('wheel', (e) => {
    if (!ctx.state.shot || e.target.closest('.stg-pop')) return;
    e.preventDefault();
    const r = view.getBoundingClientRect();
    const px = e.clientX - r.left, py = e.clientY - r.top;
    const cx = (px - frame.x) / V.scale, cy = (py - frame.y) / V.scale;
    const ns = clamp(V.scale * Math.exp(-e.deltaY * (e.deltaMode === 1 ? 0.05 : 0.0016)), 0.05, 8);
    V.fit = false; V.scale = ns;
    V.dx = px - cx * ns - (view.clientWidth - frame.W * ns) / 2;
    V.dy = py - cy * ns - (view.clientHeight - frame.H * ns) / 2;
    invalidate();
  }, { passive: false });
  view.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (notes.isOpen()) notes.close(); else if (S.tool === 'note') setTool('view');
  });

  // ---- Wiring ----------------------------------------------------------------------------------------------
  const ro = new ResizeObserver(() => invalidate());
  ro.observe(view);
  comp.onLoad(invalidate);
  lookChoice.on(() => { paintToolbar(); invalidate(); });   // (the Rig & staging view's Lit and Plain are these too)
  ctx.on('overview', () => { paintToolbar(); invalidate(); });   // (the studio's setting animatic_look may have changed)
  loadRig(ctx.api).then((r) => { rig = r; invalidate(); }).catch((e) => console.error('rig', e));
  ctx.on('frame', () => { draw(); notes.sync(); if (!ctx.state.playing) palette.sync(); });
  ctx.on('playing', () => { invalidate(); palette.sync(); });   // a still frame is drawn at full density
  ctx.on('shot', (shot) => {
    if ((shot?.id || null) !== lastShotId) {
      lastShotId = shot?.id || null; notes.close(); hudSig = '';
      // Playing a whole scene crosses from shot to shot: the pictures of all of them are loaded already (scene-play.js) and the zoom stays.
      if (!ctx.state.scenePlay) { V.fit = true; comp.clear(); }
    }
    comp.preload(shot, ctx.state.drawings);
    paintToolbar();   // (Lit or Plain follows the shot: it has a look or lights, or not)
    draw(); notes.sync(); palette.sync();
  });
  ctx.on('project', () => { if (!ctx.state.shot) { draw(); palette.sync(); } });
  ctx.on('drawings', (d) => { comp.preload(ctx.state.shot, d); draw(); palette.sync(); });
  ctx.on('notes', () => notes.sync());
  ctx.on('scene', () => { hudSig = ''; invalidate(); });   // the cuts changed: the camera badge may name another camera
  ctx.on('jobs', () => invalidate());
  ctx.on('draft', () => invalidate());
  ctx.on('select', ({ kind }) => { if (kind === 'noteId') notes.sync(); else { invalidate(); if (kind === 'layerId') palette.sync(); } });
  ctx.on('tab', ({ area, tab }) => { if (area === 'center' && tab === 'stage') { invalidate(); palette.place(); } });
  palette.onChange(() => { paintToolbar(); invalidate(); });
  onLockChange(() => invalidate());   // a locked layer loses its handles
  ctx.stage = { comp, state: S, view: V, draw, ro, gizmo, palette, setMode, review: rv, live, get report() { return lastRep; } };   // setMode: the previs banner's Play shows the animatic

  // Dev hook for screenshots: #final #lit=plain #onion #safe #outline #zoom100 #frame=24 #note=<n> (open the nth pin) #lpfloat (palette floating)
  // #notransform (transform tools off); with the Shot tab's &layer=<n> the nth layer from the top is selected and shows its box.
  const hp = new URLSearchParams(location.hash.slice(1));
  if (hp.has('final')) S.mode = 'final';
  if (hp.get('lit')) lookChoice.set(hp.get('lit'));   // #lit=lit|plain|auto
  if (hp.has('onion')) S.onion = true;
  if (hp.has('safe')) S.safe = true;
  if (hp.has('outline')) S.outline = true;
  if (hp.has('lpfloat')) palette.setFloating(true);
  if (hp.has('notransform')) S.transform = false;
  if (hp.has('stage')) ctx.showTab('center', 'stage');
  if (hp.has('zoom100')) zoom100();
  if (hp.has('frame') || hp.has('note')) {
    let fired = false;
    ctx.on('shot', () => {
      if (fired || !ctx.state.shot) return;
      fired = true;
      setTimeout(() => {
        if (hp.has('frame')) ctx.setFrame(Number(hp.get('frame')));
        if (!hp.has('note')) return;
        const n = (ctx.state.notes || []).filter((x) => x.x != null)[Number(hp.get('note')) || 0];
        if (n) { ctx.setFrame(n.frame); ctx.select('noteId', n.id); setTimeout(() => notes.showNote(n.id), 150); }
      }, 300);
    });
  }
  paintToolbar();
  draw();
}
