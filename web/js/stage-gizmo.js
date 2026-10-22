// Click-to-select and the transform gizmo of the Composite tab.
//
// Select: a click on the picture selects the topmost visible, unlocked layer that has pixels under the pointer (the hit tests
// of compositor-hit.js read the layers where the compositor drew them), the same selection the timeline and the Shot tab use.
// Transform: the selected layer gets a box (its bounding quad as it is drawn this frame, camera move and parallax included) with
// handles. Drag inside to move, a corner to scale (both axes together, Shift: each on its own), an edge to stretch one axis
// (Ctrl: skew), the dot above to rotate (Shift: 15 degree steps); Alt works about the center, Shift while moving keeps a straight
// line, Esc cancels. While dragging the layer is only previewed here; on release each changed property is written as a key at
// the playhead (PUT .../layers/{id}/keys, one call per property), which is also what asks for the reason. A property that has no
// keys yet and is changed after frame 0 first gets a key at frame 0 with its old value, like the Key button in the Shot tab,
// so the frames before the playhead do not change. The math is gizmo-math.js; nothing here touches Python.
import { el } from './ui.js';
import { pickAll, inside } from './compositor-hit.js';
import * as G from './gizmo-math.js';
import { isLocked } from './layer-lock.js';

const NS = 'http://www.w3.org/2000/svg';
const sv = (tag, attrs = {}, ...kids) => {
  const n = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  kids.forEach((c) => n.append(c));
  return n;
};
const REACH = 30;        // the rotate handle sits this many screen pixels beyond the top edge
const TOL = 3;           // picking tolerance, in screen pixels
const DRAG_AT = 3;       // pointer travel (screen pixels) before a press becomes a drag
const SIDE_MIN = 34;     // an edge shorter than this (screen pixels) gets no handle of its own
const CORNER_MIN = 12;   // nor do the corners of a box smaller than this
const HANDLES = [...G.CORNERS, ...G.EDGES];
const MODIFIERS = new Set(['Shift', 'Control', 'Alt', 'Meta']);
const f1 = (v) => Math.round(v * 10) / 10;
const num = (v, d = 1) => { const k = 10 ** d, r = Math.round(v * k) / k; return `${r < 0 ? '−' : ''}${Math.abs(r).toFixed(d)}`; };
const SHOWN = {
  x: ['X', (v) => num(v)], y: ['Y', (v) => num(v)],
  scale_x: ['W', (v) => `${num(v * 100)}%`], scale_y: ['H', (v) => `${num(v * 100)}%`],
  rotation: ['∠', (v) => `${num(v)}°`], skew_x: ['Skew X', (v) => `${num(v)}°`], skew_y: ['Skew Y', (v) => `${num(v)}°`],
};
// The resize cursor for a handle that sits in this direction from the center on the screen.
const CURSORS = ['ew-resize', 'nwse-resize', 'ns-resize', 'nesw-resize'];
const resizeCursor = (p, c) => CURSORS[Math.round((((Math.atan2(p[1] - c[1], p[0] - c[0]) * 180) / Math.PI + 360) % 180) / 45) % 4];
const easeNow = () => { try { return localStorage.getItem('animator.ease') || 'ease_in_out'; } catch { return 'ease_in_out'; } };

