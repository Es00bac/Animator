// Moving and resizing a drawing in the shot (docs/design.md "Reviewing in the shot": "Placement fix"). The drawing is fine but sits
// in the wrong place or at the wrong size: drag it, drag a corner of what it draws to resize it (Shift: stretch freely, Alt: about
// the middle), arrow keys nudge it. The result is that drawing's window of the shot frame, the very `placement` registration set:
// stored on a drawing waiting for review (used when it is approved) or, with the person's reason, on an approved one. No model.
// The drag is previewed by handing the compositor the new window (review-model.js withCandidates `moved`), so it is drawn through the
// layer's own transform, camera move and carry; the handles are worked out through the matrix the compositor drew the layer with.
import { el } from './ui.js';
import { api } from './api.js';
import { applyM, invert } from './compositor-hit.js';
import * as RM from './review-model.js';

const NS = 'http://www.w3.org/2000/svg';
const sv = (tag, attrs = {}, ...kids) => { const n = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v); kids.forEach((c) => n.append(c)); return n; };
const f1 = (v) => Math.round(v * 10) / 10;

export function createPlace(ctx, host, env) {
  const S = { on: false, t: null, rect0: null, rect: null, drag: null, cf: [0, 0, 1, 1] };
  const under = sv('polygon', { class: 'gz-quad under' }), quad = sv('polygon', { class: 'gz-quad stp' });
  const hit = sv('polygon', { class: 'stp-hit' });
  const handles = Object.fromEntries(RM.CORNERS.map((h) => {
    const g = sv('g', { class: 'stg-gz-h corner stp', 'data-h': h }, sv('circle', { class: 'gz-hit', r: 11 }), sv('rect', { class: 'gz-dot', x: -4.5, y: -4.5, width: 9, height: 9, rx: 1.6 }));
    g.addEventListener('pointerdown', (e) => press(e, h));
    return [h, g];
  }));
  const svg = sv('svg', { class: 'stg-gz stg-stp', 'aria-hidden': 'true' }, hit, under, quad, ...Object.values(handles));
  svg.style.display = 'none';
  hit.addEventListener('pointerdown', (e) => press(e, 'move'));
  const head = el('div', { class: 'stg-rgn-head' });
  const keep = el('button', { type: 'button', class: 'stg-btn primary', title: 'Keep the drawing where it is now (Enter)', onclick: () => commit() }, 'Keep this place');
  const reset = el('button', { type: 'button', class: 'stg-btn', title: 'Put it back where it was', onclick: () => { S.rect = [...S.rect0]; changed(); } }, 'Put it back');
  const cancel = el('button', { type: 'button', class: 'stg-btn ghost', title: 'Leave it as it was (Esc)', onclick: () => close(false) }, 'Cancel');
  const panel = el('div', { class: 'stg-rgn-panel stg-stp-panel', hidden: true }, head,
    el('p', { class: 'p-hint' }, 'Drag the drawing to move it, drag a corner to resize it (Shift stretches, Alt works about the middle); the arrow keys nudge it. The drawing itself is not redrawn.'),
    el('div', { class: 'stg-rgn-go' }, keep, reset, el('span', { class: 'spacer' }), cancel));

  const geo = () => host.geo();
  const toPicture = (e, M) => {
    const r = host.view().getBoundingClientRect(), g = geo(), inv = invert(M);
    return inv ? applyM(inv, (e.clientX - r.left - g.x) / g.s, (e.clientY - r.top - g.y) / g.s) : null;
  };
  const changed = () => { env.moved({ ...(S.t.kind === 'candidate' ? { job_id: S.t.job_id } : { drawing_id: S.t.drawing_id }), placement: RM.rounded(S.rect) }); paint(env.R.rep); };

  function press(e, what) {
    const en = env.entryFor(S.t);
    if (!S.on || !en || e.button !== 0) return;
    e.stopPropagation(); e.preventDefault();
    const q = toPicture(e, en.M);
    if (!q) return;
    S.drag = { id: e.pointerId, what, q0: q, rect0: [...S.rect], M: en.M };
    svg.setPointerCapture?.(e.pointerId);
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', up);
    window.addEventListener('pointercancel', up);
  }
  function move(e) {
    const d = S.drag;
    if (!d || e.pointerId !== d.id) return;
    const q = toPicture(e, d.M);
    if (!q) return;
    if (d.what === 'move') {
      let dx = q[0] - d.q0[0], dy = q[1] - d.q0[1];
      if (e.shiftKey) { if (Math.abs(dx) >= Math.abs(dy)) dy = 0; else dx = 0; }
      S.rect = RM.movedRect(d.rect0, dx, dy);
    } else S.rect = RM.scaledRect(d.rect0, S.cf, d.what, q, { uniform: !e.shiftKey, center: e.altKey });
    changed();
  }
  function up(e) {
    if (!S.drag || e.pointerId !== S.drag.id) return;
    S.drag = null;
    window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up); window.removeEventListener('pointercancel', up);
  }

  function paint() {
    if (!S.on) { svg.style.display = 'none'; return; }
    const en = env.entryFor(S.t);
    if (!en) { svg.style.display = 'none'; return; }
    svg.style.display = '';
    const g = geo(), X = ([x, y]) => { const [cx, cy] = applyM(en.M, x, y); return [g.x + cx * g.s, g.y + cy * g.s]; };
    const pts = RM.contentCorners(S.rect, S.cf).map(X);
    const p = pts.map((q) => `${f1(q[0])},${f1(q[1])}`).join(' ');
    for (const n of [under, quad, hit]) n.setAttribute('points', p);
    RM.CORNERS.forEach((h, i) => handles[h].setAttribute('transform', `translate(${f1(pts[i][0])} ${f1(pts[i][1])})`));
    const dx = S.rect[0] - S.rect0[0], dy = S.rect[1] - S.rect0[1], k = S.rect[2] / S.rect0[2];
    head.replaceChildren(el('b', {}, 'Move or resize'), el('span', { class: 'muted' }, ` the drawing of ${S.t.who || 'the character'} at frame ${S.t.frame}${dx || dy || Math.abs(k - 1) > 1e-3 ? ` · moved ${Math.round(dx)}, ${Math.round(dy)} · ${Math.round(k * 100)}% of its size` : ''}`));
  }

  async function commit() {
    const t = S.t, rect = RM.rounded(S.rect);
    if (rect.every((v, i) => Math.abs(v - S.rect0[i]) < 0.01)) { close(false); return; }
    keep.disabled = true;
    try {
      if (t.kind === 'candidate') await api.post(`/api/jobs/${t.job_id}/placement`, { placement: rect });
      else await api.post(`/api/shots/${t.shot_id}/drawings/${t.drawing_id}/placement`, { placement: rect });
      ctx.toast(`Moved the drawing of ${t.who || 'the character'} at frame ${t.frame}.`, 'ok');
      close(true);
    } catch (e) { ctx.toast(e.message || String(e), 'error', 6000); } finally { keep.disabled = false; }
  }
  function open(t) {
    if (!t.placement) { ctx.toast('This drawing has no window of its own to move (it is an old full-frame picture); change its layer instead.', 'warn', 5500); return; }
    S.t = t; S.on = true; S.rect0 = [...t.placement]; S.rect = [...t.placement]; S.cf = env.contentOf(t.blob) || [0, 0, 1, 1];
    panel.hidden = false;
    window.addEventListener('keydown', onKey, true);
    changed();
  }
  function close(saved) {
    if (!S.on) return;
    S.on = false; S.t = null; S.drag = null;
    panel.hidden = true; svg.style.display = 'none';
    window.removeEventListener('keydown', onKey, true);
    if (saved) env.done(); else { env.moved(null); }
  }
  function onKey(e) {
    if (!S.on || e.target?.tagName === 'TEXTAREA') return;
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(false); return; }
    if (e.key === 'Enter' && !['BUTTON'].includes(e.target?.tagName)) { e.preventDefault(); e.stopPropagation(); commit(); return; }
    const step = e.shiftKey ? 10 : 1, d = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
    if (d) { e.preventDefault(); e.stopPropagation(); S.rect = RM.movedRect(S.rect, d[0], d[1]); changed(); }
  }
  return { svg, panel, open, close, paint, active: () => S.on, target: () => S.t };
}
