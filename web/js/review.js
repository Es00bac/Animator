// Review queue (right "Review" tab) plus the job helpers the other panels share (vocabulary,
// the "What the model sees" button, dialogs, jump-to-shot). Nothing here talks to the server on import.
import { api } from './api.js';
import { el, timeAgo, STATUS_LABEL } from './ui.js';
import { audioCard } from './review-sound.js';
import { audioViewOf } from './sound.js';

// ---- shared vocabulary: plain words first, the animation term second -----------------------------
export const PENDING = ['review', 'running', 'queued', 'waiting'];
export const CLASS_LABEL = { reference: 'Reference sheet', key: 'Key drawing', inbetween: 'In-between', background: 'Background', audio: 'Sound' };
export const CLASS_HINT = {
  reference: 'A view on a model sheet. Every later drawing is copied from these.',
  key: 'A key drawing: one of the main poses of the action, drawn first.',
  inbetween: 'An in-between: fills in the motion between two key drawings.',
  background: 'The painted setting behind the characters.',
  audio: 'A take: a line of dialogue, a sound effect or music made by ElevenLabs. You listen to it here; a director cannot hear it, so “You approve” is the sensible choice.',
};
export const KIND_LABEL = { character: 'Character', outfit: 'Outfit', accessory: 'Accessory', prop: 'Prop', furniture: 'Furniture',
  architecture: 'Architecture', environment: 'Environment', style: 'Style', composite: 'Composite' };
export const KIND_HINT = {
  character: 'A person or creature: the base body, drawn in plain neutral underwear so outfits can go over it.',
  outfit: 'Clothing a character can wear.', accessory: 'Small worn items: hats, glasses, bags.',
  prop: 'Objects characters hold or use.', furniture: 'Chairs, tables, beds and other set pieces.',
  architecture: 'A building style: windows, doors, rooflines.', environment: 'A location. Used to paint backgrounds.',
  style: 'A look reference: line, color and shading to copy.',
  composite: 'A character wearing chosen outfits and accessories, e.g. "Bob in uniform A".',
};
const VIEWS = {
  front: ['Front', 'Facing the viewer: the main reference'], side: ['Side', 'Profile: shows depth and silhouette'],
  back: ['Back', 'Seen from behind'], three_quarter_bust: ['3/4 bust', 'Head and shoulders turned a little: the usual acting angle'],
  three_quarter: ['3/4', 'Turned about 45 degrees, slightly from above'], exterior: ['Exterior', 'The building seen from outside'],
  detail: ['Details', 'Close-ups of windows, doors, trim and materials'], establishing: ['Establishing', 'A wide "establishing shot" of the place'],
  reverse: ['Reverse angle', 'The same place from the opposite direction'], sample: ['Style sample', 'A small scene showing line, color and shading'],
  expressions: ['Expressions', 'The face in six expressions; shown to the image model when a frame has an expression'],
  mouths: ['Mouth shapes', 'The mouth shapes lip sync uses; shown to the image model while the character speaks'],
  hands: ['Hands', 'The hands in common poses; shown to the image model when a frame sets a hand shape'],
};
export const viewLabel = (k) => (VIEWS[k] || [String(k).replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase())])[0];
export const viewHint = (k) => (VIEWS[k] || [])[1] || '';
export const POLICY = { human: 'You approve', agent: 'A director agent may approve', auto: 'Approved automatically' };
export const policyOf = (ctx, cls) => ctx.state.overview?.settings?.review_policy?.[cls || 'key'] || 'human';

// ---- small helpers --------------------------------------------------------------------------------
export const pill = (status, text) => el('span', { class: 'p-pill' }, el('i', { class: `status-dot st-${status}` }), text || STATUS_LABEL[status] || status);
export const img = (hash, cls = '') => el('img', { class: cls, src: api.blobUrl(hash), alt: '', loading: 'lazy', decoding: 'async', draggable: 'false' });
export function debounced(fn, ms = 40) { let t = 0; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }
export function elapsed(ts, now = Date.now() / 1000) {
  const s = Math.max(0, Math.round(now - ts));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, '0')}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}
