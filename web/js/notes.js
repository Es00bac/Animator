// Notes (right tab): review notes on the current shot, pinned to frames. Tell the director what to fix,
// ask a question, or say what is working. Selecting a note highlights its pin on the stage.
import { api } from './api.js';
import { el, timeAgo } from './ui.js';
import { avatar, who } from './activity.js';
import { debounced, img, keepFocus, zoom } from './review.js';
import { intentPhrase, intentShort } from './intents.js';

const VERDICT = { fix: ['Fix', 'Needs a change'], good: ['Good', 'Keep this as it is'], idea: ['Idea', 'A suggestion, not required'], question: ['Question', 'Needs an answer'] };
const verdictOptions = () => Object.entries(VERDICT).map(([v, [l, h]]) => [v, `${l}: ${h}`]);
const isRange = (n) => n.frame != null && n.frame_end != null && n.frame_end !== n.frame;
const range = (n) => (n.frame == null ? 'Whole shot' : isRange(n) ? `Frames ${n.frame}–${n.frame_end}` : `Frame ${n.frame}`);

// Who has to act next? Judged from who spoke last.
function waitingOn(n) {
  if (n.status !== 'open' || !['fix', 'question'].includes(n.verdict)) return null;
  const last = n.replies?.length ? n.replies[n.replies.length - 1].by : n.author;
  if (n.verdict === 'question') return last === 'user' ? 'Waiting for an answer from the director' : 'Waiting for your answer';
  return last === 'user' ? 'Waiting for the director to fix it' : 'The director has answered: check it, then resolve';
}

