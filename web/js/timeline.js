// Timeline / x-sheet footer: transport, ruler, camera rows and one row per layer. Rows are painted on a
// single canvas (timeline-draw.js); the row headers are ordinary buttons so they stay accessible.
// A shot that belongs to a scene gets a Cuts row above the rest (timeline-cuts.js) and the scene's own frame axis: this shot's rows sit
// where the shot is in the scene, and the playhead can cross into the other shots.
import { el } from './ui.js';
import * as SC from './scene-cams.js';
import { createTimelineActions, legendNode } from './timeline-actions.js';
import { cutHereMenu, cutMenu } from './timeline-cuts.js';
import { drawTimeline, readTheme } from './timeline-draw.js';
import { jobAt } from './timeline-frames.js';
import { icon } from './timeline-icons.js';
import { noteOnRange } from './timeline-note.js';
import { previsBanner } from './previs.js';
import { list as outdatedList, outdatedBar, redrawOutdated } from './outdated.js';
import { createRange, createRangeAction } from './timeline-range.js';
import { Geo, HEAD_W, KIND_LABEL, PAD, RULER_H, buildModel, cadenceHint, cadenceName, describe, hitTest, kindOf } from './timeline-model.js';
import { retime } from './titles.js';
import { closeMenu, hideTip, showMenu, showTip, togglePopover } from './timeline-pop.js';
import { soundHeader } from './timeline-sound.js';
import { soundActions } from './sound-actions.js';
import { onDecoded } from './sound.js';
import { KIND_NAME, SECONDS } from './sound-math.js';
import { PART_HINT, PART_NAME } from './faces.js';

const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const load = (k, d) => { try { const v = localStorage.getItem(`animator.tl.${k}`); return v === null ? d : JSON.parse(v); } catch { return d; } };
const save = (k, v) => { try { localStorage.setItem(`animator.tl.${k}`, JSON.stringify(v)); } catch { /* private mode */ } };