// When did this job enter its current status?
export function jobSince(job) {
  const ev = [...(job.events || [])].reverse().find((e) => e.status === job.status);
  return ev ? ev.ts : job.updated || job.created || 0;
}
// Re-render helper that keeps the typing position of the focused field (fields carry data-fk) and the scroll offset.
export function keepFocus(root, draw) {
  const a = document.activeElement;
  const key = a && root.contains(a) ? a.dataset.fk : null;
  const range = key && a.selectionStart !== undefined ? [a.selectionStart, a.selectionEnd] : null;
  const tops = [...root.querySelectorAll('.rv-body, .p-scroll')].map((n) => n.scrollTop);
  draw();
  [...root.querySelectorAll('.rv-body, .p-scroll')].forEach((n, i) => { if (tops[i]) n.scrollTop = tops[i]; });
  const n = key && root.querySelector(`[data-fk="${CSS.escape(key)}"]`);
  if (n) { n.focus({ preventScroll: true }); if (range) try { n.setSelectionRange(...range); } catch { /* not a text field */ } }
}

// ---- dialogs (built on the shared modal) -------------------------------------------------------------
// Escape closes a dialog (its first button) and Enter in a field submits it. Dialogs stack (a picture enlarged over "What the
// model sees"): each listener belongs to the dialog that was on top when it was wired and answers only while that one is on top.
export function wireKeys(promise) {
  const wrap = document.querySelector('#modal-root .modal-wrap:last-child');
  const onKey = (e) => {
    if (e.defaultPrevented || !wrap || wrap.parentNode?.lastElementChild !== wrap) return;
    const bar = wrap.querySelector('.modal-actions');
    if (!bar) return;
    if (e.key === 'Escape') { e.preventDefault(); bar.querySelector('button')?.click(); }
    else if (e.key === 'Enter' && e.target.tagName === 'INPUT' && e.target.type !== 'file') bar.querySelector('button.primary')?.click();
  };
  document.addEventListener('keydown', onKey);
  promise.finally(() => document.removeEventListener('keydown', onKey));
  return promise;
}
export const widen = (cls = 'p-wide') => document.querySelector('#modal-root .modal-wrap:last-child .modal')?.classList.add(cls);
// Form-like dialog: read() returns the values, or undefined to keep the dialog open after showing a message.
export async function ask(ctx, title, body, read, submit = 'Save', wide = false) {
  for (;;) {
    const p = ctx.modal(title, body, [{ label: 'Cancel', value: null }, { label: submit, primary: true, value: read }]);
    if (wide) widen('p-mid');
    const v = await wireKeys(p);
    if (v !== undefined) return v;
  }
}
// Enlarged picture(s) side by side on a checkerboard. `buttons` are extra actions after Close.
export function zoom(ctx, items, title, buttons = []) {
  const body = el('div', { class: 'p-zoom' }, items.map((it) => el('figure', {}, el('div', { class: 'checker' }, img(it.blob)), it.label ? el('figcaption', {}, it.label) : null)));
  const p = ctx.modal(title, body, [{ label: 'Close', value: null }, ...buttons]);
  widen();
  return wireKeys(p);
}
// Open a shot (switching project if needed) and put the playhead on a frame.
export async function gotoShot(ctx, shotId, frame) {
  try {
    if (shotId && ctx.state.shot?.id !== shotId) {
      const shot = await api.get(`/api/shots/${shotId}`);
      if (ctx.state.project?.id !== shot.project_id) await ctx.openProject(shot.project_id);
      await ctx.openShot(shotId);
    }
    if (frame !== null && frame !== undefined) ctx.setFrame(frame);
    if (document.querySelector('[data-tabs="center"] button.active')?.dataset.tab === 'sheet') ctx.showTab('center', 'stage');
  } catch (e) { ctx.toast(e.message, 'error'); }
}
export async function afterChange(ctx) { await Promise.all([ctx.refresh('jobs'), ctx.refresh('assets'), ctx.refresh('overview')]); }

// ---- explaining jobs ---------------------------------------------------------------------------------
const latest = (list) => list.sort((a, b) => (b.created || 0) - (a.created || 0))[0];
const DEP_PHRASE = { review: 'needs approval first', running: 'is being drawn', queued: 'is in line', waiting: 'is waiting too',
  rejected: 'was rejected and needs a redraw', failed: 'failed and needs a retry', cancelled: 'was cancelled', missing: 'has not been requested yet' };