// host: {view() -> the stage viewport, enabled() -> whether the transform tools are on, geo() -> {x, y, s} (composition pixel (px, py)
// is at view pixel (x + px s, y + py s)), redraw() -> ask the stage to draw again}.
export function createGizmo(ctx, host) {
  const st = { rep: null, entry: null, sess: null, preview: null, busy: false, shown: false, sig: '' };
  const view = () => host.view();
  const compOf = (cx, cy) => { const r = view().getBoundingClientRect(), g = host.geo(); return [(cx - r.left - g.x) / g.s, (cy - r.top - g.y) / g.s]; };
  const layerOf = (id) => (ctx.state.shot?.layers || []).find((l) => l.id === id) || null;

  // ---- DOM: the box, the handles and the readout ----------------------------------------------------------------
  const under = sv('polygon', { class: 'gz-quad under' }), quad = sv('polygon', { class: 'gz-quad' });   // a dark line under the colored one, so it shows on any picture
  const stemUnder = sv('line', { class: 'gz-stem under' }), stem = sv('line', { class: 'gz-stem' });
  const hs = {};
  for (const name of [...HANDLES, 'rot']) {
    const rot = name === 'rot';
    const g = sv('g', { class: `stg-gz-h ${rot ? 'rot' : G.CORNERS.includes(name) ? 'corner' : 'edge'}`, 'data-h': name },
      sv('circle', { class: 'gz-hit', r: 10 }),
      rot ? sv('circle', { class: 'gz-dot', r: 5.5 }) : sv('rect', { class: 'gz-dot', x: -4.5, y: -4.5, width: 9, height: 9, rx: 1.6 }));
    g.addEventListener('pointerdown', (e) => pressHandle(e, name));
    hs[name] = g;
  }
  const svg = sv('svg', { class: 'stg-gz', 'aria-hidden': 'true' }, under, quad, stemUnder, stem, ...Object.values(hs));
  svg.style.display = 'none';
  const readout = el('div', { class: 'stg-gz-read', hidden: true, 'aria-live': 'off' });

  // ---- Showing the box ---------------------------------------------------------------------------------------
  // Called after every render with its report.
  function update(rep) {
    st.rep = rep;
    const shot = ctx.state.shot, selId = ctx.state.selection.layerId;
    const e = rep ? rep.layers.find((l) => l.id === selId && l.place && !l.blank) || null : null;
    st.entry = e;
    const show = !!(host.enabled() && shot && e && !ctx.state.playing);
    st.shown = show;
    svg.style.display = show ? '' : 'none';
    readout.hidden = !show;
    if (!show) { view().classList.remove('gz-over'); return; }
    const g = host.geo(), locked = isLocked(shot.id, selId);
    const X = ([x, y]) => [g.x + x * g.s, g.y + y * g.s];
    const sh = G.shape(e.place, e.place.v, REACH / g.s);
    const Q = sh.quad.map(X), P = Object.fromEntries(Object.entries(sh.pts).map(([k, p]) => [k, X(p)])), R = X(sh.rot);
    svg.classList.toggle('locked', locked);
    const pts = Q.map((p) => `${f1(p[0])},${f1(p[1])}`).join(' ');
    under.setAttribute('points', pts); quad.setAttribute('points', pts);
    const top = Math.hypot(Q[1][0] - Q[0][0], Q[1][1] - Q[0][1]), side = Math.hypot(Q[3][0] - Q[0][0], Q[3][1] - Q[0][1]);
    const tilt = (Math.atan2(Q[1][1] - Q[0][1], Q[1][0] - Q[0][0]) * 180) / Math.PI;
    const at = (name, p) => hs[name].setAttribute('transform', `translate(${f1(p[0])} ${f1(p[1])}) rotate(${f1(tilt)})`);
    for (const name of HANDLES) {
      const ok = !locked && (G.CORNERS.includes(name) ? Math.min(top, side) >= CORNER_MIN : (name === 'n' || name === 's' ? top : side) >= SIDE_MIN);
      hs[name].style.display = ok ? '' : 'none';
      if (!ok) continue;
      at(name, P[name]);
      hs[name].style.cursor = resizeCursor(P[name], P.c);
    }
    hs.rot.style.display = stem.style.display = stemUnder.style.display = locked ? 'none' : '';
    at('rot', R);
    for (const line of [stem, stemUnder]) { line.setAttribute('x1', f1(P.n[0])); line.setAttribute('y1', f1(P.n[1])); line.setAttribute('x2', f1(R[0])); line.setAttribute('y2', f1(R[1])); }
    paintReadout(e, locked);
  }

  // The numbers of the selected layer at this frame (the ones being dragged in amber), at the top of the picture.
  function paintReadout(e, locked) {
    const layer = layerOf(e.id), v = e.place.v, s = st.sess && st.sess.moved ? st.sess : null;
    const changed = new Set(s ? G.changed(s.v0, v).map(([p]) => p) : []);
    const props = ['x', 'y', 'scale_x', 'scale_y', 'rotation'];
    for (const p of ['skew_x', 'skew_y']) if (Math.abs(v[p]) >= 0.05 || changed.has(p)) props.push(p);
    const sig = JSON.stringify([layer?.name, locked, props.map((p) => [p, SHOWN[p][1](v[p]), changed.has(p)])]);
    if (sig !== st.sig) {
      st.sig = sig;
      readout.classList.toggle('locked', locked);
      readout.replaceChildren(el('b', { class: 'gz-name' }, layer?.name || 'Layer'),
        ...(locked ? [el('span', { class: 'gz-note' }, 'Locked — unlock it in the Layers palette to move it')]
          : props.map((p) => el('span', { class: `gz-cell${changed.has(p) ? ' chg' : ''}` }, el('i', {}, SHOWN[p][0]), SHOWN[p][1](v[p])))));
    }
  }

  // The cursor while the pointer is over the selected layer's box and nothing is happening.
  function hover(e) {
    if (st.sess || !st.shown) return;
    const en = st.entry;
    const over = !!en && !isLocked(ctx.state.shot.id, en.id) && inside([en.quad], ...compOf(e.clientX, e.clientY));
    view().classList.toggle('gz-over', over);
  }

  // ---- The shot as it looks while dragging -----------------------------------------------------------------------
  // The dragged values stand for the whole of this frame: the layer's keys are left out of the copy and its base takes the values.
  function preview(shot, f) {
    const p = st.preview;
    if (!p || !shot || shot.id !== p.shotId || f !== p.f) return shot;
    const i = shot.layers.findIndex((l) => l.id === p.layerId);
    if (i < 0) return shot;
    const l = shot.layers[i], t = l.transform || {}, keys = { ...(t.keys || {}) };
    for (const prop of G.PROPS) delete keys[prop];
    const layers = shot.layers.slice();
    layers[i] = { ...l, transform: { ...t, base: { ...(t.base || {}), ...p.values }, keys } };
    return { ...shot, layers };
  }

  // ---- Pressing ----------------------------------------------------------------------------------------------------
  function selectEntry(en) {
    const layer = layerOf(en.id);
    if (ctx.state.selection.layerId !== en.id) ctx.select('layerId', en.id);
    if (layer?.cast_id && ctx.state.selection.castId !== layer.cast_id) ctx.select('castId', layer.cast_id);
  }

  // A press on the picture. Returns true when it took the press (it selected a layer and may move it); false leaves it to the stage,
  // which pans and, on a plain click, clears the selection.
  function press(e) {
    const shot = ctx.state.shot, rep = st.rep;
    if (!host.enabled() || !shot || !rep || e.button !== 0) return false;
    if (st.busy || st.sess) return true;
    const p = compOf(e.clientX, e.clientY), tol = TOL / host.geo().s;
    const hits = pickAll(rep, p[0], p[1], tol, (en) => isLocked(shot.id, en.id));
    const selId = ctx.state.selection.layerId, list = rep.layers;
    const sel = list.find((l) => l.id === selId && l.place && !l.blank) || null;
    let target = hits[0] || null;
    if (hits.length && (e.ctrlKey || e.metaKey || e.altKey)) {   // the layer under the selected one, and on down
      const i = hits.findIndex((h) => h.id === selId);
      target = hits[(i + 1) % hits.length];
    } else if (sel && !isLocked(shot.id, sel.id) && inside([sel.quad], p[0], p[1])) {
      // inside the selected layer's box it is the one to move, unless a layer in front of it has pixels right there
      if (!(target && list.indexOf(target) > list.indexOf(sel))) target = sel;
    }
    if (!target) return false;
    if (ctx.state.playing) { ctx.state.playing = false; ctx.emit('playing', false); }
    selectEntry(target);
    start('move', e, target, null);
    return true;
  }

  function pressHandle(e, name) {
    e.stopPropagation();
    if (e.button !== 0 || st.busy || st.sess || !st.entry || isLocked(ctx.state.shot.id, st.entry.id)) return;
    e.preventDefault();
    start(name === 'rot' ? 'rotate' : 'scale', e, st.entry, name === 'rot' ? null : name);
  }

  // ---- Dragging ------------------------------------------------------------------------------------------------------
  function start(kind, e, entry, handle) {
    const g = G.begin(entry.place, compOf(e.clientX, e.clientY));
    if (!g) return;
    st.sess = {
      id: e.pointerId, kind, handle, layerId: entry.id, shotId: ctx.state.shot.id, f: ctx.state.frame, g, v0: { ...entry.place.v }, v1: null,
      cx: e.clientX, cy: e.clientY, lx: e.clientX, ly: e.clientY, moved: false,
      cursor: handle ? hs[handle].style.cursor : kind === 'move' ? 'move' : 'grabbing',
    };
    try { view().setPointerCapture(e.pointerId); } catch { /* the pointer is gone */ }
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onCancel);
    window.addEventListener('keydown', onKey, true);
    window.addEventListener('keyup', onKey, true);
  }
  function stop() {
    window.removeEventListener('pointermove', onMove);
    window.removeEventListener('pointerup', onUp);
    window.removeEventListener('pointercancel', onCancel);
    window.removeEventListener('keydown', onKey, true);
    window.removeEventListener('keyup', onKey, true);
    const v = view();
    v.classList.remove('gz-drag'); v.style.cursor = '';
    st.sess = null;
  }

  // Work out the values for the pointer at client (x, y) with the modifier keys of `ev`, and preview them.
  function solve(ev, x, y) {
    const s = st.sess;
    s.lx = x; s.ly = y;
    if (!s.moved) {
      if (Math.hypot(x - s.cx, y - s.cy) < DRAG_AT) return;
      s.moved = true;
      view().classList.add('gz-drag'); view().style.cursor = s.cursor;
    }
    const now = compOf(x, y);
    let v1;
    if (s.kind === 'move') v1 = G.move(s.g, now, { axis: ev.shiftKey });
    else if (s.kind === 'rotate') v1 = G.rotate(s.g, now, { snap: ev.shiftKey });
    else if (ev.ctrlKey && G.EDGES.includes(s.handle)) v1 = G.skew(s.g, s.handle, now);
    else v1 = G.scale(s.g, s.handle, now, { free: ev.shiftKey, center: ev.altKey });
    s.v1 = v1;
    st.preview = { shotId: s.shotId, layerId: s.layerId, f: s.f, values: v1 };
    host.redraw();
  }
  function onMove(ev) { if (st.sess && ev.pointerId === st.sess.id) solve(ev, ev.clientX, ev.clientY); }
  function onUp(ev) {
    const s = st.sess;
    if (!s || ev.pointerId !== s.id) return;
    stop();
    if (!s.moved || !s.v1) { st.preview = null; host.redraw(); return; }   // a click: the layer is selected, nothing changed
    commit(s);
  }
  function abort() {
    if (!st.sess) return;
    stop();
    st.preview = null;
    host.redraw();
  }
  function onCancel(ev) { if (st.sess && ev.pointerId === st.sess.id) abort(); }
  function onKey(ev) {
    const s = st.sess;
    if (!s) return;
    if (ev.type === 'keydown' && ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); abort(); return; }
    if (MODIFIERS.has(ev.key)) { if (s.moved) solve(ev, s.lx, s.ly); return; }   // Shift, Ctrl or Alt pressed or let go mid-drag
    ev.stopPropagation();   // no frame stepping, play or other shortcuts while the layer is held
  }

  // Write what the drag changed as keys at the playhead, then let the studio's answer replace the preview.
  async function commit(s) {
    const shot = ctx.state.shot, layer = shot && shot.id === s.shotId ? layerOf(s.layerId) : null;
    const changes = G.changed(s.v0, s.v1);
    if (!layer || !changes.length) { st.preview = null; host.redraw(); return; }
    st.busy = true;
    const url = `/api/shots/${shot.id}/layers/${layer.id}/keys`, keys = layer.transform?.keys || {}, anchored = [];
    try {
      for (const [prop, v] of changes) {
        const track = keys[prop] || [];
        if (!track.length && s.f > 0) {   // first keys on this property: frame 0 keeps the old value, so only the frames after it change
          await ctx.api.put(url, { prop, f: 0, v: s.v0[prop], ease: easeNow() });
          anchored.push(prop);
        }
        await ctx.api.put(url, { prop, f: s.f, v, ease: track.find((k) => k.f === s.f)?.ease || easeNow() });
      }
      if (anchored.length) ctx.toast(`Keyed ${changes.map(([p]) => p).join(', ')} at frame ${s.f}: frame 0 holds the starting value`, 'ok', 4500);
    } catch (e) {
      ctx.toast(e.message || String(e), 'error', 6000);
    } finally {
      await ctx.refresh('shot');
      st.preview = null; st.busy = false;
      host.redraw();
    }
  }

  return { svg, readout, update, press, hover, preview, abort, active: () => !!st.sess || st.busy, shown: () => st.shown };
}
