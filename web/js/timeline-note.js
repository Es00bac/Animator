// "Note on frames A–B": the dialog behind the timeline's floating action. It saves a note on the range (with its primary frame and
// what the person wants done) and, unless told not to, asks the open director conversation to handle it.
import { api } from './api.js';
import { el } from './ui.js';
import { ask } from './review.js';
import { INTENTS, intentPhrase } from './intents.js';
import { rangeText } from './timeline-range.js';

// The sentence the director receives. It names the note, so it can find it in its list of open notes and reply to it.
export function directorRequest(note, range, layerName) {
  const where = range.end > range.start ? `frames ${range.start}–${range.end} (primary ${range.primary})` : `frame ${range.start}`;
  return `Please handle my note ${note.id} on ${where} of this shot: ${intentPhrase(note.intent)}: ${note.text}${layerName ? ` (layer “${layerName}”)` : ''}`;
}

// Returns the saved note, or null when the person cancelled or saving failed. preset {text, intent}: what the note starts with
// (the sequence review starts it with what it found).
export async function noteOnRange(ctx, range, preset = {}) {
  const shot = ctx.state.shot;
  if (!shot || !range) return null;
  const { start: a, end: b, primary: p } = range;
  const layers = [...shot.layers].reverse();   // top-most first, as in the timeline
  const field = (label, input, help) => el('label', { class: 'field' }, el('span', {}, label), input, help);

  const text = el('textarea', { rows: 4, 'data-fk': 'range-note', placeholder: 'What is wrong, or what should change?  e.g. “the hand pops between these frames”' }, preset.text || '');
  const intent = el('select', { 'aria-label': 'What the director should do' }, INTENTS.map(([k, label]) => el('option', { value: k, selected: k === (preset.intent || (b - a >= 2 ? 'conform' : 'replace')) }, label)));
  const hint = el('small', {});
  const syncHint = () => { hint.textContent = INTENTS.find((i) => i[0] === intent.value)?.[3] || ''; };
  intent.addEventListener('change', syncHint); syncHint();
  const layer = el('select', { 'aria-label': 'Layer' }, el('option', { value: '' }, 'Whole frame (no one layer)'),
    layers.map((l) => el('option', { value: l.id, selected: l.id === range.layerId }, l.name)));
  const director = el('input', { type: 'checkbox', checked: true });
  text.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) document.querySelector('#modal-root .modal-wrap:last-child button.primary')?.click(); });

  const body = el('div', { class: 'form tl-note' },
    el('div', { class: 'tl-note-where' }, el('b', {}, rangeText(a, b).replace(/^./, (c) => c.toUpperCase())), b > a ? el('span', { class: 'p-hint' }, `primary frame ${p}: the one it is mainly about`) : null),
    field('What should change?', text),
    field('What should the director do?', intent, hint),
    field('On which layer? (optional)', layer),
    el('label', { class: 'tl-note-ask' }, director, el('span', {}, 'Ask the director now'), el('small', {}, 'sends it to the open conversation; unticked, it waits in the Notes tab')));

  const v = await ask(ctx, `Note on ${rangeText(a, b)}`, body, () => {
    if (!text.value.trim()) { ctx.toast('Write the note first', 'warn'); text.focus(); return undefined; }
    return { text: text.value.trim(), intent: intent.value, layer_id: layer.value || null, ask: director.checked };
  }, 'Add note');
  if (!v) return null;

  let note;
  try {
    note = await api.post('/api/notes', { shot_id: shot.id, text: v.text, verdict: 'fix', frame: a, frame_end: b > a ? b : null, primary: p, intent: v.intent, layer_id: v.layer_id });
  } catch (e) { ctx.toast(`The note was not saved: ${e.message}`, 'error', 6000); return null; }
  await Promise.all([ctx.refresh('notes'), ctx.refresh('overview')]);
  ctx.select('noteId', note.id);
  if (!v.ask) { ctx.toast('Note added', 'ok'); return note; }

  const layerName = v.layer_id ? shot.layers.find((l) => l.id === v.layer_id)?.name : '';
  let sent = false;
  try { sent = await (await import('./director.js')).sendToDirector(directorRequest(note, range, layerName)); } catch (e) { console.error(e); }
  if (sent) { ctx.toast('Note added, and the director has it', 'ok'); ctx.showTab('right', 'director'); }
  else ctx.toast('Note added. The director could not be asked just now; it will see the note on its next turn.', 'warn', 6500);
  return note;
}