// What an unfinished job is still waiting for: [{text, status}]
export function jobWait(job, ctx) {
  const { assets, jobs, drawings } = ctx.state;
  const out = [];
  for (const dep of job.deps || []) {
    if (dep.view) {
      const [aid, view] = dep.view;
      const a = assets.find((x) => x.id === aid);
      if (a?.views?.[view]?.approved) continue;
      const j = latest(jobs.filter((x) => x.asset_id === aid && x.view === view));
      out.push({ text: `${a ? a.name : 'a deleted item'} · ${viewLabel(view)} view`, status: j?.status || 'missing' });
    } else if (dep.drawing) {
      const d = drawings.find((x) => x.id === dep.drawing);
      const redo = d?.blob && dep.after ? jobs.find((x) => x.id === dep.after) : null;   // drawn from the result of a redraw that is on its way
      if (d?.blob && !(redo && PENDING.includes(redo.status))) continue;
      const j = redo || latest(jobs.filter((x) => x.drawing_id === dep.drawing));
      out.push({ text: j?.title ? `“${j.title}”` : `the drawing at frame ${d ? d.frame : '?'}`, status: j?.status || d?.status || 'missing' });
    }
  }
  return out.map((w) => ({ ...w, phrase: DEP_PHRASE[w.status] || 'is not ready' }));
}
export function queueSpot(job, ctx) {
  const q = ctx.state.jobs.filter((j) => j.status === 'queued' && (j.type === 'audio') === (job.type === 'audio')).sort((a, b) => (a.priority || 0) - (b.priority || 0) || a.created - b.created);
  return q.findIndex((j) => j.id === job.id) + 1;
}
// One plain sentence: who is this job waiting on, and why.
export function statusLine(job, ctx) {
  const paused = ctx.state.overview?.settings?.queue_paused;
  switch (job.status) {
    case 'review': {
      const p = policyOf(ctx, job.review_class);
      return { who: p === 'human' ? 'you' : 'agent', text: { human: 'Waiting for your approval', agent: 'Waiting for a director to approve it (you can approve it too)', auto: 'Approving automatically' }[p] };
    }
    case 'running': return { who: 'codex', text: `${job.worker || 'Codex'} is drawing it` };
    case 'queued': return { who: 'codex', text: paused ? 'The queue is paused' : `In line for a free Codex worker (#${queueSpot(job, ctx)})` };
    case 'waiting': {
      const w = jobWait(job, ctx);
      return { who: 'earlier', text: w.length ? `Waiting for ${w.map((x) => `${x.text} (${x.phrase})`).join('; ')}` : 'About to start' };
    }
    case 'failed': return { who: 'you', text: `Failed: ${job.error || 'unknown problem'}` };
    default: return { who: '', text: STATUS_LABEL[job.status] || job.status };
  }
}

// A button that opens "What the model sees" (model-sees.js, loaded when first used) for a job: the numbered pictures and the
// words the image model is given, in plain words; a preview while the job has not started.
export function seesButton(ctx, job, { label = 'What the model sees', cls = 'sm ghost' } = {}) {
  return el('button', { type: 'button', class: cls, title: 'Everything the image model is given for this drawing: the pictures, in order, and the words, explained',
    onclick: (e) => { e.stopPropagation(); ctx.showModelSees(job.id); } }, label);
}

// Short caption for a numbered input picture ("Bob · front", "Pose guide", "Start drawing").
export function shortLabel(label = '') {
  const l = label.replace(/\s+—.*$/, '');
  const named = [[/^POSE GUIDE/i, 'Pose guide'], [/^LAYOUT GUIDE/i, 'Layout guide'], [/^START drawing/i, 'Start drawing'], [/^END drawing/i, 'End drawing'],
    [/^Previous approved drawing/i, 'Previous drawing'], [/^Background plate/i, 'Background plate'], [/^Art style/i, 'Style reference']];
  for (const [re, name] of named) if (re.test(l)) return name;
  let m = l.match(/^Model sheet of (.+?), (.+) view$/) || l.match(/^Approved (.+) view of (.+)$/);
  if (m) return m[0].startsWith('Model') ? `${m[1]} · ${m[2]}` : `${m[2]} · ${m[1]}`;
  m = l.match(/^\w+ reference “(.+)”, (.+) view$/) || l.match(/^Location reference “(.+)”, (.+) view$/);
  if (m) return `${m[1]} · ${m[2]}`;
  return l.length > 30 ? `${l.slice(0, 29)}…` : l;
}