export async function mount(container, ctx) {
  container.classList.add('nt');
  const S = { filter: 'open', touched: false, drafts: {}, sig: '' };
  const verdict = el('select', { 'aria-label': 'Kind of note', title: 'What kind of note is this?' }, verdictOptions().map(([v, l]) => el('option', { value: v }, l)));
  const pin = el('input', { type: 'checkbox', checked: true, title: 'Pin to a frame (untick for a note about the whole shot)' });
  const frame = el('input', { type: 'number', min: 0, class: 'nt-frame', 'aria-label': 'Frame', oninput: () => { S.touched = true; } });
  const layer = el('select', { 'aria-label': 'Layer', title: 'Optional: which layer is this about?' });
  const text = el('textarea', { rows: 2, placeholder: 'What should change at this frame? e.g. "the arm is too long on the swing"', 'data-fk': 'new-note' });
  const post = el('button', { class: 'primary', title: 'Ctrl+Enter also adds it', onclick: () => submit() }, 'Add note');
  const compose = el('div', { class: 'nt-new' },
    el('div', { class: 'row' }, el('label', { class: 'row' }, pin, ' Frame'), frame, el('button', { class: 'ghost sm', title: 'Use the playhead', onclick: () => { S.touched = false; pin.checked = true; syncFrame(); } }, 'now'), layer),
    text, el('div', { class: 'row' }, verdict, el('span', { class: 'spacer' }), post));
  const bar = el('div', { class: 'nt-bar' });
  const list = el('div', { class: 'nt-list p-scroll' });
  container.replaceChildren(compose, bar, list);
  text.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) submit(); });

  const notes = () => ctx.state.notes || [];
  const shot = () => ctx.state.shot;
  const selected = () => ctx.state.selection.noteId;
  const refresh = async () => { await Promise.all([ctx.refresh('notes'), ctx.refresh('overview')]); };

  function syncFrame() {
    if (!S.touched) frame.value = ctx.state.frame;
    list.querySelectorAll('.nt-card').forEach((c) => {
      const f = c.dataset.frame === '' ? null : +c.dataset.frame, e = c.dataset.end === '' ? f : +c.dataset.end;
      c.classList.toggle('here', f != null && ctx.state.frame >= f && ctx.state.frame <= e);
    });
  }
  function syncLayers() {
    const keep = layer.value, layers = shot()?.layers || [];
    const sig = layers.map((l) => `${l.id}:${l.name}`).join('|');
    if (sig === S.layerSig) return; // leave an open dropdown alone
    S.layerSig = sig;
    layer.replaceChildren(el('option', { value: '' }, 'Whole frame'), ...layers.map((l) => el('option', { value: l.id, selected: l.id === (keep || ctx.state.selection.layerId) }, l.name)));
  }

  async function submit() {
    if (!shot()) return ctx.toast('Open a shot first', 'warn');
    if (!text.value.trim()) { ctx.toast('Write the note first', 'warn'); text.focus(); return; }
    try {
      const n = await api.post('/api/notes', { shot_id: shot().id, text: text.value.trim(), verdict: verdict.value,
        frame: pin.checked ? Math.max(0, parseInt(frame.value, 10) || 0) : null, layer_id: layer.value || null });
      text.value = ''; S.touched = false;
      ctx.toast('Note added', 'ok'); await refresh(); pick(n.id);
    } catch (e) { ctx.toast(e.message, 'error'); }
  }
  async function patch(n, changes, ok) {
    try { await api.patch(`/api/notes/${n.id}`, changes); if (ok) ctx.toast(ok, 'ok'); await refresh(); } catch (e) { ctx.toast(e.message, 'error'); }
  }
  async function reply(n, resolve) {
    const t = (S.drafts[n.id] || '').trim();
    if (!t && !resolve) return;
    try {
      await api.post(`/api/notes/${n.id}/replies`, { text: t || 'Resolved.', resolve });
      delete S.drafts[n.id]; await refresh();
    } catch (e) { ctx.toast(e.message, 'error'); }
  }
  async function edit(n) {
    const v = await ctx.form('Edit note', [
      { name: 'verdict', label: 'Kind of note', type: 'select', options: verdictOptions(), value: n.verdict },
      { name: 'frame', label: 'Frame (leave empty for the whole shot)', type: 'number', value: n.frame ?? '' },
      { name: 'text', label: 'Note', type: 'textarea', value: n.text, required: true }]);
    if (v) patch(n, { verdict: v.verdict, text: v.text.trim(), frame: String(v.frame).trim() === '' ? null : Math.max(0, parseInt(v.frame, 10) || 0) }, 'Note updated');
  }
  function pick(id) { ctx.select('noteId', id); draw(true); list.querySelector(`.nt-card[data-id="${id}"]`)?.scrollIntoView({ block: 'nearest' }); }

  function card(n) {
    const sel = selected() === n.id, [vl, vh] = VERDICT[n.verdict] || [n.verdict, ''];
    const job = n.job_id && ctx.state.jobs.find((j) => j.id === n.job_id);
    const blob = job?.result?.blob || (n.drawing_id && ctx.state.drawings.find((d) => d.id === n.drawing_id)?.blob);
    const wait = waitingOn(n);
    const layerName = n.layer_id && shot()?.layers.find((l) => l.id === n.layer_id)?.name;
    const head = el('div', { class: 'nt-head' }, el('span', { class: `nt-v v-${n.verdict}`, title: vh }, vl),
      n.frame != null ? el('button', { class: 'p-chip', title: n.primary != null && isRange(n) ? `Go to the primary frame (${n.primary})` : 'Go to this frame', onclick: (e) => { e.stopPropagation(); ctx.setFrame(n.primary ?? n.frame); } }, range(n)) : el('span', { class: 'p-hint' }, range(n)),
      n.primary != null && isRange(n) ? el('span', { class: 'p-hint', title: 'The frame this note is mainly about' }, `primary ${n.primary}`) : null,
      n.intent ? el('span', { class: 'p-pill nt-intent', title: `Asks the director to ${intentPhrase(n.intent)}` }, intentShort(n.intent)) : null,
      layerName ? el('span', { class: 'p-hint' }, `on ${layerName}`) : null, el('span', { class: 'spacer' }),
      n.status === 'resolved' ? el('span', { class: 'p-pill' }, el('i', { class: 'status-dot st-approved' }), 'Resolved') : null,
      avatar(ctx, n.author), el('time', { class: 'p-hint', title: new Date((n.created || 0) * 1000).toLocaleString() }, timeAgo(n.created || 0)));
    const kids = [head, blob ? el('button', { class: 'nt-thumb checker', title: 'Enlarge the drawing this is about', onclick: (e) => { e.stopPropagation(); zoom(ctx, [{ blob }], 'The drawing this note is about'); } }, img(blob)) : null,
      el('div', { class: `nt-text${sel ? '' : ' clamp'}` }, n.text)];
    if (wait) kids.push(el('div', { class: `nt-wait${wait.startsWith('Waiting for your') || wait.startsWith('The director has') ? ' you' : ''}` }, wait));
    if (!sel && n.replies?.length) kids.push(el('div', { class: 'p-hint' }, `${n.replies.length} repl${n.replies.length === 1 ? 'y' : 'ies'}`));
    if (sel) {
      kids.push(...(n.replies || []).map((r) => el('div', { class: 'nt-reply' }, avatar(ctx, r.by),
        el('div', {}, el('div', { class: 'p-hint' }, `${who(r.by)} · ${timeAgo(r.ts)}`), el('div', { class: 'nt-text' }, r.text)))));
      if (n.status === 'open') {
        const input = el('input', { placeholder: 'Reply…', value: S.drafts[n.id] || '', 'data-fk': `reply-${n.id}`, oninput: (e) => { S.drafts[n.id] = e.target.value; },
          onkeydown: (e) => { if (e.key === 'Enter') reply(n, false); } });
        kids.push(el('div', { class: 'row nt-replybox' }, input, el('button', { class: 'sm', onclick: () => reply(n, false) }, 'Reply'), el('button', { class: 'sm', title: 'Reply and mark as done', onclick: () => reply(n, true) }, 'Reply & resolve')));
      }
      kids.push(el('div', { class: 'p-btns' },
        n.status === 'open' ? el('button', { class: 'sm primary', onclick: () => patch(n, { status: 'resolved' }, 'Resolved') }, 'Mark resolved') : el('button', { class: 'sm', onclick: () => patch(n, { status: 'open' }, 'Reopened') }, 'Reopen'),
        el('button', { class: 'sm ghost', onclick: () => edit(n) }, 'Edit')));
    }
    return el('article', { class: `nt-card v-${n.verdict}${sel ? ' sel' : ''}${n.status === 'resolved' ? ' done' : ''}`, 'data-id': n.id, 'data-frame': n.frame ?? '', 'data-end': n.frame_end ?? '',
      tabindex: 0, onkeydown: (e) => { if ((e.key === 'Enter' || e.key === ' ') && e.target === e.currentTarget && selected() !== n.id) { e.preventDefault(); pick(n.id); } },
      onclick: () => { if (selected() !== n.id) pick(n.id); } }, ...kids);
  }

  function draw(force) {
    syncLayers();
    const all = notes(), open = all.filter((n) => n.status === 'open').length;
    const sig = JSON.stringify([S.filter, selected(), shot()?.id, all, all.map((n) => ctx.state.jobs.find((j) => j.id === n.job_id)?.updated)]);
    if (!force && sig === S.sig) { syncFrame(); return; }
    S.sig = sig;
    bar.replaceChildren(el('div', { class: 'p-chips' }, [['open', 'Open', open], ['resolved', 'Resolved', all.length - open], ['all', 'All', all.length]].map(([k, l, c]) =>
      el('button', { class: `p-chip${S.filter === k ? ' on' : ''}`, onclick: () => { S.filter = k; draw(true); } }, l, ' ', el('span', { class: 'n' }, c)))));
    keepFocus(container, () => {
      const rows = all.filter((n) => S.filter === 'all' || n.status === S.filter)
        .sort((a, b) => (a.frame ?? -1) - (b.frame ?? -1) || (a.created || 0) - (b.created || 0) || (a.status === 'open' ? -1 : 1));
      list.replaceChildren(...(rows.length ? rows.map(card)
        : [el('div', { class: 'empty' }, !shot() ? 'Open a shot to see its notes.' : all.length ? `No ${S.filter} notes.` : el('div', {}, el('p', {}, 'No notes yet.'),
          el('p', { class: 'p-hint' }, 'Notes are how you tell the director what to fix. Move the playhead to a frame, write what you see ("the arm is too long here") and add it. The director sees it and can answer.')))]));
    });
    syncFrame();
  }
  const later = debounced(draw, 30);
  ['notes', 'shot', 'jobs', 'drawings'].forEach((n) => ctx.on(n, later));
  let ft = 0;
  ctx.on('frame', () => { if (!ft) ft = setTimeout(() => { ft = 0; syncFrame(); }, 90); });
  ctx.on('select', ({ kind, id }) => {
    if (kind === 'layerId') { syncLayers(); if (id && [...layer.options].some((o) => o.value === id)) layer.value = id; }
    if (kind === 'noteId' && id) { later(); setTimeout(() => list.querySelector(`.nt-card[data-id="${id}"]`)?.scrollIntoView({ block: 'nearest' }), 60); }
  });
  draw();
  if (location.hash === '#notes') ctx.showTab('right', 'notes');
}
