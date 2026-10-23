// The region tool of the Composite view: mark one part of a drawing (a brush with an eraser and a size, or a lasso) over the picture,
// say what should change, and the studio redraws only that part (a job of type "edit": the image model is given a crop around the mark,
// and the studio pastes its answer back under the mark, so nothing outside it can change). Two fixes need no model and use the same
// mark: match the part's colours to the character sheet, or take it from another frame. All of them wait in review like any drawing.
//
// The mark is painted in the drawing's own pixels (a canvas the size of its picture), so it follows the drawing when the view zooms
// or pans. It is sent as a picture (POST /api/blobs) and named in the request as {mask: <blob>}.
import { el } from './ui.js';
import { api } from './api.js';
import { mul, T, S as Sc } from './compositor.js';
import * as RM from './review-model.js';

const TOOLS = [['brush', 'Brush', 'Paint over the part to change.'], ['erase', 'Eraser', 'Rub out some of what you painted.'], ['lasso', 'Lasso', 'Draw around the part to change; let go to fill it. Hold Alt to take the area out instead.']];
const MARK = 'rgb(255,40,200)';

export function createRegion(ctx, host, env) {
  const S = { on: false, t: null, tool: 'brush', size: 40, strokes: [], mask: null, tint: null, nat: null, down: null, hover: null, busy: false, text: '' };
  const canvas = el('canvas', { class: 'stg-rgn', 'aria-label': 'Mark the part to change' });
  const note = el('textarea', { rows: 2, 'data-fk': 'region-words', placeholder: 'What should change in the marked part? e.g. “open the hand, palm toward us”', oninput: (e) => { S.text = e.target.value; } });
  const head = el('div', { class: 'stg-rgn-head' });
  const toolBtns = TOOLS.map(([k, label, hint]) => el('button', { type: 'button', class: 'stg-btn', title: hint, onclick: () => { S.tool = k; syncTools(); } }, label));
  const size = el('input', { type: 'range', min: 6, max: 160, step: 2, value: S.size, title: 'Brush size', 'aria-label': 'Brush size', oninput: (e) => { S.size = +e.target.value; paint(); } });
  const undo = el('button', { type: 'button', class: 'stg-btn', title: 'Take back the last stroke (Ctrl+Z)', onclick: () => { S.strokes.pop(); renderAll(); } }, 'Undo');
  const clear = el('button', { type: 'button', class: 'stg-btn', title: 'Start the mark again', onclick: () => { S.strokes = []; renderAll(); } }, 'Clear');
  const redrawBtn = el('button', { type: 'button', class: 'stg-btn primary', title: 'Ask the image model to redraw only the marked part as you say. It waits in review; the drawing itself changes only when you approve it.', onclick: () => send('model') }, 'Redraw this part');
  const colorBtn = el('button', { type: 'button', class: 'stg-btn', title: 'No image model: move the colours of the marked part to the nearest colours of the character’s approved sheet (line art is left alone). It waits in review.', onclick: () => send('colors') }, 'Match colours to the character sheet');
  const from = el('select', { 'aria-label': 'Take the part from frame', title: 'Another drawing of this character to copy the marked part from' });
  const takeBtn = el('button', { type: 'button', class: 'stg-btn', title: 'No image model: copy the marked part from that drawing, lined up by where both sit in the shot. It waits in review.', onclick: () => send('take') }, 'Take it');
  const cancel = el('button', { type: 'button', class: 'stg-btn ghost', title: 'Put the tool away (Esc)', onclick: () => close() }, 'Cancel');
  const panel = el('div', { class: 'stg-rgn-panel', hidden: true },
    head,
    el('div', { class: 'stg-rgn-tools' }, el('div', { class: 'stg-seg' }, toolBtns), size, undo, clear),
    el('p', { class: 'p-hint' }, 'Paint over what is wrong, and leave room for the change: a hand that opens needs space to open into. Only the marked part is redrawn; everything outside it stays exactly as it is, to the pixel.'),
    note,
    el('div', { class: 'stg-rgn-go' }, redrawBtn, colorBtn, el('span', { class: 'stg-rgn-take' }, 'Take it from', from, takeBtn), el('span', { class: 'spacer' }), cancel));

  const syncTools = () => { toolBtns.forEach((b, i) => { b.classList.toggle('on', TOOLS[i][0] === S.tool); b.setAttribute('aria-pressed', String(TOOLS[i][0] === S.tool)); }); canvas.dataset.tool = S.tool; paint(); };

  // ---- The mark (two canvases the size of the drawing: the mask, in white, and a tinted copy that is shown) ----------------------------
  const paintOn = (c, s, upto) => {
    const g = c.getContext('2d'), mark = c === S.tint, erase = s.mode === 'erase' || s.sub;
    g.save();
    g.globalCompositeOperation = erase ? 'destination-out' : 'source-over';
    g.fillStyle = g.strokeStyle = mark ? MARK : '#fff';
    g.lineCap = g.lineJoin = 'round';
    g.lineWidth = s.d;
    if (s.mode === 'lasso') { if (upto === s.pts.length) { g.beginPath(); s.pts.forEach(([x, y], i) => (i ? g.lineTo(x, y) : g.moveTo(x, y))); g.closePath(); g.fill(); } }
    else {
      const a = s.pts[Math.max(0, upto - 2)], b = s.pts[upto - 1];
      g.beginPath(); g.moveTo(a[0], a[1]); g.lineTo(b[0], b[1]); g.stroke();
      if (upto === 1) { g.beginPath(); g.arc(b[0], b[1], s.d / 2, 0, Math.PI * 2); g.fill(); }
    }
    g.restore();
  };
  function renderAll() {
    for (const c of [S.mask, S.tint]) c.getContext('2d').clearRect(0, 0, S.nat[0], S.nat[1]);
    for (const s of S.strokes) for (const c of [S.mask, S.tint]) { if (s.mode === 'lasso') paintOn(c, s, s.pts.length); else for (let i = 1; i <= s.pts.length; i++) paintOn(c, s, i); }
    paint();
  }

  // ---- Pointer: composition point -> the drawing's own pixels --------------------------------------------------------------------------
  const geo = () => host.geo();
  function imagePoint(e) {
    const en = env.entryFor(S.t);
    if (!en) return null;
    const r = host.view().getBoundingClientRect(), g = geo();
    return RM.toImage(en.M, en.place.box, S.nat, [(e.clientX - r.left - g.x) / g.s, (e.clientY - r.top - g.y) / g.s]);
  }
  const diameter = () => { const en = env.entryFor(S.t); return en ? S.size / Math.max(1e-6, RM.imageScale(en.M, en.place.box, S.nat) * geo().s) : S.size; };
  canvas.addEventListener('pointerdown', (e) => {
    if (!S.on || e.button !== 0) return;   // (a middle button still pans the picture)
    const p = imagePoint(e);
    if (!p) return;
    e.stopPropagation(); e.preventDefault();
    canvas.setPointerCapture(e.pointerId);
    const s = { mode: S.tool, d: diameter(), pts: [p], sub: S.tool === 'lasso' && e.altKey };
    S.down = s;
    if (s.mode !== 'lasso') { for (const c of [S.mask, S.tint]) paintOn(c, s, 1); }
    paint();
  });
  canvas.addEventListener('pointermove', (e) => {
    const r = host.view().getBoundingClientRect();
    S.hover = [e.clientX - r.left, e.clientY - r.top];
    const s = S.down;
    if (s && S.on) {
      const p = imagePoint(e);
      if (p) { s.pts.push(p); if (s.mode !== 'lasso') for (const c of [S.mask, S.tint]) paintOn(c, s, s.pts.length); }
      e.stopPropagation();
    }
    paint();
  });
  const finish = (e) => {
    const s = S.down;
    if (!s) return;
    S.down = null;
    e.stopPropagation();
    if (s.mode === 'lasso') { if (s.pts.length < 3) { paint(); return; } for (const c of [S.mask, S.tint]) paintOn(c, s, s.pts.length); }
    S.strokes.push(s);
    paint();
  };
  canvas.addEventListener('pointerup', finish);
  canvas.addEventListener('pointercancel', finish);
  canvas.addEventListener('pointerleave', () => { S.hover = null; paint(); });

  // ---- Drawing it over the picture (every render) -------------------------------------------------------------------------------------------
  function paint() {
    const view = host.view(), dpr = window.devicePixelRatio || 1;
    const w = Math.round(view.clientWidth * dpr), h = Math.round(view.clientHeight * dpr);
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    const g = canvas.getContext('2d');
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.clearRect(0, 0, w, h);
    if (!S.on) return;
    const en = env.entryFor(S.t), gg = geo();
    if (!en) return;
    const box = en.place.box, A = mul(mul(T(gg.x, gg.y), mul(Sc(gg.s, gg.s), en.M)), [box[2] / S.nat[0], 0, 0, box[3] / S.nat[1], box[0], box[1]]);
    g.setTransform(dpr * A[0], dpr * A[1], dpr * A[2], dpr * A[3], dpr * A[4], dpr * A[5]);
    g.globalAlpha = 0.5;
    g.drawImage(S.tint, 0, 0);
    g.globalAlpha = 1;
    const s = S.down;
    if (s && s.mode === 'lasso' && s.pts.length > 1) {   // the lasso being drawn
      g.beginPath(); s.pts.forEach(([x, y], i) => (i ? g.lineTo(x, y) : g.moveTo(x, y)));
      g.lineWidth = 2 * dpr / (gg.s * RM.imageScale(en.M, box, S.nat)); g.setLineDash([6 / gg.s, 4 / gg.s]); g.strokeStyle = s.sub ? '#fff' : MARK; g.stroke();
    }
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (S.hover && S.tool !== 'lasso') {   // the brush
      g.beginPath(); g.arc(S.hover[0], S.hover[1], S.size / 2, 0, Math.PI * 2);
      g.lineWidth = 3; g.strokeStyle = 'rgba(0,0,0,.6)'; g.stroke(); g.lineWidth = 1.2; g.strokeStyle = S.tool === 'erase' ? '#fff' : MARK; g.stroke();
    }
  }

  // ---- Sending ----------------------------------------------------------------------------------------------------------------------------------
  const marked = () => { const d = S.mask.getContext('2d').getImageData(0, 0, S.nat[0], S.nat[1]).data; for (let i = 3; i < d.length; i += 4) if (d[i] > 127) return true; return false; };
  async function send(kind) {
    const t = S.t;
    if (!t || S.busy) return;
    if (!marked()) { ctx.toast('Paint over the part to change first.', 'warn'); return; }
    const words = S.text.trim();
    if (kind === 'model' && !words) { ctx.toast('Say what should change in the marked part.', 'warn'); note.focus(); return; }
    if (kind === 'take' && !from.value) { ctx.toast('There is no other drawing of this character to take the part from.', 'warn'); return; }
    S.busy = true; setBusy(true);
    try {
      const png = await new Promise((res) => S.mask.toBlob(res, 'image/png'));
      const { blob } = await api.post('/api/blobs', png);
      const region = { mask: blob };
      if (kind === 'model') await api.post(`/api/jobs/${t.job_id}/redraw`, { note: words, region });
      else await api.post(`/api/jobs/${t.job_id}/fix`, { kind, region, note: words, ...(kind === 'take' ? { from_frame: Number(from.value) } : {}) });
      ctx.toast(kind === 'model' ? `Redrawing only the marked part of ${t.who || 'the drawing'} at frame ${t.frame}. It will wait in review; nothing else changes.` : `Fixed the marked part: it waits in review, and the drawing stays as it is until you approve it.`, 'ok', 5000);
      close();
      env.done();
    } catch (e) { ctx.toast(e.message || String(e), 'error', 6500); } finally { S.busy = false; setBusy(false); }
  }
  const setBusy = (on) => [redrawBtn, colorBtn, takeBtn, undo, clear].forEach((b) => { b.disabled = on; });

  // ---- Opening and closing ----------------------------------------------------------------------------------------------------------------
  function open(t, { text = '' } = {}) {
    const nat = env.sizeOf(t.blob);
    if (!nat) { ctx.toast('The picture is still loading; try again in a moment.', 'warn'); return; }
    S.t = t; S.nat = nat; S.on = true; S.strokes = []; S.down = null; S.text = text; note.value = text;
    for (const k of ['mask', 'tint']) { const c = (S[k] = document.createElement('canvas')); c.width = nat[0]; c.height = nat[1]; }
    const here = (ctx.state.drawings || []).filter((d) => d.layer_id === t.layer_id && d.blob && d.frame !== t.frame).sort((a, b) => Math.abs(a.frame - t.frame) - Math.abs(b.frame - t.frame) || a.frame - b.frame).slice(0, 8).sort((a, b) => a.frame - b.frame);
    from.replaceChildren(...here.map((d) => el('option', { value: d.frame }, `frame ${d.frame} (${d.frame < t.frame ? 'before' : 'after'})`)));
    takeBtn.disabled = !here.length;
    head.replaceChildren(el('b', {}, 'Mark the part to change'), el('span', { class: 'muted' }, ` on ${t.who || 'the drawing'} at frame ${t.frame}${t.kind === 'candidate' ? ' (waiting for review)' : ''}`));
    panel.hidden = false; canvas.classList.add('on');
    syncTools(); setBusy(false);
    if (!text) note.focus({ preventScroll: true });
    window.addEventListener('keydown', onKey, true);
  }
  function close(why) {
    if (!S.on) return;
    S.on = false; S.t = null; S.down = null;
    panel.hidden = true; canvas.classList.remove('on');
    env.closed?.();
    window.removeEventListener('keydown', onKey, true);
    if (why) ctx.toast(why, 'info', 3500);
    paint();
  }
  function onKey(e) {
    if (!S.on) return;
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); return; }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z' && e.target?.tagName !== 'TEXTAREA') { e.preventDefault(); S.strokes.pop(); renderAll(); }
  }
  // Where a point of the drawing's own pixels is on the screen (client pixels): for scripted checks of the interface.
  function viewPoint(ip) {
    const en = env.entryFor(S.t);
    if (!en) return null;
    const g = geo(), c = RM.toComposition(en.M, en.place.box, S.nat, ip), r = host.view().getBoundingClientRect();
    return [r.left + g.x + c[0] * g.s, r.top + g.y + c[1] * g.s];
  }
  // Dev hook (stage-review.js #region): a mark painted round the hand of the demo studio's figure, for screenshots.
  function demo() {
    if (!S.on) return;
    const cf = env.contentOf(S.t.blob) || [0, 0, 1, 1], cx = (cf[0] + (cf[2] - cf[0]) * 0.9) * S.nat[0], cy = (cf[1] + (cf[3] - cf[1]) * 0.39) * S.nat[1];
    const s = { mode: 'brush', d: S.nat[0] * 0.07, pts: [] };
    for (let a = 0; a <= 360; a += 24) s.pts.push([cx + Math.cos((a * Math.PI) / 180) * S.nat[0] * 0.07, cy + Math.sin((a * Math.PI) / 180) * S.nat[0] * 0.07]);
    const fill = { mode: 'lasso', d: 1, pts: s.pts };
    S.strokes.push(fill);
    renderAll();
  }
  // The panel can be moved out of the way of the part being marked: drag its first line.
  head.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    const box = panel.getBoundingClientRect(), host_ = panel.offsetParent.getBoundingClientRect(), dx = e.clientX - box.left, dy = e.clientY - box.top;
    const move = (m) => { panel.style.left = `${m.clientX - dx - host_.left}px`; panel.style.top = `${m.clientY - dy - host_.top}px`; panel.style.right = 'auto'; };
    const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up); };
    window.addEventListener('pointermove', move); window.addEventListener('pointerup', up);
    e.preventDefault();
  });
  head.title = 'Drag to move this panel out of the way';
  return { canvas, panel, open, close, paint, demo, viewPoint, state: S, active: () => S.on, target: () => S.t };
}
