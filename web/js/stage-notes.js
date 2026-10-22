// Review notes on the composite: pins on the picture, the "new note" composer and the note popover.
// host = {view, pins, pop}: the stage viewport, the pin layer (positioned exactly over the frame, so pins
// use % coordinates) and the popover element.
import { el } from './ui.js';

export const VERDICTS = {
  good: { label: 'Good', hint: 'Works — keep it', glyph: '✓' },
  fix: { label: 'Fix', hint: 'Needs a change', glyph: '!' },
  idea: { label: 'Idea', hint: 'A suggestion to try', glyph: '✦' },
  question: { label: 'Question', hint: 'Needs an answer', glyph: '?' },
};
const ORDER = ['good', 'fix', 'idea', 'question'];
const round4 = (v) => Math.round(v * 10000) / 10000;

export function frameLabel(n) {
  return n.frame_end != null && n.frame_end !== n.frame ? `frames ${n.frame}–${n.frame_end}` : `frame ${n.frame}`;
}

export function createNotes(ctx, host) {
  let open = null; // {kind: 'new', x, y} | {kind: 'note', id}
  let sig = '';

  const layerName = (id) => ctx.state.shot?.layers.find((l) => l.id === id)?.name;
  const fail = (e) => ctx.toast(e.message || String(e), 'error');

  // Notes shown now: open notes whose frame range contains the playhead (plus the selected note, even if
  // resolved). Notes with a point become pins on the picture; notes without one wait in a tray at the corner.
  function visible() {
    const f = ctx.state.frame, sel = ctx.state.selection.noteId;
    return (ctx.state.notes || []).filter((n) => n.frame != null && f >= n.frame && f <= (n.frame_end ?? n.frame)
      && (n.status !== 'resolved' || n.id === sel));
  }
  const pinned = (n) => n.x != null && n.y != null;

  function pinEl(n) {
    const V = VERDICTS[n.verdict] || VERDICTS.fix;
    const sel = ctx.state.selection.noteId === n.id;
    return el('button', {
      type: 'button', class: `stg-pin v-${n.verdict}${sel ? ' sel' : ''}${n.status === 'resolved' ? ' done' : ''}${pinned(n) ? '' : ' flat'}`,
      dataset: { id: n.id }, style: pinned(n) ? { left: `${n.x * 100}%`, top: `${n.y * 100}%` } : null,
      title: `${V.label}${n.status === 'resolved' ? ' (resolved)' : ''}${pinned(n) ? '' : ' (whole frame)'}: ${n.text}`, 'aria-label': `${V.label} note: ${n.text}`,
      onpointerdown: (e) => e.stopPropagation(),
      onclick: (e) => { e.stopPropagation(); ctx.select('noteId', n.id); showNote(n.id); },
    }, el('span', {}, V.glyph));
  }

  // Rebuild pins only when what they show has changed (this runs on every frame during playback).
  function sync() {
    if (open?.kind === 'new' && open.f !== ctx.state.frame) { close(); return; } // composing for another frame
    const list = visible();
    const s = list.map((n) => `${n.id}:${n.verdict}:${n.status}:${n.x}:${n.y}:${n.text}`).join('|')
      + `#${ctx.state.selection.noteId}#${open?.kind === 'new' ? `${open.x},${open.y}` : ''}`;
    if (s === sig) return;
    sig = s;
    const kids = list.filter(pinned).map(pinEl);
    const loose = list.filter((n) => !pinned(n));
    if (loose.length) kids.push(el('div', { class: 'stg-tray' }, loose.map(pinEl)));
    if (open?.kind === 'new') {
      kids.push(el('span', { class: 'stg-pin pending', style: { left: `${open.x * 100}%`, top: `${open.y * 100}%` } }, el('span', {}, '+')));
    }
    host.pins.replaceChildren(...kids);
    if (open?.kind === 'note' && !list.some((n) => n.id === open.id)) close();
  }

  function place(anchor) {
    const vr = host.view.getBoundingClientRect(), ar = anchor.getBoundingClientRect();
    const pw = host.pop.offsetWidth, ph = host.pop.offsetHeight;
    let left = ar.right - vr.left + 12;
    if (left + pw > vr.width - 8) left = ar.left - vr.left - pw - 12;
    left = Math.max(8, Math.min(left, vr.width - pw - 8));
    const top = Math.max(8, Math.min(ar.top - vr.top - 12, vr.height - ph - 8));
    host.pop.style.left = `${left}px`;
    host.pop.style.top = `${top}px`;
  }
  function show(content, anchor) {
    host.pop.replaceChildren(content);
    host.pop.hidden = false;
    place(anchor);
  }
  function close() {
    open = null;
    host.pop.hidden = true;
    host.pop.replaceChildren();
    sig = '';
    sync();
  }

  const chipRow = (get, set) => {
    const row = el('div', { class: 'stg-chips', role: 'group', 'aria-label': 'Verdict' });
    const paint = () => row.querySelectorAll('button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.v === get())));
    ORDER.forEach((v) => row.append(el('button', {
      type: 'button', class: `stg-vchip v-${v}`, dataset: { v }, title: VERDICTS[v].hint,
      onclick: () => { set(v); paint(); },
    }, `${VERDICTS[v].glyph} ${VERDICTS[v].label}`)));
    paint();
    return row;
  };

  // Composer for a new note at normalized (x, y) of the frame.
  function showNew(x, y) {
    const shot = ctx.state.shot;
    if (!shot) return;
    const f = ctx.state.frame, last = Math.max(0, shot.duration - 1);
    open = { kind: 'new', x, y, f };
    sig = ''; sync();
    let verdict = 'fix';
    const text = el('textarea', { rows: 3, placeholder: 'What should change? e.g. “the arm is too short here”', 'aria-label': 'Note text' });
    const scope = el('select', { 'aria-label': 'Applies to' },
      el('option', { value: 'frame' }, `This frame (${f})`), el('option', { value: 'range' }, 'A range of frames…'));
    const from = el('input', { type: 'number', min: 0, max: last, step: 1, value: f, 'aria-label': 'From frame' });
    const to = el('input', { type: 'number', min: 0, max: last, step: 1, value: Math.min(last, f + 12), 'aria-label': 'To frame' });
    const rangeRow = el('div', { class: 'stg-range', hidden: true }, 'frames', from, 'to', to);
    scope.addEventListener('change', () => { rangeRow.hidden = scope.value !== 'range'; });
    const save = async () => {
      if (!text.value.trim()) { text.focus(); return; }
      let a = f, b = null;
      if (scope.value === 'range') {
        a = Math.max(0, Math.min(last, Math.round(Number(from.value)) || 0));
        b = Math.max(a, Math.min(last, Math.round(Number(to.value)) || a));
      }
      try {
        const note = await ctx.api.post('/api/notes', {
          shot_id: shot.id, frame: a, frame_end: b ?? undefined, x: round4(x), y: round4(y),
          layer_id: ctx.state.selection.layerId || undefined, verdict, text: text.value.trim(),
        });
        await ctx.refresh('notes');
        ctx.select('noteId', note.id);
        ctx.toast('Note added', 'ok');
        close();
      } catch (e) { fail(e); }
    };
    text.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); save(); } });
    const layerNote = ctx.state.selection.layerId && layerName(ctx.state.selection.layerId);
    const card = el('div', { class: 'stg-card' },
      el('div', { class: 'stg-card-h' }, el('b', {}, 'New note'), el('button', { type: 'button', class: 'ghost stg-x', 'aria-label': 'Cancel', onclick: close }, '×')),
      text, chipRow(() => verdict, (v) => { verdict = v; }),
      el('label', { class: 'stg-scope' }, el('span', {}, 'Applies to'), scope), rangeRow,
      layerNote ? el('div', { class: 'muted stg-small' }, `Pinned to layer “${layerNote}”`) : null,
      el('div', { class: 'stg-card-f' }, el('button', { type: 'button', class: 'ghost', onclick: close }, 'Cancel'),
        el('button', { type: 'button', class: 'primary', onclick: save }, 'Add note')));
    show(card, host.pins.querySelector('.pending') || host.pins);
    text.focus();
  }

  // Popover for an existing note: text, replies, reply box, resolve/reopen.
  function showNote(id) {
    const n = (ctx.state.notes || []).find((x) => x.id === id);
    const anchor = host.pins.querySelector(`[data-id="${id}"]`);
    if (!n || !anchor) { close(); return; }
    open = { kind: 'note', id };
    const V = VERDICTS[n.verdict] || VERDICTS.fix;
    const reply = el('textarea', { rows: 2, placeholder: 'Reply…', 'aria-label': 'Reply' });
    const act = async (fn) => { try { await fn(); await ctx.refresh('notes'); showNote(id); } catch (e) { fail(e); } };
    const post = (resolve) => act(async () => {
      const t = reply.value.trim();
      if (t) await ctx.api.post(`/api/notes/${id}/replies`, { text: t, resolve });
      else if (resolve) await ctx.api.patch(`/api/notes/${id}`, { status: 'resolved' });
      else return;
    });
    const card = el('div', { class: `stg-card v-${n.verdict}` },
      el('div', { class: 'stg-card-h' },
        el('span', { class: `stg-vchip on v-${n.verdict}` }, `${V.glyph} ${V.label}`),
        el('span', { class: 'muted stg-small' }, `${frameLabel(n)}${n.status === 'resolved' ? ' · resolved' : ''}`),
        el('button', { type: 'button', class: 'ghost stg-x', 'aria-label': 'Close', onclick: close }, '×')),
      el('div', { class: 'stg-note-text' }, n.text),
      el('div', { class: 'muted stg-small' }, `${n.author || 'user'} · ${n.layer_id ? `layer “${layerName(n.layer_id) || 'removed'}”` : 'whole frame'}`),
      (n.replies || []).length ? el('div', { class: 'stg-replies' }, n.replies.map((r) => el('div', { class: 'stg-reply' }, el('b', {}, r.by || 'user'), ' ', r.text))) : null,
      reply,
      el('div', { class: 'stg-card-f' },
        n.status === 'resolved'
          ? el('button', { type: 'button', class: 'ghost', onclick: () => act(() => ctx.api.patch(`/api/notes/${id}`, { status: 'open' })) }, 'Reopen')
          : el('button', { type: 'button', class: 'ghost', onclick: () => post(true) }, 'Resolve'),
        el('button', { type: 'button', class: 'primary', onclick: () => post(false) }, 'Reply')));
    show(card, anchor);
  }

  return { sync, close, showNew, showNote, isOpen: () => !!open };
}