// ---- the Review tab -------------------------------------------------------------------------------------
export async function mount(container, ctx) {
  container.classList.add('rv');
  const S = { cls: 'all', cur: null, sigHead: '', sigBody: '' };
  const ui = new Map(); // per-job view state: flip mode, compare picture, typed note
  const st = (id) => { if (!ui.has(id)) ui.set(id, { mode: 'result', cmp: -2, note: '', verdict: 'fix', blend: 50 }); return ui.get(id); };
  const head = el('div', { class: 'rv-head' });
  const body = el('div', { class: 'rv-body' });
  container.replaceChildren(head, body);

  const queue = () => ctx.state.jobs.filter((j) => j.status === 'review').sort((a, b) => jobSince(b) - jobSince(a));
  const shown = () => queue().filter((j) => S.cls === 'all' || j.review_class === S.cls);
  const current = () => { const l = shown(); return l.find((j) => j.id === S.cur) || l[0] || null; };

  async function run(job, fn, okText) {
    try { await fn(); ctx.toast(okText, 'ok'); ui.delete(job.id); await afterChange(ctx); }
    catch (e) { ctx.toast(e.message, 'error'); }
  }
  const approve = (job) => run(job, () => api.post(`/api/jobs/${job.id}/approve`, { note: st(job.id).note.trim() }), `Approved: ${job.title}`);
  const reject = (job) => run(job, () => api.post(`/api/jobs/${job.id}/reject`, { note: st(job.id).note.trim() }), `Rejected: ${job.title}`);
  function redraw(job) {
    const note = st(job.id).note.trim();
    if (!note) { ctx.toast('Say what should change so the next attempt is better.', 'warn'); body.querySelector(`[data-id="${job.id}"] textarea`)?.focus(); return; }
    return run(job, () => api.post(`/api/jobs/${job.id}/reject`, { note, regenerate: true }), `Rejected and queued a new attempt: ${job.title}`);
  }
  async function addNote(job) {
    const s = st(job.id);
    if (!s.note.trim()) { ctx.toast('Write the note first.', 'warn'); return; }
    try {
      await api.post('/api/notes', { shot_id: job.shot_id, frame: job.frame, layer_id: job.layer_id, drawing_id: job.drawing_id, job_id: job.id, verdict: s.verdict, text: s.note.trim() });
      s.note = ''; ctx.toast('Note saved on the shot', 'ok'); S.sigBody = ''; draw(); ctx.refresh('notes');
    } catch (e) { ctx.toast(e.message, 'error'); }
  }

  // The frames around a drawing, looked at together: in its shot (opening it first), on its layer.
  async function sequenceAround(job) {
    await gotoShot(ctx, job.shot_id, job.frame);
    const waiting = ['key', 'inbetween', 'edit'].includes(job.type) && job.status === 'review' && job.result?.blob;   // a drawing waiting for review (an edit too) is shown in place
    if (ctx.state.shot?.id === job.shot_id) ctx.showSequence({ layerId: job.layer_id, frame: job.frame, candidates: waiting ? job.id : undefined });
  }

  // A drawing that this result would replace, shown as an extra picture to compare against.
  function replaces(job) {
    const a = job.asset_id && ctx.state.assets.find((x) => x.id === job.asset_id);
    const ap = a?.views?.[job.view]?.approved;
    if (ap) return { blob: ap.blob, label: `Currently approved (v${ap.version})`, now: true };
    const d = job.drawing_id && ctx.state.drawings.find((x) => x.id === job.drawing_id);
    if (d?.blob) return { blob: d.blob, label: 'Currently approved drawing', now: true };
    return null;
  }

  // A take of sound is listened to, not looked at: review-sound.js draws its card from the same decisions.
  function soundCard(job) {
    const pol = policyOf(ctx, job.review_class);
    const goto = async (j) => {
      const cue = (await audioViewOf(ctx, j.shot_id).catch(() => null))?.cues.find((c) => c.id === j.cue_id);
      gotoShot(ctx, j.shot_id, cue ? Math.max(0, cue.start) : null);
    };
    return audioCard(ctx, job, { s: st(job.id), pol, policyText: POLICY[pol], cur: S.cur, since: jobSince(job), label: CLASS_LABEL.audio, hint: CLASS_HINT.audio,
      setCurrent, approve, reject, redraw, goto });
  }

  function card(job) {
    if (job.type === 'audio') return soundCard(job);
    const s = st(job.id), fz = job.frozen || {};
    const now = replaces(job);
    const inputs = (fz.images || []).map((im, i) => ({ ...im, n: i + 1 }));
    const list = [...(now ? [now] : []), ...inputs];
    if (s.cmp === -2) s.cmp = Math.max(0, list.findIndex((c) => c.blob === fz.guide));
    const main = el('img', { class: 'rv-main', alt: '' }), over = el('img', { class: 'rv-over', alt: '' }), tag = el('span', { class: 'rv-tag' });
    const stage = el('div', { class: 'rv-stage checker', title: 'Click to flip between the new result and the picture you are comparing it with',
      onclick: () => { if (list[s.cmp]) { s.mode = s.mode === 'other' ? 'result' : 'other'; paint(); } } }, main, over, tag);
    const slider = el('input', { type: 'range', min: 0, max: 100, value: s.blend, class: 'rv-blend', title: 'How much of the other picture shows through',
      oninput: (e) => { s.blend = +e.target.value; paint(); } });
    const seg = ['result', 'other', 'blend'].map((m) => el('button', { class: 'sm', onclick: () => { s.mode = m; paint(); } }));
    const thumbs = list.map((c, i) => el('figure', { class: c.now ? 'now' : '', title: c.label, onclick: () => { s.cmp = i; s.mode = 'other'; paint(); } },
      el('div', { class: 'checker' }, img(c.blob), c.n ? el('span', { class: 'p-num' }, c.n) : null), el('figcaption', {}, c.now ? 'Current' : shortLabel(c.label))));
    function paint() {
      const c = list[s.cmp], other = s.mode === 'other' && c;
      main.src = api.blobUrl(other ? c.blob : job.result.blob);
      if (c) over.src = api.blobUrl(c.blob);
      over.style.display = s.mode === 'blend' && c ? '' : 'none';
      over.style.opacity = s.blend / 100;
      slider.style.display = s.mode === 'blend' && c ? '' : 'none';
      tag.textContent = other ? (c.now ? 'Currently approved' : shortLabel(c.label)) : 'New result';
      const cname = c ? (c.now ? 'Current' : shortLabel(c.label)) : '';
      [['result', 'New'], ['other', cname || '—'], ['blend', 'Blend']].forEach(([m, t], i) => { seg[i].textContent = t; seg[i].classList.toggle('on', s.mode === m); seg[i].disabled = m !== 'result' && !c; });
      thumbs.forEach((t, i) => t.classList.toggle('sel', i === s.cmp && s.mode !== 'result'));
    }
    paint();
    const note = el('textarea', { rows: 2, 'data-fk': `note-${job.id}`, placeholder: 'What should change? (needed for Reject & redraw; saved with the other buttons)',
      oninput: (e) => { s.note = e.target.value; } }, s.note);
    const btn = (label, cls, fn, title, off) => el('button', { class: cls, title, disabled: off, onclick: async (e) => { const b = e.currentTarget; b.disabled = true; try { await fn(job); } finally { b.disabled = off || false; } } }, label);
    const pol = policyOf(ctx, job.review_class);
    const noShot = !job.shot_id;
    const c = el('article', { class: `rv-card${job.id === S.cur ? ' is-current' : ''}`, 'data-id': job.id, onclick: () => setCurrent(job.id, false) },
      el('header', {},
        el('div', { class: 'rv-title' }, el('b', {}, job.title || job.type), el('span', { class: 'p-pill', title: CLASS_HINT[job.review_class] || '' }, CLASS_LABEL[job.review_class] || job.review_class)),
        el('div', { class: 'p-hint' }, `Asked by ${job.requested_by || 'someone'} · drawn by ${job.worker || 'Codex'} · attempt ${job.attempt || 1} · ready `,
          el('span', { class: 'rv-ago', dataset: { ts: jobSince(job) } }, timeAgo(jobSince(job))), ' · ', el('span', { class: pol === 'human' ? 'rv-you' : '' }, POLICY[pol])),
        job.previous && job.request?.note ? el('div', { class: 'p-hint rv-again' }, job.request.flag === 'outdated' ? 'Drawn again because it was out of date: ' : 'Drawn again because: ', job.request.note) : null),
      el('div', { class: 'rv-flip' }, el('div', { class: 'p-segbtn' }, seg), slider,
        el('span', { class: 'spacer' }), seesButton(ctx, job), el('button', { class: 'sm ghost', title: 'Enlarge', onclick: (e) => { e.stopPropagation(); zoom(ctx, [{ blob: job.result.blob, label: 'New result' }, ...(list[s.cmp] ? [{ blob: list[s.cmp].blob, label: list[s.cmp].now ? 'Currently approved' : shortLabel(list[s.cmp].label) }] : [])], job.title); } }, 'Enlarge ⤢')),
      stage,
      el('div', { class: 'rv-inputs' },
        el('div', { class: 'rv-inhead' }, el('span', { class: 'p-hint' }, thumbs.length ? 'Pictures the model was given (click one to compare):' : 'No input pictures were recorded for this drawing.'),
          seesButton(ctx, job, { label: 'What the model sees →', cls: 'p-link' })),
        thumbs.length ? el('div', { class: 'rv-thumbs' }, thumbs) : null),
      note,
      el('div', { class: 'p-btns' },
        btn('Approve (A)', 'primary', approve, 'Use this as the approved picture'), btn('Reject (R)', 'danger', reject, 'Throw this one away'),
        btn('Reject & redraw', '', redraw, 'Reject and ask for a new attempt using your note'),
        el('span', { class: 'rv-notewrap' },
          el('select', { 'aria-label': 'Note type', onchange: (e) => { s.verdict = e.target.value; } }, ['fix', 'good', 'idea', 'question'].map((v) => el('option', { value: v, selected: v === s.verdict }, v))),
          btn('Add note', '', addNote, noShot ? 'Notes are pinned to a shot; use Reject & redraw to comment on a reference sheet.' : 'Pin your note to this frame of the shot', noShot)),
        job.shot_id ? el('button', { class: 'ghost sm', title: 'Open the shot at this frame with this drawing in place, where it will sit once approved: the way to tell if it fits',
          onclick: (e) => { e.stopPropagation(); if (ctx.seeInShot && job.frame != null) ctx.seeInShot(job); else gotoShot(ctx, job.shot_id, job.frame); } }, `See it in the shot${job.frame != null ? ` (f${job.frame})` : ''}`) : null,
        job.shot_id && job.layer_id && job.frame != null ? el('button', { class: 'ghost sm', title: 'Play the frames around this drawing together and see what the numbers find in them', onclick: (e) => { e.stopPropagation(); sequenceAround(job); } }, 'In sequence') : null));
    return c;
  }

  function setCurrent(id, scroll = true) {
    S.cur = id;
    body.querySelectorAll('.rv-card').forEach((c) => c.classList.toggle('is-current', c.dataset.id === id));
    if (scroll) body.querySelector(`.rv-card[data-id="${id}"]`)?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    if (ctx.state.selection.jobId !== id) ctx.select('jobId', id);
  }
  function step(dir) {
    const l = shown(); if (!l.length) return;
    const i = Math.max(0, l.findIndex((j) => j.id === (current()?.id)));
    setCurrent(l[Math.min(l.length - 1, Math.max(0, i + dir))].id);
  }

  function drawHead(all) {
    const counts = Object.fromEntries(Object.keys(CLASS_LABEL).map((k) => [k, all.filter((j) => j.review_class === k).length]));
    const j = ctx.state.overview?.jobs || {};
    const busy = [j.running ? `${j.running} being drawn` : '', j.queued ? `${j.queued} in line` : '', j.waiting ? `${j.waiting} waiting on earlier drawings` : ''].filter(Boolean).join(' · ');
    head.replaceChildren(
      el('div', { class: 'rv-line' }, el('b', {}, all.length ? `${all.length} waiting for review` : 'Nothing to review'), el('span', { class: 'p-hint' }, busy ? ` · coming up: ${busy}` : ''), el('span', { class: 'spacer' }),
        el('button', { class: 'sm ghost', title: 'Play a run of the open shot’s drawings together and see what the numbers find in them: pops, colour changes, sliding feet, size drift. It uses the frames you selected on the timeline, or the ones around the playhead.',
          onclick: () => ctx.showSequence({ range: ctx.state.range, layerId: ctx.state.range?.layerId || undefined }) }, 'Review a sequence')),
      el('div', { class: 'p-chips' }, [['all', 'All', all.length], ...Object.keys(CLASS_LABEL).map((k) => [k, CLASS_LABEL[k], counts[k]])].map(([k, label, n]) =>
        el('button', { class: `p-chip${S.cls === k ? ' on' : ''}`, title: CLASS_HINT[k] || 'Everything', onclick: () => { S.cls = k; S.sigBody = ''; draw(); } }, `${label} `, el('span', { class: 'n' }, n)))),
      el('div', { class: 'p-hint' }, el('kbd', {}, 'A'), ' approve  ', el('kbd', {}, 'R'), ' reject  ', el('kbd', {}, 'J'), '/', el('kbd', {}, 'K'), ' next/previous  ', el('kbd', {}, 'F'), ' flip  ', el('kbd', {}, 'P'), ' play a sound'));
  }

  function failedRow(job) {
    return el('div', { class: 'rv-fail' }, el('div', { class: 'rv-title' }, pill('failed', 'Failed'), el('b', {}, job.title || job.type)),
      el('pre', { class: 'p-prompt' }, job.error || 'No reason was recorded.'),
      el('div', { class: 'p-btns' }, el('button', { class: 'sm', onclick: () => run(job, () => api.post(`/api/jobs/${job.id}/retry`), 'Trying again') }, 'Retry'),
        el('button', { class: 'sm ghost', title: 'Remove it from this list', onclick: () => run(job, () => api.post(`/api/jobs/${job.id}/cancel`), 'Dismissed') }, 'Dismiss')));
  }

  function drawBody(list, failed) {
    S.cur = (list.find((j) => j.id === S.cur) || list[0] || {}).id || null;
    const kids = list.map(card);
    if (!list.length) kids.push(el('div', { class: 'empty' }, ctx.state.jobs.length || ctx.state.overview ? 'Nothing is waiting for your review. New drawings appear here the moment they are ready.' : 'Loading…'));
    if (failed.length) kids.push(el('div', { class: 'section-title' }, `Failed (${failed.length})`), ...failed.map(failedRow));
    body.replaceChildren(...kids);
  }

  function draw() {
    const all = queue(), list = shown();
    const failed = ctx.state.jobs.filter((j) => j.status === 'failed').sort((a, b) => b.updated - a.updated).slice(0, 12);
    const sh = JSON.stringify([S.cls, all.map((j) => j.review_class), ctx.state.overview?.jobs]);
    if (sh !== S.sigHead) { S.sigHead = sh; drawHead(all); }
    const sb = JSON.stringify([S.cls, list.map((j) => [j.id, j.updated]), failed.map((j) => [j.id, j.updated]), ctx.state.overview?.settings?.review_policy]);
    if (sb !== S.sigBody) { S.sigBody = sb; keepFocus(container, () => drawBody(list, failed)); }
  }
  const later = debounced(draw, 30);
  ['jobs', 'overview', 'assets', 'drawings'].forEach((n) => ctx.on(n, later));
  ctx.on('select', ({ kind, id }) => { if (kind === 'jobId' && id && id !== S.cur && queue().some((j) => j.id === id)) { S.cur = id; S.sigBody = ''; draw(); body.querySelector(`.rv-card[data-id="${id}"]`)?.scrollIntoView({ block: 'nearest' }); } });
  setInterval(() => body.querySelectorAll('.rv-ago').forEach((n) => { n.textContent = timeAgo(+n.dataset.ts); }), 15000);

  document.addEventListener('keydown', (e) => {
    if (e.metaKey || e.ctrlKey || e.altKey || !container.offsetParent || document.querySelector('#modal-root .modal-wrap')) return;
    if (e.target.closest?.('input, textarea, select, [contenteditable]')) return;
    const job = current(); if (!job) return;
    const k = e.key.toLowerCase();
    if (k === 'a') approve(job); else if (k === 'r') reject(job); else if (k === 'j') step(1); else if (k === 'k') step(-1);
    else if (k === 'f') body.querySelector(`.rv-card[data-id="${job.id}"] .rv-stage, .rv-card[data-id="${job.id}"] .snd-flip`)?.click();
    else if (k === 'p') body.querySelector(`.rv-card[data-id="${job.id}"] .snd-play.big`)?.click();
    else return;
    e.preventDefault();
  });
  draw();
  if (location.hash === '#review') ctx.showTab('right', 'review');
}
