// Outdated drawings in the interface (docs/design.md "Outdated drawings"). A drawing is out of date when what it was drawn from has
// changed since: the pose, body or camera at its frame, a key it was drawn between that has been redrawn, or the character's model
// sheet. The studio says which in the frame states (GET /api/shots/{id}/frames: `outdated` per layer, and the state "outdated" on
// the drawing's frame); this file turns them into words (pure, no DOM: `list`, `describe`) and into the line above the timeline
// (`outdatedBar`) and the action behind its button, "Redraw outdated drawings" (`redrawOutdated`), which the timeline's layer menu and
// the selected range use too. Nothing is redrawn until the person asks; the redraws go through review like any other drawing.
import { api } from './api.js';
import { el } from './ui.js';
import { heldNote } from './previs.js';

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
// Each reason in the person's words (animator/outdated.py KINDS), with how it reads in a count: "the pose changed (3)".
export const WHY_WORDS = { pose: 'the pose changed', body: 'the body changed', camera: 'the camera changed',
  endpoint: 'a drawing they were drawn from was redrawn', design: 'the character’s design changed' };
export const WHY_ORDER = ['pose', 'body', 'camera', 'endpoint', 'design'];
const joined = (parts) => (parts.length > 1 ? `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}` : parts[0] || '');

// The drawings of the open shot that are out of date, from the frame states: [{layerId, layer, frame, why, text, redrawing}] by layer
// (as the states list them) and frame. Only the frames in [start, end] of one layer when those are given.
export function list(frames, { layerId = null, start = 0, end = Infinity } = {}) {
  const out = [];
  for (const [id, fs] of Object.entries(frames || {})) {
    if (layerId && id !== layerId) continue;
    for (const [f, e] of Object.entries(fs.outdated || {})) {
      const frame = Number(f);
      if (frame < start || frame > end) continue;
      out.push({ layerId: id, layer: fs.name, frame, why: e.why || [], text: e.text || '', redrawing: !!e.redrawing });
    }
  }
  return out.sort((a, b) => a.frame - b.frame || (a.layer || '').localeCompare(b.layer || ''));
}

// What the line above the timeline says; null when nothing is out of date.
export function describe(frames) {
  const all = list(frames);
  if (!all.length) return null;
  const todo = all.filter((d) => !d.redrawing), redrawing = all.length - todo.length;
  const counts = WHY_ORDER.map((k) => [k, all.filter((d) => d.why.includes(k)).length]).filter(([, n]) => n);
  const why = joined(counts.map(([k, n]) => `${WHY_WORDS[k]}${all.length > 1 && n !== all.length ? ` (${n})` : ''}`));
  return { count: all.length, todo: todo.length, redrawing, why, first: all[0],
    title: `${plural(all.length, 'drawing is', 'drawings are')} out of date`,
    detail: `${why}${redrawing ? `; ${redrawing === all.length ? 'all are' : `${redrawing} ${redrawing === 1 ? 'is' : 'are'}`} being redrawn` : ''}`,
    hint: 'Each was drawn from something that has changed since: the pose or the camera at its frame, a key it was drawn between that was redrawn, or the character’s model sheet. '
      + 'Nothing is redrawn until you ask. “Redraw outdated drawings” queues a new attempt of each, in the right order, and they go through review like any other drawing.' };
}

// The request behind "Redraw outdated drawings": the whole open shot, one layer, or the frames of a selection.
export async function redrawOutdated(ctx, { layerId = null, start = null, end = null } = {}) {
  const shot = ctx.state.shot;
  if (!shot) return null;
  const range = start != null ? { start, end: end ?? start } : {};
  const todo = list(ctx.state.frames, { layerId, ...range }).filter((d) => !d.redrawing);
  if (!todo.length) { ctx.toast('Nothing out of date to redraw here.', 'info'); return null; }
  if (todo.length > 12) {
    const ok = await ctx.modal('Redraw many drawings?', el('p', { style: { margin: 0, lineHeight: 1.5 } },
      `This asks for ${todo.length} new drawings. Each takes image-generation time and then waits for review. The old ones stay until a new one is approved. Continue?`),
    [{ label: 'Cancel', value: false }, { label: 'Redraw them', primary: true, value: true }]);
    if (!ok) return null;
  }
  const body = {};
  if (layerId) body.layer_id = layerId;
  if (start != null) body.frames = todo.map((d) => d.frame);
  let res;
  try { res = await api.post(`/api/shots/${shot.id}/redraw-outdated`, body); } catch (e) { ctx.toast(`Could not queue the redraws: ${e.message}`, 'error', 6500); return null; }
  const held = res.held ? heldNote(shot) : '';
  ctx.toast(`${res.text}${res.skipped?.length ? ` (${res.skipped.map((s) => `frame ${s.frame}: ${s.text}`).join('; ')})` : ''}${held}`, held ? 'warn' : res.queued.length ? 'ok' : 'info', held ? 9000 : 6000);
  await Promise.all([ctx.refresh('jobs'), ctx.refresh('drawings'), ctx.refresh('frames'), ctx.refresh('overview')]);
  return res;
}

// ---- the line above the timeline -------------------------------------------------------------------------------------------------
const WARN = '<svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 2.2l6.2 11H1.8z"/><path d="M8 6.6v3.2M8 11.7v.1"/></svg>';
const made = new WeakMap();

// One line, built once and kept up to date by the events: "3 drawings are out of date: the pose changed (2) and the camera changed (1)",
// with the button and a way to the first of them. Hidden when nothing is.
export function outdatedBar(ctx) {
  if (made.has(ctx)) return made.get(ctx);
  let busy = false;
  const bar = el('div', { class: 'od od-bar', hidden: true, 'aria-live': 'polite' });
  const ico = el('span', { class: 'od-ico', html: WARN }), title = el('b', { class: 'od-title' }), detail = el('span', { class: 'od-detail' });
  const show = el('button', { type: 'button', class: 'od-show ghost od-sm', title: 'Go to the first of them', onclick: () => {
    const d = describe(ctx.state.frames)?.first;
    if (d) { ctx.select('layerId', d.layerId); ctx.setFrame(d.frame); }
  } }, 'Show');
  const redo = el('button', { type: 'button', class: 'od-redraw primary od-sm', onclick: async () => { if (busy) return; busy = true; paint(); try { await redrawOutdated(ctx); } finally { busy = false; paint(); } } }, 'Redraw outdated drawings');
  bar.append(ico, el('span', { class: 'od-msg' }, title, detail), el('span', { class: 'od-actions' }, show, redo));
  function paint() {
    const d = describe(ctx.state.frames);
    bar.hidden = !d || !ctx.state.shot;
    if (!d) return;
    title.textContent = d.title;
    detail.textContent = d.detail ? `: ${d.detail}` : '';
    bar.title = d.hint;
    redo.disabled = busy || !d.todo;
    redo.textContent = d.todo && d.todo < d.count ? `Redraw ${d.todo} outdated` : 'Redraw outdated drawings';
    redo.title = d.todo ? 'Ask for a new attempt of each outdated drawing. The old ones stay until a new one is approved.' : 'All of them are already being redrawn';
  }
  for (const name of ['frames', 'shot', 'jobs']) ctx.on(name, paint);
  paint();
  made.set(ctx, bar);
  return bar;
}