export function mount(container, ctx) {
  const act = createTimelineActions(ctx);
  const geo = new Geo();
  let M = buildModel({ shot: null });
  const S = {
    geo, frame: 0, fps: 24, notes: [], noteHits: [], hover: null, selectedNote: null,
    cutDrag: null,   // a cut point being moved on the Cuts row: {index, to, from}
    get M() { return M; },
    isSelected: (r) => (r.type === 'object' ? ctx.state.selection.objectId === r.object.id : !!r.layer && (ctx.state.selection.layerId === r.id || (!ctx.state.selection.layerId && !!r.cast && r.cast.id === ctx.state.selection.castId))),
    holder: (castId) => ctx.state.shot?.cast.find((c) => c.id === castId)?.name,   // who holds a block that moves, for its bar
  };
  let loop = load('loop', true), autoFit = true, theme = null, raf = 0, animTimer = 0, scrub = null, dpr = 1, titleDrag = null;
  ctx.state.loop = loop;
  let cueDrag = null;   // a sound block being moved or resized: {cue, placed, zone, x0, start0, end0, moved}
  const sound = soundActions(ctx);

  // Transport -------------------------------------------------------------------------------------------
  const tbtn = (name, title, onclick, cls = '') => el('button', { type: 'button', class: `tl-btn ${cls}`.trim(), title, 'aria-label': title, onclick, onmousedown: (e) => e.preventDefault() }, icon(name));
  const playBtn = tbtn('play', 'Play (Space)', () => togglePlay(), 'play');
  const loopBtn = tbtn('loop', 'Loop playback', () => { loop = !loop; ctx.state.loop = loop; save('loop', loop); syncTransport(); }, 'toggle');
  // A scene: play the whole of it through its cuts, switching cameras (and shots) where the edit does.
  const sceneBtn = el('button', { type: 'button', class: 'tl-btn tl-scene', hidden: true, onclick: () => playScene(), onmousedown: (e) => e.preventDefault() }, icon('scene'), el('span', {}, 'Play scene'));
  const timecode = el('div', { class: 'tl-time', title: 'Frame · seconds into the shot / shot length @ frames per second' });
  const selBox = el('div', { class: 'tl-sel' });
  const zoomOut = tbtn('minus', 'Zoom out (Ctrl + wheel)', () => zoomBy(1 / 1.4));
  const zoomIn = tbtn('plus', 'Zoom in (Ctrl + wheel)', () => zoomBy(1.4));
  const zoomFit = tbtn('fit', 'Fit the whole shot', () => { autoFit = true; fit(); });
  const muteBtn = tbtn('sound', 'Sound is on during playback (click to mute)', () => ctx.setMuted(!ctx.state.muted), 'toggle');
  const legendBtn = tbtn('help', 'What the colors and shapes mean', () => togglePopover(legendNode(), legendBtn, 'wide'), 'legend');
  legendBtn.append(el('span', {}, 'Legend'));
  const addSoundBtn = el('button', { type: 'button', class: 'tl-btn legend snd-addbtn', title: 'Add a sound at the playhead: a line of dialogue, an effect, music or an ambience',
    onclick: () => showMenu(addSoundItems(ctx.state.frame), addSoundBtn.getBoundingClientRect().left, addSoundBtn.getBoundingClientRect().bottom + 4, 'Add a sound at the playhead') }, icon('plus', 14), el('span', {}, 'Sound'));
  const bar = el('div', { class: 'tl-bar' },
    el('div', { class: 'tl-transport' },
      tbtn('first', 'Jump to the first frame (Home)', () => ctx.setFrame(0)),
      tbtn('prev', 'Back one frame (← or ,)', () => step(-1)),
      playBtn,
      tbtn('next', 'Forward one frame (→ or .)', () => step(1)),
      tbtn('last', 'Jump to the last frame (End)', () => ctx.setFrame(1e9)),
      loopBtn, sceneBtn, muteBtn),
    timecode, selBox, el('span', { class: 'tl-spacer' }), addSoundBtn, legendBtn, el('div', { class: 'tl-zoom' }, zoomOut, zoomIn, zoomFit));

  // Layout -------------------------------------------------------------------------------------------------
  const heads = el('div', { class: 'tl-heads-inner' });
  const headClip = el('div', { class: 'tl-heads-clip' }, heads);
  const side = el('div', { class: 'tl-side' }, el('div', { class: 'tl-corner' }, el('span', {}, 'Layers'), el('em', {}, 'top first')), headClip);
  const canvas = el('canvas', { class: 'tl-canvas', tabindex: '-1' });
  const sizer = el('div', { class: 'tl-sizer' }, canvas);
  const scroller = el('div', { class: 'tl-scroller' }, sizer);
  const empty = el('div', { class: 'tl-empty' }, 'Open a shot to see its timeline.');
  const main = el('div', { class: 'tl-main' }, side, scroller, empty);
  side.style.width = `${HEAD_W}px`;
  container.replaceChildren(el('div', { class: 'tl-root' }, previsBanner(ctx, 'bar'), outdatedBar(ctx), bar, main));   // the previs approval line sits above the transport, and below it the drawings that are out of date
  const g = canvas.getContext('2d');
  ctx.timeline = { geo, state: S, canvas, get model() { return M; } };   // handy for debugging in the console

  // The selected range of frames (shift-drag) and the floating "Note on frames A–B" action that belongs to it.
  const rangeAct = createRangeAction(ctx, S, side, () => openRangeNote(), () => range.clear(),
    () => { const r = S.range; if (r) redrawOutdated(ctx, { layerId: r.layerId, start: r.start, end: r.end }); },   // "Redraw outdated (N)" for the selected frames
    () => openRangeReview());
  main.append(rangeAct.node);
  const range = createRange(ctx, S, () => { rangeAct.update(); draw(); });
  async function openRangeNote() {
    if (!S.range) return;
    if (ctx.state.playing) { ctx.state.playing = false; ctx.emit('playing', false); syncTransport(); }
    closeMenu(); hideTip();
    if (await noteOnRange(ctx, { ...S.range })) range.clear();   // a note that was not saved keeps its selection
  }

  // The selected frames, looked at together (sequence.js): the layer the range was made on, else the selected drawing layer.
  function openRangeReview() {
    if (!S.range) return;
    if (ctx.state.playing) { ctx.state.playing = false; ctx.emit('playing', false); syncTransport(); }
    closeMenu(); hideTip();
    const cel = (id) => ctx.state.shot?.layers.find((l) => l.id === id && l.kind === 'cel');
    ctx.showSequence({ layerId: cel(S.range.layerId)?.id || cel(ctx.state.selection.layerId)?.id, range: { ...S.range } });
  }

  // Model, sizes and painting -----------------------------------------------------------------------------
  function rebuild() {
    const shot = ctx.state.shot;
    M = buildModel(ctx.state);
    S.notes = ctx.state.notes || [];
    S.fps = shot?.fps || 24;
    geo.duration = shot?.duration || 0;
    geo.origin = M.origin || 0; geo.total = M.scene ? M.span : 0;   // a scene's shot: the axis is the scene's, this shot starts at origin
    if (S.shotId !== shot?.id) { S.shotId = shot?.id; range.clear(); } else range.fit();
    main.classList.toggle('none', !shot);
    buildHeads();
    layout();
    syncSelection();
    syncTransport();
    keepAnimating();
  }

  function layout() {
    geo.viewW = scroller.clientWidth; geo.viewH = scroller.clientHeight;
    dpr = window.devicePixelRatio || 1;
    if (autoFit) geo.ppf = clamp(geo.fitPpf, 1.5, 60);
    sizer.style.width = `${geo.totalW}px`; sizer.style.height = `${RULER_H + M.total}px`;
    const w = Math.max(1, geo.viewW), h = Math.max(1, geo.viewH);
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
      canvas.style.width = `${w}px`; canvas.style.height = `${h}px`;
    }
    headClip.style.bottom = `${scroller.offsetHeight - scroller.clientHeight}px`;
    onScroll();
  }

  function onScroll() {
    geo.scrollX = scroller.scrollLeft; geo.scrollY = scroller.scrollTop;
    heads.style.transform = `translateY(${-geo.scrollY}px)`;
    rangeAct.update();
    draw();
  }

  function draw() { if (!raf) raf = requestAnimationFrame(paint); }
  function paint() {
    raf = 0;
    if (!geo.viewW || !container.offsetParent) return;
    if (!theme) theme = readTheme(canvas);
    S.frame = ctx.state.frame; S.selectedNote = ctx.state.selection.noteId;
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (ctx.state.shot) drawTimeline(g, S, theme, performance.now());
    else g.clearRect(0, 0, geo.viewW, geo.viewH);
  }

  // Pulsing cells for drawings that are being made right now (about 9 frames a second).
  function keepAnimating() {
    const running = M.rows.some((r) => r.drawings?.some((d) => d.status === 'running') || r.job?.status === 'running' || r.fs?.states.includes('running') || r.cues?.some((c) => c.st.busy));
    if (running && !animTimer) animTimer = setInterval(() => { if (!document.hidden) draw(); }, 110);
    if (!running && animTimer) { clearInterval(animTimer); animTimer = 0; }
  }

  function zoomTo(ppf, anchorX, anchorFrame) {
    geo.ppf = clamp(ppf, geo.fitPpf, 60);
    autoFit = geo.ppf <= geo.fitPpf * 1.001;
    sizer.style.width = `${geo.totalW}px`;
    scroller.scrollLeft = PAD + anchorFrame * geo.ppf - anchorX;
    onScroll();
  }
  const zoomBy = (k) => { const cx = geo.viewW / 2; zoomTo(geo.ppf * k, cx, (cx + geo.scrollX - PAD) / geo.ppf); };
  function fit() { layout(); scroller.scrollLeft = 0; onScroll(); }

  scroller.addEventListener('scroll', onScroll, { passive: true });
  new ResizeObserver(() => { layout(); }).observe(scroller);
  scroller.addEventListener('wheel', (e) => {
    if (e.ctrlKey) {
      e.preventDefault();
      const mx = e.clientX - scroller.getBoundingClientRect().left;
      zoomTo(geo.ppf * Math.exp(-e.deltaY * (e.deltaMode ? 0.05 : 0.0025)), mx, (mx + geo.scrollX - PAD) / geo.ppf);
    } else if (!e.shiftKey && !e.deltaX && scroller.scrollHeight <= scroller.clientHeight + 1) {
      scroller.scrollLeft += e.deltaY * (e.deltaMode ? 20 : 1);   // a plain wheel pans sideways when rows fit
      e.preventDefault();
    }
  }, { passive: false });

  // Row headers ------------------------------------------------------------------------------------------------
  function selectRow(row) {
    if (row.type === 'object') { if (ctx.state.selection.objectId !== row.object.id) ctx.select('objectId', row.object.id); return; }   // the viewport picks the block
    if (!row.layer) return;
    if (ctx.state.selection.layerId !== row.id) ctx.select('layerId', row.id);
    if (row.cast && ctx.state.selection.castId !== row.cast.id) ctx.select('castId', row.cast.id);
  }

  function cadenceMenu(row, anchor) {
    const r = anchor.getBoundingClientRect();
    showMenu([1, 2, 3].map((n) => ({ label: `${cadenceName(n)}${row.layer.step === n ? '  ✓' : ''}`, hint: cadenceHint(n), run: () => act.setCadence(row.layer, n) })), r.left, r.bottom + 4, 'Drawing cadence');
  }

  function rowHeader(row) {
    const style = { height: `${row.h}px` };
    if (row.type === 'cuts') {
      const sc = row.scene, n = row.cuts.length;
      return el('div', { class: 'tl-head cuts', style, title: 'The edit of this scene: which camera is live when. Each stretch of colour is one cut, and each cut is a shot filmed by one camera. Drag the edge between two cuts to move the cut point; click a cut to choose another camera for it; “Cut here” cuts at the playhead.' },
        el('span', { class: 'tl-kind' }, icon('cuts', 15)),
        el('span', { class: 'tl-text' }, el('span', { class: 'tl-name' }, 'Cuts'), el('em', { class: 'tl-sub' }, `${n} cut${n === 1 ? '' : 's'} · ${sc.cameras.length} camera${sc.cameras.length === 1 ? '' : 's'}`)),
        el('button', { type: 'button', class: 'tl-cut', title: 'Cut to another camera at the playhead: from there on, the camera you choose films the scene',
          onmouseenter: (e) => { e.currentTarget.title = `Cut to another camera at the playhead (scene frame ${ctx.sceneNow()}): from there on, the camera you choose films the scene, to the end of this cut`; },
          onclick: (e) => { e.stopPropagation(); const r = e.currentTarget.getBoundingClientRect(); cutHereMenu(ctx, theme || readTheme(canvas), r.left, r.bottom + 4); } }, icon('cut', 14), 'Cut here'));
    }
    if (row.type === 'sound') return soundHeader(row, (kind) => sound.add(kind, ctx.state.frame));
    if (row.type === 'cam2d' || row.type === 'cam3d') {
      const is3 = row.type === 'cam3d', cam = is3 ? row.camera : null;
      const title = is3 ? (cam ? `${cam.name}: the camera being worked on (picked in Rig & staging). Its keys over the whole scene are shown; the pose guides, and so the drawings of ${cam.own ? 'this shot' : 'the shots cut from it'}, are made from it` : 'Staging camera (3D): the viewpoint the pose guides, and so the drawings, are made from') : 'Camera move (2D): pans, zooms and roll applied over the finished layers';
      return el('div', { class: `tl-head cam ${is3 ? 'c3' : 'c2'}`, style, title },
        el('span', { class: 'tl-kind', style: cam ? { color: `var(--cam-${cam.index % 8})` } : null }, icon(is3 ? 'camera' : 'move', 15)), el('span', { class: 'tl-name' }, is3 ? (cam ? cam.name : 'Staging camera') : 'Camera move'), el('em', { class: 'tl-sub' }, is3 ? (cam ? (cam.own ? 'this shot’s camera' : 'picked camera') : '3D') : '2D'));
    }
    if (row.type === 'object') {
      const ob = row.object, n = row.keys.length, hn = row.holds.length;
      const sub = [n ? `${n} key${n === 1 ? '' : 's'}` : '', hn ? `${hn} hold${hn === 1 ? '' : 's'}` : ''].filter(Boolean).join(' · ');
      return el('div', { class: `tl-head obj${S.isSelected(row) ? ' sel' : ''}`, style, role: 'button', tabindex: '0', title: `${ob.name}: a layout block that moves. ◆ marks where it is keyed; a bar is the stretch a character holds it. Click to select it (its inspector is in Rig & staging).`,
        onclick: () => selectRow(row), onkeydown: (e) => { if (e.key === 'Enter') { e.preventDefault(); selectRow(row); } },
        oncontextmenu: (e) => { e.preventDefault(); selectRow(row); showMenu(objectItems(row), e.clientX, e.clientY, ob.name); } },
      el('span', { class: 'tl-kind' }, icon('block', 15)), el('span', { class: 'tl-text' }, el('span', { class: 'tl-name' }, ob.name), el('em', { class: 'tl-sub' }, sub || 'moves')));
    }
    const l = row.layer, hidden = l.visible === false, cel = row.type === 'cel';
    const odd = cel ? Object.keys(row.fs?.outdated || {}).length : 0;   // its drawings that were made from something that has since changed
    const sub = cel ? `${l.part ? `${PART_NAME[l.part].toLowerCase()} · ` : ''}${row.counts.approved} of ${row.counts.total} approved` : (KIND_LABEL[kindOf(l)] || l.kind);
    return el('div', { class: `tl-head layer${S.isSelected(row) ? ' sel' : ''}${hidden ? ' off' : ''}`, style, role: 'button', tabindex: '0',
      title: `${l.name} — ${KIND_LABEL[kindOf(l)] || l.kind}${l.part ? `\n${PART_HINT[l.part]}` : ''}${odd ? `. ${odd} of its drawings ${odd === 1 ? 'is' : 'are'} out of date: made from something that has since changed (see the line above the timeline)` : ''}`,
      onclick: () => selectRow(row), onkeydown: (e) => { if (e.key === 'Enter') { e.preventDefault(); selectRow(row); } },
      oncontextmenu: (e) => { e.preventDefault(); selectRow(row); showMenu(layerItems(row), e.clientX, e.clientY, l.name); } },
    el('button', { type: 'button', class: 'tl-eye', title: hidden ? 'Show this layer' : 'Hide this layer', 'aria-pressed': String(!hidden), onclick: (e) => { e.stopPropagation(); act.setVisible(l, hidden); } }, icon(hidden ? 'eyeoff' : 'eye', 15)),
    el('span', { class: 'tl-kind' }, icon(l.kind === 'cel' ? 'cel' : kindOf(l), 15)),
    el('span', { class: 'tl-text' }, el('span', { class: 'tl-name' }, l.name), el('em', { class: 'tl-sub' }, sub)),
    odd ? el('span', { class: 'tl-odd', title: `${odd} of this layer’s drawings ${odd === 1 ? 'is' : 'are'} out of date: made from something that has since changed (see the line above the timeline)` }, String(odd)) : null,
    cel ? el('button', { type: 'button', class: 'tl-cad', title: `Cadence: ${cadenceHint(l.step)}. Click to change.`, onclick: (e) => { e.stopPropagation(); cadenceMenu(row, e.currentTarget); } }, cadenceName(l.step) || 'ones') : null);
  }
  function buildHeads() { heads.replaceChildren(...M.rows.map(rowHeader)); }
  side.addEventListener('wheel', (e) => { scroller.scrollTop += e.deltaY; e.preventDefault(); }, { passive: false });

  // Sound: the + Sound menu and the actions of a cue's context menu -------------------------------------------------
  const KIND_HINT = { dialog: 'a line one of the characters says', sfx: 'a door, footsteps, a crash: something you see making a noise', music: 'a tune or a mood under the scene', ambience: 'the sound of a place: rain, a street, a quiet room' };
  function addSoundItems(frame) {
    return ['dialog', 'sfx', 'music', 'ambience'].map((k) => ({ label: `${KIND_NAME[k]} at frame ${frame}`, hint: KIND_HINT[k], run: () => sound.add(k, frame) }));
  }
  function cueItems(cue) {
    const open = () => sound.edit(cue.id);
    return [{ label: 'Edit…', hint: 'the words, the length, the takes', run: open },
      { label: 'Make a take', hint: 'ask for a recording of it to listen to', run: () => sound.makeTake(cue) },
      { label: 'Listen to the approved take', hint: cue.take ? 'play it here' : 'there is none yet', disabled: !cue.take, run: () => import('./sound.js').then((m) => m.playTake(cue.take, { id: `cue:${cue.id}` })).catch((e) => ctx.toast(e.message, 'error')) },
      { sep: true }, { label: 'Delete', hint: 'remove it and its takes', run: () => sound.remove(cue) }];
  }
  // Moving a block by dragging: the frame it would start at (or, from its right end, how long it would be) is shown as it moves.
  function dragCue(x) {
    const d = cueDrag, shot = ctx.state.shot, df = Math.round((x - d.x0) / geo.ppf);
    if (!d.moved && Math.abs(x - d.x0) < 4) return false;
    d.moved = true;
    if (d.zone === 'end') {
      const max = Math.round((SECONDS[d.cue.kind]?.[1] || 30) * S.fps), length = clamp(d.end0 - d.start0 + df, 1, max);
      S.drag = { id: d.cue.id, start: d.start0, end: d.start0 + length, length };
    } else {
      const start = clamp(d.start0 + df, 0, Math.max(0, shot.duration - 1));
      S.drag = { id: d.cue.id, start, end: d.end0 + (start - d.start0), length: null };
    }
    return true;
  }
  function dragTip(e) {
    const g_ = S.drag, d = cueDrag;
    if (!g_ || !d) return;
    const f = S.fps;
    showTip(d.zone === 'end' ? { title: `Length ${g_.length} frames · ${(g_.length / f).toFixed(2)} s`, lines: ['Let go to ask for this length', 'Esc cancels'] }
      : { title: `Starts at frame ${g_.start} · ${(g_.start / f).toFixed(2)} s`, lines: ['Let go to move it here', 'Esc cancels'] }, e.clientX, e.clientY);
  }
  function endCue(e, cancelled) {
    const d = cueDrag;
    if (!d) return;
    cueDrag = null;
    const drag = S.drag;
    S.drag = null;
    hideTip();
    if (!d.moved) {   // a click, not a drag: the playhead goes where it was clicked
      if (!cancelled) { ctx.state.playing = false; ctx.setFrame(geo.clampFrame(geo.frameAt(local(e)[0]))); syncTransport(); }
    } else if (!cancelled && drag) {
      if (d.zone === 'end') { if (drag.length !== d.end0 - d.start0) sound.resize(d.cue, drag.length); } else if (drag.start !== d.start0) sound.move(d.cue, drag.start);
    }
    draw();
  }

  // Context menu and the selected-row toolbar ----------------------------------------------------------------
  // A block that moves: key it where it is at the playhead, or let go of it there when a character holds it.
  function objectItems(row) {
    const ob = row.object, f = ctx.state.frame, held = row.holds.find((h) => h.from < f && (h.to == null || f <= h.to));
    return [{ label: `Key it here, at frame ${f}`, hint: 'it stands where it is now at this frame, and moves between its keys', disabled: !!row.holds.find((h) => h.from <= f && (h.to == null || f <= h.to)), run: () => act.keyObject(ob, f) },
      { label: held ? `Let go of it here, at frame ${f}` : 'Let go of it here', hint: held ? 'the character’s hand lets go; the block stays where it is' : 'only while a character holds it', disabled: !held, run: () => act.releaseObject(ob, f) }];
  }

  function layerItems(row) {
    const items = [];
    const f = ctx.state.frame;
    if (row.type === 'cel') {
      const span = act.fillSpan(row, f);
      items.push({ label: row.byFrame.has(f) ? `Redraw key at frame ${f}` : `Draw key at frame ${f}`, hint: row.face ? `a new drawing of the ${row.layer.part} as this frame needs it` : 'a new key drawing of this pose', run: () => act.drawKey(row, f) },
        { label: `Review a sequence around frame ${f}`, hint: 'play the frames around it together and see what the numbers find in the drawings', run: () => ctx.showSequence({ layerId: row.layer.id, frame: f }) },
        row.face ? { label: `Plan the ${row.layer.part}`, hint: 'a drawing wherever the voice, a blink, an expression or the head’s turn changes it; one already drawn is shown again', run: () => act.planFace(row) }
          : { label: span ? `Fill in-betweens, frames ${span.start} → ${span.end}` : 'Fill in-betweens', hint: span ? `${span.count} slot${span.count === 1 ? '' : 's'} on ${cadenceName(span.step)}, middle first` : 'put the playhead between two drawings', disabled: !span || span.count < 1, run: () => act.fillInbetweens(row, f) },
        { sep: true },
        ...[1, 2, 3].map((n) => ({ label: `Draw on ${cadenceName(n)}${row.layer.step === n ? '  ✓' : ''}`, hint: n === 1 ? 'every frame' : `every ${n === 2 ? '2nd' : '3rd'} frame`, run: () => act.setCadence(row.layer, n) })));
      const odd = outdatedList(ctx.state.frames, { layerId: row.id }).filter((d) => !d.redrawing);   // drawings made from something that has since changed
      if (odd.length) items.push({ sep: true }, { label: `Redraw outdated drawings (${odd.length})`, hint: 'new attempts of the drawings of this layer that are out of date', run: () => redrawOutdated(ctx, { layerId: row.id }) });
    }
    if (row.layer) {
      if (items.length) items.push({ sep: true });
      items.push({ label: row.layer.visible === false ? 'Show layer' : 'Hide layer', run: () => act.setVisible(row.layer, row.layer.visible === false) });
    }
    return items;
  }

  let selSig = '';
  function syncSelection() {
    const sel = ctx.state.selection, f = ctx.state.frame;
    const row = M.rows.find((r) => r.type === 'cel' && S.isSelected(r));
    const span = row ? act.fillSpan(row, f) : null;
    const jobId = row ? jobAt(row, f) : null;   // the job behind the frame under the playhead: the one drawing it now, or the one that drew it
    const odd = row ? outdatedList(ctx.state.frames, { layerId: row.id }).filter((d) => !d.redrawing).length : 0;   // its drawings that are out of date
    const sig = JSON.stringify([row?.id, row?.layer.name, row?.layer.step, f, span, row?.byFrame.has(f), row?.layer.step, jobId, odd]);
    if (sig === selSig) return;
    selSig = sig;
    if (!row) { selBox.replaceChildren(); return; }
    const mk = (ico, label, title, onclick, disabled) => el('button', { type: 'button', class: 'tl-act', title, disabled: !!disabled, onclick, onmousedown: (e) => e.preventDefault() }, icon(ico, 14), el('span', {}, label));
    const step = row.layer.step || 2;
    selBox.replaceChildren(...[   // (a button that is not there is left out: replaceChildren would write null as a word)
      el('span', { class: 'tl-sel-name', title: 'The selected drawing layer' }, row.layer.name),
      mk('pencil', row.byFrame.has(f) ? `Redraw key at f${f}` : `Draw key at f${f}`, 'Ask the image worker for a key drawing of the pose at the playhead', () => act.drawKey(row, f)),
      row.face ? mk('fill', `Plan the ${row.layer.part}`, `Ask for a ${row.layer.part} drawing wherever the voice, a blink, an expression or the head's turn changes it; a drawing already made for the same shape is shown again, so only the new shapes are drawn`, () => act.planFace(row))
        : mk('fill', span ? `Fill in-betweens f${span.start} → f${span.end}` : 'Fill in-betweens', span ? `Plan ${span.count} in-betweens between the drawings before and after the playhead, middle first (${cadenceName(step)})` : 'Put the playhead between two drawings of this layer', () => act.fillInbetweens(row, f), !span || span.count < 1),
      mk('eye', 'What the model sees', jobId ? `Everything the image model is given for the drawing at frame ${f}: the pictures, in order, and the words, explained` : `Nothing was drawn for frame ${f}, so the image model was given nothing. Click a frame in the strip that has a drawing, or draw a key here first.`, () => ctx.showModelSees(jobId), !jobId),
      odd ? mk('redo', `Redraw outdated (${odd})`, `Ask for a new attempt of the ${odd} drawing${odd === 1 ? '' : 's'} of this layer that ${odd === 1 ? 'was' : 'were'} made from something that has since changed (the pose or the camera at ${odd === 1 ? 'its' : 'their'} frame, a neighbouring key that was redrawn, the model sheet). The old ones stay until a new one is approved.`, () => redrawOutdated(ctx, { layerId: row.id })) : null,
      el('div', { class: 'tl-seg', title: 'How often a new drawing is made' }, [1, 2, 3].map((n) => el('button', { type: 'button', class: step === n ? 'on' : '', title: `On ${cadenceName(n)}: ${cadenceHint(n)}`, onclick: () => act.setCadence(row.layer, n), onmousedown: (e) => e.preventDefault() }, cadenceName(n))))].filter(Boolean));
  }

  // Transport ---------------------------------------------------------------------------------------------------
  function syncTransport() {
    const s = ctx.state, shot = s.shot, fps = shot?.fps || 24;
    playBtn.replaceChildren(icon(s.playing ? 'pause' : 'play'));
    playBtn.title = s.playing ? 'Pause (Space)' : 'Play (Space)';
    playBtn.classList.toggle('on', !!s.playing);
    loopBtn.classList.toggle('on', loop); loopBtn.setAttribute('aria-pressed', String(loop));
    const sc = ctx.sceneDoc(), playingScene = !!(s.playing && s.scenePlay);
    if (!s.playing && s.scenePlay) ctx.scenePlayer.stop();   // something else stopped playback: the scene player lets go of what it loaded
    sceneBtn.hidden = !sc;
    sceneBtn.classList.toggle('on', playingScene);
    sceneBtn.querySelector('span').textContent = playingScene ? 'Stop scene' : 'Play scene';
    sceneBtn.title = playingScene ? 'Stop playing the scene' : 'Play the whole scene through its cuts, switching cameras where you cut, from the playhead. The live camera shows in the picture and in Rig & staging';
    timecode.title = sc ? 'Scene frame · seconds into the scene / scene length, then the open shot’s own frame @ frames per second' : 'Frame · seconds into the shot / shot length @ frames per second';
    if (!shot) timecode.textContent = 'No shot';
    else if (sc) timecode.textContent = `scene f ${s.frame + geo.origin} · ${((s.frame + geo.origin) / fps).toFixed(2)} s / ${(sc.duration / fps).toFixed(2)} s · shot f ${s.frame} @ ${fps} fps`;
    else timecode.textContent = `f ${s.frame} · ${(s.frame / fps).toFixed(2)} s / ${(shot.duration / fps).toFixed(2)} s @ ${fps} fps`;
    muteBtn.replaceChildren(icon(s.muted ? 'soundoff' : 'sound'));
    muteBtn.classList.toggle('on', !s.muted); muteBtn.setAttribute('aria-pressed', String(!s.muted));
    muteBtn.title = s.muted ? 'Sound is muted during playback (click to hear it)' : 'Sound plays with the picture (click to mute)';
  }
  function togglePlay() {
    const s = ctx.state;
    if (!s.shot) return;
    if (s.scenePlay && s.playing) { ctx.scenePlayer.stop(); syncTransport(); return; }   // Space pauses a scene being played too
    s.scenePlay = false;
    if (!s.playing && s.frame >= s.shot.duration - 1) ctx.setFrame(0);
    s.playing = !s.playing;
    ctx.emit('playing', s.playing);
    syncTransport();
  }
  async function playScene() {
    const s = ctx.state;
    if (s.scenePlay && s.playing) { ctx.scenePlayer.stop(); syncTransport(); return; }
    if (s.playing) { s.playing = false; ctx.emit('playing', false); }
    closeMenu(); hideTip();
    sceneBtn.disabled = true;
    await ctx.scenePlayer.start();   // loads every shot of the scene first, so the cuts switch pictures at once
    sceneBtn.disabled = false;
    syncTransport();
  }
  const step = (n) => { ctx.state.playing = false; ctx.setFrame(ctx.state.frame + n); syncTransport(); };

  // Keep the playhead in view (frames are the shot's own; the axis is the scene's).
  function ensureVisible(f) {
    if (scrub || !geo.viewW) return;
    const x = geo.x(f);
    if (x < 24 || x + geo.ppf > geo.viewW - 24) scroller.scrollLeft = Math.max(0, PAD + (f + geo.origin) * geo.ppf - geo.viewW * 0.25);
  }
  // The playhead to wherever the pointer is: in this shot, or (in a scene) across a cut, into the shot that holds that stretch.
  function scrubTo(x) {
    if (M.scene) {
      const sf = Math.max(0, Math.min(geo.span - 1, geo.axisAt(x)));
      if (sf - geo.origin >= 0 && sf - geo.origin < geo.duration) ctx.setFrame(sf - geo.origin);
      else ctx.sceneOps.gotoSceneFrame(sf);
    } else ctx.setFrame(geo.clampFrame(geo.frameAt(x)));
  }

  // Pointer interaction on the canvas ------------------------------------------------------------------------------
  const local = (e) => { const r = canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  const openNote = (id) => { ctx.showTab('right', 'notes'); ctx.select('noteId', id); };

  canvas.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 || !ctx.state.shot) return;
    closeMenu(); hideTip();
    const [x, y] = local(e);
    const hit = hitTest(M, geo, x, y, S.noteHits);
    if (S.selectedCue && !(hit.area === 'row' && hit.cue?.id === S.selectedCue)) { S.selectedCue = null; draw(); }
    if (hit.area === 'row' && hit.cue && !e.shiftKey) {   // a sound block: drag to move it (its right end: to change its length), double-click to edit
      S.selectedCue = hit.cue.id;
      cueDrag = { cue: hit.cue, placed: hit.placed, zone: hit.zone, x0: x, start0: hit.placed.a, end0: hit.placed.b, moved: false };
      canvas.setPointerCapture(e.pointerId);
      draw();
      return;
    }
    if (e.shiftKey && (hit.area === 'ruler' || hit.area === 'row')) {   // select a range of frames: shift-drag, or shift-click to extend
      if (hit.area === 'row') selectRow(hit.row);
      range.down(geo.clampFrame(geo.frameAt(x)), hit.area === 'row' ? hit.row.layer?.id || null : null);
      canvas.setPointerCapture(e.pointerId);
      return;
    }
    if (hit.area === 'row' && hit.titlePart && !e.shiftKey) {   // a title's bar: the ends retime it, the middle moves it
      selectRow(hit.row);
      const t = hit.row.layer.title;
      titleDrag = { id: hit.row.id, layer: hit.row.layer, part: hit.titlePart, x, scroll0: geo.scrollX, span0: { start: t.start, end: t.end }, frame: geo.clampFrame(geo.frameAt(x)), pointer: e.pointerId, moved: false };
      S.titleDrag = { id: hit.row.id, span: { ...titleDrag.span0 } };
      ctx.state.playing = false;
      canvas.setPointerCapture(e.pointerId);
      syncTransport(); draw();
      return;
    }
    if (hit.area === 'ruler' && hit.note) { openNote(hit.note); if (hit.notePin) return; }   // a note's band selects it and still moves the playhead
    if (hit.area === 'row') {
      selectRow(hit.row);
      // The Cuts row: the edge between two cuts moves; a click on a cut (not a drag) opens the menu of cameras for it, on release.
      if (hit.row.type === 'cuts' && hit.edge) {
        S.cutDrag = { index: hit.edge.index, to: hit.edge.at, from: hit.edge.at };
        canvas.setPointerCapture(e.pointerId); hideTip(); draw();
        return;
      }
      cutClick = hit.row.type === 'cuts' && hit.cut ? { index: hit.cut.index, x, y, cx: e.clientX, cy: e.clientY, moved: false } : null;
      if (hit.diamond) {
        if (e.altKey) { act.deleteKey(hit.diamond, hit.row); return; }
        ctx.state.playing = false; jumpTo(hit.diamond.f); syncTransport(); return;
      }
      const job = hit.strip && hit.strip.job_id;   // a cell of the frame strip: its frame, and the job behind it
      if (job && ctx.state.selection.jobId !== job) ctx.select('jobId', job);
      if (job && hit.strip.state === 'review') ctx.emit('review-cell', { job_id: job, frame: hit.frame });   // an "In review" frame: the Composite view shows it in place (stage-review.js)
    }
    ctx.state.playing = false;
    scrub = { id: e.pointerId };
    canvas.setPointerCapture(e.pointerId);
    scrubTo(x);
    syncTransport();
  });
  let cutClick = null;
  // A shot frame: here, or (in a scene) in whichever shot holds it.
  const jumpTo = (f) => { if (M.scene && (f < 0 || f >= geo.duration)) ctx.sceneOps.gotoSceneFrame(f + geo.origin); else ctx.setFrame(f); };

  canvas.addEventListener('pointermove', (e) => {
    const [x, y] = local(e);
    if (cueDrag) {
      if (!e.buttons) { endCue(e, true); return; }
      if (x < 30) scroller.scrollLeft -= 14; else if (x > geo.viewW - 30) scroller.scrollLeft += 14;
      if (dragCue(x)) { dragTip(e); draw(); }
      return;
    }
    if (titleDrag && titleDrag.pointer === e.pointerId) {
      if (!e.buttons) { endTitleDrag(false); return; }
      if (x < 30) scroller.scrollLeft -= 14; else if (x > geo.viewW - 30) scroller.scrollLeft += 14;
      if (Math.abs(x - titleDrag.x) > 2) titleDrag.moved = true;
      const travel = (x + geo.scrollX) - (titleDrag.x + titleDrag.scroll0);   // the pointer's travel over the frames, scrolling included
      const span = retime(titleDrag.span0, titleDrag.part, travel / geo.ppf, geo.duration);
      S.titleDrag.span = span; draw();
      showTip({ title: `${titleDrag.layer.name}`, lines: [`${(span.start / S.fps).toFixed(2)} s to ${(span.end / S.fps).toFixed(2)} s · frames ${span.start}–${span.end}`] }, e.clientX, e.clientY);
      return;
    }
    if (range.dragging() && !e.buttons) { range.up(); return; }   // the button was let go where no pointerup reached us
    if (S.cutDrag) {   // a cut point follows the pointer, one frame at a time; nothing is sent until it is let go
      if (x < 30) scroller.scrollLeft -= 14; else if (x > geo.viewW - 30) scroller.scrollLeft += 14;
      const to = Math.round((x + geo.scrollX - PAD) / geo.ppf);
      if (to !== S.cutDrag.to) { S.cutDrag.to = to; draw(); }
      return;
    }
    if (cutClick && Math.hypot(x - cutClick.x, y - cutClick.y) > 4) cutClick.moved = true;
    if (range.dragging() || scrub) {
      if (x < 30) scroller.scrollLeft -= 14; else if (x > geo.viewW - 30) scroller.scrollLeft += 14;
      if (scrub) scrubTo(x); else range.move(geo.clampFrame(geo.frameAt(x)));
      return;
    }
    const hit = hitTest(M, geo, x, y, S.noteHits);
    const key = JSON.stringify([hit.area, hit.row?.id, hit.frame, hit.diamond && [hit.diamond.kind, hit.diamond.f], hit.drawing?.id, hit.note, !!hit.strip, hit.cut?.index, hit.edge?.index, hit.gap, hit.cue?.id, hit.zone, hit.beat]);
    if (key !== S.hoverKey) {
      S.hoverKey = key;
      S.hover = hit.area === 'row' ? { row: hit.row, frame: hit.frame, diamond: hit.diamond, drawing: hit.drawing, strip: !!hit.strip, cx: hit.diamond ? geo.cx(hit.diamond.f) : 0, cut: hit.cut, edge: hit.edge, gap: hit.gap, cue: hit.cue?.id } : null;
      draw();
    }
    canvas.style.cursor = e.shiftKey && (hit.area === 'ruler' || hit.area === 'row') ? 'crosshair' : hit.titlePart === 'move' ? 'grab' : hit.titlePart ? 'ew-resize' : hit.cue ? (hit.zone === 'end' ? 'ew-resize' : 'grab') : hit.edge ? 'ew-resize' : hit.diamond || hit.note || hit.cut ? 'pointer' : 'default';
    showTip(describe(hit, M, ctx.state), e.clientX, e.clientY);
  });
  // A title's bar was let go: save the new frames (nothing to save when it was only clicked).
  function endTitleDrag(commit) {
    const d = titleDrag;
    if (!d) return;
    titleDrag = null; S.titleDrag = null; hideTip();
    const span = d.finalSpan || retime(d.span0, d.part, 0, geo.duration);
    if (commit && !d.moved) ctx.setFrame(d.frame);   // only clicked: the playhead goes there
    else if (commit && (span.start !== d.span0.start || span.end !== d.span0.end)) act.retimeTitle(d.layer, span);
    draw();
  }
  const endScrub = (e) => {
    if (cueDrag) { endCue(e, e?.type === 'pointercancel'); return; }
    if (titleDrag && (!e || titleDrag.pointer === e.pointerId)) {
      titleDrag.finalSpan = S.titleDrag?.span;
      endTitleDrag(e?.type === 'pointerup');
      return;
    }
    if (S.cutDrag) {
      const d = S.cutDrag;
      S.cutDrag = null; draw();
      if (e?.type === 'pointerup' && d.to !== d.from) ctx.sceneOps.moveCut(d.index, d.to);
    } else if (cutClick && !cutClick.moved && e?.type === 'pointerup') cutMenu(ctx, theme || readTheme(canvas), cutClick.index, cutClick.cx, cutClick.cy);
    cutClick = null; scrub = null; range.up();
  };
  canvas.addEventListener('pointerup', endScrub);
  canvas.addEventListener('pointercancel', endScrub);
  canvas.addEventListener('pointerleave', () => { hideTip(); if (S.hover) { S.hover = null; S.hoverKey = ''; draw(); } });
  canvas.addEventListener('dblclick', (e) => {
    const [x, y] = local(e);
    const hit = hitTest(M, geo, x, y, S.noteHits);
    if (hit.row?.type === 'sound') {   // on a sound: edit it; on an empty stretch of a lane: add one there
      if (hit.cue) sound.edit(hit.cue.id); else if (!hit.outside) sound.add(hit.row.lane.add, hit.frame);
      return;
    }
    const job = hit.row?.type === 'cel' && !hit.diamond ? jobAt(hit.row, hit.frame) : null;
    if (job) act.openInReview({ job_id: job });
  });
  canvas.addEventListener('contextmenu', (e) => {
    e.preventDefault();
    const [x, y] = local(e);
    const hit = hitTest(M, geo, x, y, S.noteHits);
    if (hit.area !== 'row') return;
    if (hit.row.type === 'cuts') { if (hit.cut) cutMenu(ctx, theme || readTheme(canvas), hit.cut.index, e.clientX, e.clientY); return; }
    if (hit.row.type === 'sound') {
      if (hit.cue) S.selectedCue = hit.cue.id;
      draw();
      showMenu(hit.cue ? cueItems(hit.cue) : addSoundItems(hit.frame), e.clientX, e.clientY, hit.cue ? hit.cue.label : `${hit.row.lane.title} · frame ${hit.frame}`);
      return;
    }
    selectRow(hit.row);
    if (!hit.outside) { ctx.state.playing = false; ctx.setFrame(hit.frame); }
    const items = hit.row.type === 'object' ? objectItems(hit.row) : layerItems(hit.row);
    if (hit.diamond) items.unshift({ label: 'Delete this key', hint: 'same as Alt-click', run: () => act.deleteKey(hit.diamond, hit.row) }, { sep: true });
    const job = hit.row.type === 'cel' && !hit.diamond ? jobAt(hit.row, hit.frame) : null;
    if (job) items.push({ sep: true }, { label: 'What the model sees', hint: 'the pictures and words the image model is given', run: () => ctx.showModelSees(job) },
      { label: 'Show this drawing in Review', run: () => act.openInReview({ job_id: job }) });
    else if (hit.row.type === 'layer' && hit.row.job) items.push({ sep: true }, { label: 'What the model sees', hint: 'for the background picture', run: () => ctx.showModelSees(hit.row.job.id) });
    const title = hit.row.layer ? `${hit.row.layer.name} · frame ${hit.frame}` : hit.row.object ? `${hit.row.object.name} · frame ${hit.frame}` : `frame ${hit.frame}`;
    if (items.length) showMenu(items, e.clientX, e.clientY, title);
  });

  // Keyboard: Space plays, arrows and , . step, Home/End jump. Ignored while typing or in a dialog.
  const modalOpen = () => (document.getElementById('modal-root')?.children.length || 0) > 0;
  const typing = (e) => {
    const t = e.target, tag = t?.tagName;
    if (!tag) return false;
    if (tag === 'TEXTAREA' || tag === 'SELECT' || t.isContentEditable) return true;
    return tag === 'INPUT' && !(t.type === 'range' && e.key === ' ');
  };
  document.addEventListener('keydown', (e) => {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || typing(e) || modalOpen() || !ctx.state.shot) return;
    if (e.key === 'Escape' && cueDrag) { endCue(e, true); e.preventDefault(); return; }
    const big = e.shiftKey ? S.fps : 1;
    if (e.key === ' ') togglePlay();
    else if (e.key === 'ArrowLeft' || e.key === ',' || e.key === '<') step(-big);
    else if (e.key === 'ArrowRight' || e.key === '.' || e.key === '>') step(big);
    else if (e.key === 'Home') ctx.setFrame(0);
    else if (e.key === 'End') ctx.setFrame(1e9);
    else if (e.key === 'Escape' && S.cutDrag) { S.cutDrag = null; draw(); }   // let go of a cut point: it stays where it was
    else if (e.key === 'Escape' && S.range) range.clear();
    else return;
    e.preventDefault();
  });
  document.addEventListener('keyup', (e) => { if (e.key === ' ' && !typing(e) && !modalOpen()) e.preventDefault(); });

  // Shared state ---------------------------------------------------------------------------------------------------
  ctx.on('frame', (f) => {
    range.follow(f);
    syncTransport(); syncSelection(); draw();
    if (ctx.state.playing && !ctx.state.scenePlay && !loop && f >= (ctx.state.shot?.duration || 1) - 1) { ctx.state.playing = false; ctx.emit('playing', false); syncTransport(); }
    ensureVisible(f);
  });
  ctx.on('shot', rebuild);
  ctx.on('scene', rebuild);   // the cuts or a camera's keys changed
  ctx.on('drawings', rebuild);
  ctx.on('jobs', rebuild);
  ctx.on('frames', () => {   // only the strips changed: no need to rebuild the row headers
    let heads = false;   // a layer's header says how many of its drawings are out of date
    for (const r of M.rows) {
      if (r.type !== 'cel') continue;
      const next = ctx.state.frames?.[r.id] || null;
      if (Object.keys(r.fs?.outdated || {}).length !== Object.keys(next?.outdated || {}).length) heads = true;
      r.fs = next;
    }
    if (heads) buildHeads();
    syncSelection(); keepAnimating(); rangeAct.update(); draw();
  });
  ctx.on('notes', () => { S.notes = ctx.state.notes || []; draw(); });
  ctx.on('audio', () => { if (!cueDrag) rebuild(); });   // a cue, a take or a voice changed: the sound rows
  ctx.on('mute', syncTransport);
  onDecoded(() => draw());   // a take finished decoding: its waveform can be drawn
  ctx.on('select', ({ kind } = {}) => { if (kind === 'cameraId') { rebuild(); return; } buildHeads(); syncSelection(); draw(); });   // another camera picked: the camera row holds its keys
  ctx.on('tab', draw);
  setInterval(() => { if (!document.hidden) syncTransport(); }, 400);   // another module may start or stop playback
  matchMedia('(prefers-color-scheme: dark)').addEventListener?.('change', () => { theme = null; draw(); });
  new MutationObserver(() => { theme = null; draw(); }).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  window.addEventListener('resize', () => { theme = null; layout(); });
  ctx.timeline = { geo, canvas, scroller, get model() { return M; } };   // for debugging and scripted checks of the interface
  // Dev hook for screenshots: #sound=2 opens the editor of the third sound of the shot (by start), #sound=add-dialog (add-sfx,
  // add-music, add-ambience) a new one at the playhead.
  const hp = new URLSearchParams(location.hash.slice(1));
  if (hp.has('sound')) {
    let fired = false;
    ctx.on('audio', (a) => {
      if (fired || !a?.cues) return;
      fired = true;
      setTimeout(() => {
        const v = hp.get('sound');
        if (v.startsWith('add-')) sound.add(v.slice(4), ctx.state.frame); else if (a.cues[Number(v)]) sound.edit(a.cues[Number(v)].id);
      }, 400);
    });
  }
  // Dev hook for screenshots: #range=4-9 selects those frames on the selected drawing layer, as a shift-drag would.
  const sel = /^(\d+)-(\d+)$/.exec(hp.get('range') || '');
  if (sel) {
    ctx.on('shot', () => {
      if (S.range || !ctx.state.shot || +sel[2] >= ctx.state.shot.duration) return;
      const cel = ctx.state.shot.layers.find((l) => l.kind === 'cel');
      S.range = { start: +sel[1], end: +sel[2], primary: Math.round((+sel[1] + +sel[2]) / 2), layerId: cel?.id || null };
      ctx.state.range = S.range; ctx.emit('range', S.range); rangeAct.update(); draw();
    });
  }
  rebuild();
}
