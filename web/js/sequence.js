// Sequence review: look at a run of drawn frames together. The studio reads the pixels of the drawings the layer shows over the
// run and judges them against the rig (GET /api/shots/{id}/sequence, docs/design.md "Sequence review"); this view plays the frames
// as the studio's contact sheet draws them (the layer over the shot's backdrop, optionally with the guide, the mannequin, over
// it), shows what the numbers flagged where it is, and lets the person act on a flag: a note on those frames (the timeline's range
// note) or a redraw with its note. A drawing's earlier approved versions and the redraws waiting for review can be flipped against
// the one in use, in place, in the strip and the player. Opened with ctx.showSequence({layerId, range | frame | start, end}) from
// the timeline's selected frames, the Review tab and (for a look) the address #sequence=0-23. From the Review tab on a drawing
// waiting for review it is opened with `candidates` (its job): that drawing stands in its frame as if approved, so it is judged
// among its neighbours and the guide's motion. The arithmetic is sequence-math.js.
import { api } from './api.js';
import { el } from './ui.js';
import { ask, widen, wireKeys } from './review.js';
import { heldNote } from './previs.js';
import { noteOnRange } from './timeline-note.js';
import * as M from './sequence-math.js';

const MAX_LOADS = 3;    // pictures asked of the studio at once: each one is a frame composited and cut to the figure
const THUMB_W = 132;    // the strip's pictures are the player's, made smaller

let open = false;       // a review is on screen (the dialog takes the whole page, so there is at most one)

export function openSequence(ctx, opts = {}) {
  const shot = ctx.state.shot;
  const cels = (shot?.layers || []).filter((l) => l.kind === 'cel' && l.cast_id);
  if (open) return Promise.resolve();
  if (!shot || !cels.length) { ctx.toast(shot ? 'This shot has no character drawing layer yet, so there is nothing to review.' : 'Open a shot first.', 'info'); return Promise.resolve(); }
  const layer = cels.find((l) => l.id === (opts.layerId || ctx.state.selection.layerId)) || cels[0];
  const first = opts.start != null && opts.end != null
    ? { ...M.clampRange(opts.start, opts.end, shot.duration), notice: '' }
    : M.openingRange({ range: opts.range, frame: opts.frame ?? ctx.state.frame, duration: shot.duration });
  const S = {
    shotId: shot.id, layerId: layer.id, start: first.start, end: first.end, notice: first.notice, result: null, error: '', loading: false,
    cur: opts.frame ?? opts.range?.primary ?? first.start, playing: false, timer: 0, speed: 1, loop: true, overlay: false, plain: false,
    choice: {}, last: null, flagId: null, token: 0, closed: false, candsFor: null, candidates: opts.candidates || '',
  };
  S.cur = Math.min(first.end, Math.max(first.start, S.cur));
  const bitmaps = new Map();   // key -> ImageBitmap, null while asked for, false if the studio could not make it
  const wanted = [];           // pictures waiting for a free slot
  let busy = 0;
  const offs = [];

  // The frame as it looks now (the guide over it, the plain ground, a candidate in place of a drawing) is one picture of the studio's.
  const win = () => M.layerOf(S.result, S.layerId)?.window || null;
  const swap = (f) => M.swapFor(S.result, S.layerId, f, S.choice);
  const keyOf = (f) => JSON.stringify([S.layerId, S.start, S.end, f, S.overlay, S.plain, S.candidates, swap(f)]);
  const urlOf = (f) => M.frameUrl(S.shotId, S.layerId, f, { width: 560, window: win(), overlay: S.overlay, plain: S.plain, candidates: S.candidates, ...swap(f) });
  const haveFrame = (f) => bitmaps.get(keyOf(f)) || null;
  const count = () => S.end - S.start + 1;
  const loaded = () => { let n = 0; for (let f = S.start; f <= S.end; f++) if (haveFrame(f)) n++; return n; };

  function pump() {
    while (busy < MAX_LOADS && wanted.length && !S.closed) {
      const { key, url } = wanted.shift();
      busy++;
      fetch(url).then((r) => { if (!r.ok) throw new Error(r.status); return r.blob(); }).then((b) => createImageBitmap(b))
        .then((bm) => { if (S.closed) { bm.close(); return; } bitmaps.set(key, bm); arrived(); })
        .catch(() => { bitmaps.set(key, false); arrived(); })
        .finally(() => { busy--; pump(); });
    }
  }
  function want(f, urgent = false) {
    if (!S.result) return;
    const key = keyOf(f);
    if (bitmaps.has(key)) return;
    bitmaps.set(key, null);
    for (const old of bitmaps.keys()) {
      if (bitmaps.size <= 3 * count()) break;
      if (old === keyOf(S.cur)) continue;
      const bm = bitmaps.get(old);
      if (bm && bm.close) bm.close();
      bitmaps.delete(old);
    }
    const job = { key, url: urlOf(f) };
    if (urgent) wanted.unshift(job); else wanted.push(job);
    pump();
  }
  // Ask for every frame of the run, the one on screen first and then outwards, so that the run can be played.
  function wantAll() {
    for (let d = 0; d < count(); d++) { if (S.cur + d <= S.end) want(S.cur + d); if (d && S.cur - d >= S.start) want(S.cur - d); }
  }
  const forget = () => { bitmaps.forEach((bm) => bm && bm.close && bm.close()); bitmaps.clear(); wanted.length = 0; };

  // ---- the view ------------------------------------------------------------------------------------------------------
  const title = el('h3', { class: 'sq-title' });
  const layerSel = el('select', { 'aria-label': 'Drawing layer', title: 'Which character’s drawings to review',
    onchange: (e) => { S.layerId = e.target.value; S.choice = {}; reload(); } },
  cels.map((l) => { const who = shot.cast.find((c) => c.id === l.cast_id)?.name || l.name; return el('option', { value: l.id, selected: l.id === S.layerId }, who === l.name ? who : `${who} · ${l.name}`); }));
  const num = (v, label) => el('input', { type: 'number', min: 0, max: shot.duration - 1, value: v, 'aria-label': label, class: 'sq-num',
    onkeydown: (e) => { if (e.key === 'Enter') { e.preventDefault(); apply(); } } });
  const fromIn = num(S.start, 'First frame'), toIn = num(S.end, 'Last frame');
  const go = el('button', { type: 'button', class: 'sm', title: 'Read these frames again', onclick: () => apply() }, 'Review');
  const head = el('div', { class: 'sq-head' }, el('div', { class: 'sq-pick' }, layerSel, el('label', { class: 'sq-range' }, 'frames', fromIn, '–', toIn), go), title);
  const summary = el('p', { class: 'sq-summary' });
  const status = el('p', { class: 'p-hint sq-status' });

  const canvas = el('canvas', { class: 'sq-canvas checker', width: 560, height: 315, title: 'Click to flip between the drawing in use and the one you are comparing it with', onclick: () => flip() });
  const caption = el('div', { class: 'sq-caption' });
  const g = canvas.getContext('2d');
  const playBtn = el('button', { type: 'button', class: 'sq-btn', title: 'Play the run (Space)', onclick: () => toggle() }, '▶');
  const slider = el('input', { type: 'range', min: S.start, max: S.end, value: S.cur, class: 'sq-slider', 'aria-label': 'Frame', oninput: (e) => { stop(); show(+e.target.value); } });
  const stepBtn = (label, title, dir) => el('button', { type: 'button', class: 'sq-btn', title, 'aria-label': title, onclick: () => { stop(); show(M.stepFrame(S.cur, S.start, S.end, dir)); } }, label);
  const loopBtn = el('button', { type: 'button', class: 'sq-btn on', title: 'Start again at the end (L)', 'aria-pressed': 'true',
    onclick: () => { S.loop = !S.loop; loopBtn.classList.toggle('on', S.loop); loopBtn.setAttribute('aria-pressed', String(S.loop)); } }, '⟲');
  const speedSel = el('select', { 'aria-label': 'Speed', title: 'How fast it plays; slow is the way to see a pop', onchange: (e) => { S.speed = +e.target.value; } },
    M.SPEEDS.map(([v, l]) => el('option', { value: v, selected: v === 1 }, l)));
  const overlayBox = el('input', { type: 'checkbox', onchange: (e) => { S.overlay = e.target.checked; again(); } });
  const plainBox = el('input', { type: 'checkbox', onchange: (e) => { S.plain = e.target.checked; again(); } });
  const transport = el('div', { class: 'sq-transport' }, stepBtn('⏮', 'First frame (Home)', -1e9), stepBtn('◀', 'Back one frame (←)', -1), playBtn, stepBtn('▶', 'Forward one frame (→)', 1), stepBtn('⏭', 'Last frame (End)', 1e9),
    loopBtn, speedSel, slider);
  const toggles = el('div', { class: 'sq-toggles' },
    el('label', { title: 'Draw the guide, the mannequin the drawings were made from, over each picture: the figure should lie on it' }, overlayBox, ' Guide over the drawing'),
    el('label', { title: 'Leave the shot’s background out: a plain ground, so only the drawings are judged' }, plainBox, ' Plain ground'));
  const stage = el('div', { class: 'sq-stage' }, canvas, caption, transport, toggles);

  const strip = el('div', { class: 'sq-strip', role: 'listbox', 'aria-label': 'Frames of the run' });
  const cands = el('div', { class: 'sq-cands' });
  const flagsBox = el('div', { class: 'sq-flags' });
  const root = el('div', { class: 'sq' }, head, summary, status, el('div', { class: 'sq-cols' }, el('div', { class: 'sq-main' }, stage, strip), el('div', { class: 'sq-side' }, flagsBox, cands)));
  const done = ctx.modal('Sequence review', root, [{ label: 'Close', value: null }]);
  widen('sq-modal');
  open = true;

  // ---- drawing --------------------------------------------------------------------------------------------------------
  const castName = () => shot.cast.find((c) => c.id === shot.layers.find((l) => l.id === S.layerId)?.cast_id)?.name || 'The character';
  function paintStage() {
    const bm = haveFrame(S.cur);
    if (!bm) return;
    if (canvas.width !== bm.width || canvas.height !== bm.height) { canvas.width = bm.width; canvas.height = bm.height; canvas.style.setProperty('--r', bm.width / bm.height); }
    g.clearRect(0, 0, canvas.width, canvas.height);
    g.drawImage(bm, 0, 0);
  }
  function paintCaption() {
    const d = M.drawingAt(S.result, S.layerId, S.cur);
    const flags = M.sortFlags((S.result?.flags || []).filter((fl) => S.cur >= fl.frames[0] && S.cur <= fl.frames[1]));
    const bits = [el('b', {}, `Frame ${S.cur}`), el('span', { class: 'p-hint' }, `${(S.cur / (shot.fps || 24)).toFixed(2)} s`)];
    if (S.result && !d) bits.push(el('span', { class: 'sq-chip none' }, 'no drawing'));
    else if (d) bits.push(el('span', { class: 'p-hint' }, d.held ? `shows the drawing of frame ${d.d}${d.cycle ? ' (a cycle)' : ' (held)'}` : 'its own drawing'));
    if (d?.info?.candidate) bits.push(el('span', { class: 'sq-chip rev', title: 'This drawing is waiting for review: it is shown in place, as if it were approved' }, 'under review'));
    const shown = d && S.choice[d.d] ? M.candidatesOf(S.result, S.layerId, d.d).find((c) => c.blob === S.choice[d.d]) : null;
    if (shown) bits.push(el('span', { class: 'sq-chip ab', title: 'Click the picture or press B to go back to the drawing in use' }, `showing: ${shown.label.toLowerCase()}`));
    for (const fl of flags.slice(0, 3)) bits.push(el('button', { type: 'button', class: `sq-chip sev-${fl.severity}`, title: fl.text, onclick: () => pickFlag(fl.id, false) }, M.KIND_LABEL[fl.kind] || fl.kind));
    caption.replaceChildren(...bits);
  }
  function paintThumb(cell, f) {
    const bm = haveFrame(f);
    if (!bm) return;
    const c = cell.querySelector('canvas'), h = Math.max(24, Math.round(THUMB_W * bm.height / bm.width));
    if (c.width !== THUMB_W || c.height !== h) { c.width = THUMB_W; c.height = h; }
    const x = c.getContext('2d');
    x.clearRect(0, 0, THUMB_W, h);
    x.drawImage(bm, 0, 0, THUMB_W, h);
  }
  function buildStrip() {
    const byFrame = M.flagsByFrame(S.result?.flags);
    const rows = M.layerOf(S.result, S.layerId)?.rows || [];
    const cells = [];
    for (let f = S.start; f <= S.end; f++) {
      const worst = M.worstSeverity(byFrame.get(f)), row = rows.find((r) => r.f === f);
      cells.push(el('button', { type: 'button', role: 'option', 'data-f': f,
        class: `sq-cell${worst ? ` sev-${worst}` : ''}${row && row.shown == null ? ' none' : ''}${row?.held ? ' held' : ''}${row?.candidate ? ' under' : ''}`,
        title: `Frame ${f}${worst ? `: ${byFrame.get(f).map((x) => M.KIND_LABEL[x.kind]).join(', ')}` : ''}${row?.held ? ` (the drawing of frame ${row.shown}, held)` : ''}${row?.candidate ? ' · the drawing under review' : ''}`,
        onclick: () => { stop(); show(f); } }, el('canvas', { width: THUMB_W, height: 74 }), el('span', { class: 'sq-n' }, f)));
    }
    strip.replaceChildren(...cells);
    cells.forEach((c) => paintThumb(c, +c.dataset.f));
  }
  function paintStripBits() {
    strip.querySelectorAll('.sq-cell').forEach((c) => { const on = +c.dataset.f === S.cur; c.classList.toggle('cur', on); c.setAttribute('aria-selected', String(on)); });
    const cur = strip.querySelector('.sq-cell.cur');
    if (cur) {
      const left = cur.offsetLeft - strip.clientWidth / 2 + cur.offsetWidth / 2;
      if (cur.offsetLeft < strip.scrollLeft || cur.offsetLeft + cur.offsetWidth > strip.scrollLeft + strip.clientWidth) strip.scrollTo({ left: Math.max(0, left), behavior: S.playing ? 'auto' : 'smooth' });
    }
  }
  function paintFlags() {
    const flags = M.sortFlags(S.result?.flags);
    if (S.error) { flagsBox.replaceChildren(el('div', { class: 'empty error' }, S.error)); return; }
    if (!S.result) { flagsBox.replaceChildren(el('div', { class: 'empty' }, 'Reading the drawings…')); return; }
    if (!flags.length) {
      const skipped = M.notChecked(S.result.unchecked);
      flagsBox.replaceChildren(el('div', { class: 'sq-none' }, el('b', {}, 'Nothing flagged'),
        el('p', { class: 'p-hint' }, skipped ? `That is less than it seems: not everything could be checked (${skipped}). Play it slowly and look.`
          : 'By these numbers the drawings hold together: no pop, colour change, foot slip or size drift. Play it slowly and look: the numbers cannot judge acting or timing.')));
      return;
    }
    flagsBox.replaceChildren(el('p', { class: 'sq-limit p-hint' }, S.result.limits), ...flags.map(flagCard));
  }
  function flagCard(fl) {
    const a = fl.action;
    return el('article', { class: `sq-flag sev-${fl.severity}${fl.id === S.flagId ? ' sel' : ''}`, 'data-id': fl.id, onclick: () => pickFlag(fl.id, false) },
      el('header', {}, el('span', { class: `sq-sev sev-${fl.severity}`, title: 'How far past its limit the number is' }, M.SEVERITY_WORD[fl.severity]),
        el('b', { title: M.KIND_HINT[fl.kind] || '' }, M.KIND_LABEL[fl.kind] || fl.kind),
        el('button', { type: 'button', class: 'p-chip', title: 'Go to the frame to look at', onclick: (e) => { e.stopPropagation(); pickFlag(fl.id, true); } }, M.framesWord(fl.frames[0], fl.frames[1]))),
      el('p', { class: 'sq-text' }, fl.text),
      a.also?.length ? el('p', { class: 'p-hint' }, `The same fault is in the drawings of frames ${a.also.join(', ')}.`) : null,
      el('div', { class: 'p-btns' },
        el('button', { type: 'button', class: 'sm', title: 'Write a note about these frames for the director (the same note as on the timeline), with what is wrong already in it', onclick: (e) => { e.stopPropagation(); noteOn(fl); } }, 'Note on these frames'),
        el('button', { type: 'button', class: 'sm primary', title: a.do === 'inbetween' ? 'Ask the image worker for the drawings between these two, each made from both neighbours once they are approved' : a.do === 'draw' ? 'Ask the image worker for a new drawing here, with this note' : a.under_review ? 'Reject the drawing waiting for review and ask the image worker for another attempt, with this note' : 'Ask the image worker for another attempt at this drawing, with this note: the one in use stays until the new one is approved',
          onclick: (e) => { e.stopPropagation(); redrawWith(fl); } }, M.redrawLabel(fl))));
  }
  function paintCands(force = false) {
    const d = M.drawingAt(S.result, S.layerId, S.cur);
    const key = d ? `${d.d}|${S.choice[d.d] || ''}` : '';
    if (!force && key === S.candsFor) return;
    S.candsFor = key;
    if (!S.result || !d) { cands.replaceChildren(); return; }
    const list = M.candidatesOf(S.result, S.layerId, d.d);
    const inUse = S.choice[d.d] || list[0]?.blob;
    const body = list.length > 1
      ? [el('div', { class: 'sq-cthumbs' }, list.map((c) => el('figure', { class: `sq-cand${c.blob === inUse ? ' sel' : ''}`, title: c.label, onclick: () => choose(d.d, c) },
        el('div', { class: 'checker' }, el('img', { src: api.blobUrl(c.blob), alt: c.label, loading: 'lazy', draggable: 'false' })),
        el('figcaption', {}, c.kind === 'current' ? (d.info?.candidate ? 'Under review' : 'In use') : c.kind === 'redraw' ? 'Redraw' : c.kind === 'approved' ? 'Approved' : 'Earlier')))),
      el('p', { class: 'p-hint' }, 'Click one to see it in place of the drawing, here and in the strip; click the picture or press B to flip back.'),
      el('div', { class: 'p-btns' },
        el('button', { type: 'button', class: 'sm', onclick: () => flip() }, 'Flip A/B'),
        ...list.filter((c) => c.kind === 'redraw' && c.job_id).map((c) => el('button', { type: 'button', class: 'sm ghost', title: 'Open this redraw in the Review tab to approve or reject it',
          onclick: () => { ctx.showTab('right', 'review'); ctx.select('jobId', c.job_id); } }, 'Open the redraw in Review')))]
      : [el('p', { class: 'p-hint' }, 'No earlier versions or redraws of this drawing yet. A redraw waiting for review, or an earlier version that was replaced, shows here to compare in place.')];
    cands.replaceChildren(el('h4', {}, `The drawing of frame ${d.d}`, el('span', { class: 'p-hint' }, d.held ? ` · held to frame ${S.cur}` : '')), ...body);
  }
  function paintAll() { paintCaption(); paintStripBits(); paintCands(); slider.min = S.start; slider.max = S.end; slider.value = S.cur; }

  // ---- doing things ---------------------------------------------------------------------------------------------------
  // quiet: playing, so the studio's own playhead (and the stage behind this dialog) is not moved on every frame
  function show(f, quiet = false) {
    S.cur = Math.min(S.end, Math.max(S.start, f));
    if (!haveFrame(S.cur)) want(S.cur, true);
    paintStage(); paintAll();
    if (!quiet && ctx.state.frame !== S.cur) ctx.setFrame(S.cur);
  }
  function updateStatus() {
    const n = loaded();
    status.textContent = S.result && n < count() ? `Loading the pictures… ${n} of ${count()}` : '';
  }
  function arrived() {
    updateStatus();
    paintStage();
    strip.querySelectorAll('.sq-cell').forEach((c) => paintThumb(c, +c.dataset.f));
  }
  function play() {
    if (!S.result) return;
    S.playing = true; playBtn.textContent = '⏸'; playBtn.title = 'Pause (Space)';
    if (S.cur >= S.end) show(S.start, true);
    const tick = () => {
      if (!S.playing || S.closed) return;
      const n = M.nextFrame(S.cur, S.start, S.end, S.loop);
      if (!haveFrame(n.f)) { want(n.f, true); S.timer = setTimeout(tick, 60); return; }   // wait for the picture rather than skip it
      if (n.stop) { stop(); return; }
      show(n.f, true);
      S.timer = setTimeout(tick, M.frameDelay(shot.fps, S.speed));
    };
    S.timer = setTimeout(tick, M.frameDelay(shot.fps, S.speed));
  }
  function stop() {
    const was = S.playing;
    S.playing = false; clearTimeout(S.timer); playBtn.textContent = '▶'; playBtn.title = 'Play the run (Space)';
    if (was && !S.closed && ctx.state.frame !== S.cur) ctx.setFrame(S.cur);
  }
  const toggle = () => { if (S.playing) stop(); else play(); };
  // The pictures change (the guide on or off, a candidate in place): ask for them again, the frame on screen first.
  function again() { stop(); wantAll(); updateStatus(); S.candsFor = null; show(S.cur); strip.querySelectorAll('.sq-cell').forEach((c) => paintThumb(c, +c.dataset.f)); }
  function choose(d, c) {
    if (c.kind === 'current') delete S.choice[d]; else { S.choice[d] = c.blob; S.last = c.blob; }
    again();
  }
  // A/B: the drawing in use against the candidate looked at last (else the first), without leaving the frame.
  function flip() {
    const d = M.drawingAt(S.result, S.layerId, S.cur);
    const list = d ? M.candidatesOf(S.result, S.layerId, d.d) : [];
    if (list.length < 2) return;
    if (S.choice[d.d]) { S.last = S.choice[d.d]; delete S.choice[d.d]; } else S.choice[d.d] = list.some((c) => c.blob === S.last) ? S.last : list[1].blob;
    again();
  }
  function pickFlag(id, jump) {
    S.flagId = id;
    const fl = (S.result?.flags || []).find((x) => x.id === id);
    flagsBox.querySelectorAll('.sq-flag').forEach((n) => n.classList.toggle('sel', n.dataset.id === id));
    if (fl && jump) { stop(); show(fl.frame); }
    else flagsBox.querySelector(`.sq-flag[data-id="${id}"]`)?.scrollIntoView({ block: 'nearest' });
  }
  async function noteOn(fl) {
    stop();
    const { range, text, intent } = M.noteOf(fl, shot.duration);
    await noteOnRange(ctx, range, { text, intent });
  }
  async function redrawWith(fl) {
    stop();
    const a = fl.action, rev = a.do === 'redraw' && a.under_review && a.job_id, between = a.do === 'inbetween' && a.between;
    const area = el('textarea', { rows: 6, 'data-fk': 'sq-redraw' }, a.note);
    const body = el('div', { class: 'form' },
      el('p', {}, between ? `Ask the image worker for the drawings between frame ${a.between[0]} and frame ${a.between[1]} of ${fl.cast}, each made from both neighbours once they are approved.`
        : a.do === 'draw' ? `Ask the image worker for a new drawing of ${fl.cast} at frame ${a.frame}.`
          : rev ? `Reject the drawing of frame ${a.frame} that is waiting for review and ask the image worker for another attempt with this note. Nothing else changes.`
          : `Ask the image worker for another attempt at the drawing of frame ${a.frame}. The one in use stays until you approve the new one.`),
      el('label', { class: 'field' }, el('span', {}, 'The note it is given'), area, el('small', {}, 'Say what is wrong and what it should be: it goes to the image worker with the references.')),
      a.pending ? el('p', { class: 'p-hint' }, `Another attempt at this drawing is already ${({ waiting: 'waiting its turn', queued: 'queued', running: 'being drawn', review: 'waiting for review' })[a.pending.status] || a.pending.status}: asking again adds one more.`) : null,
      a.also?.length ? el('p', { class: 'p-hint' }, `The same fault is in the drawings of frames ${a.also.join(', ')}: when this one is right, redraw those the same way.`) : null);
    const note = await ask(ctx, M.redrawLabel(fl), body, () => (area.value.trim() ? area.value.trim() : (ctx.toast('Write the note first', 'warn'), undefined)), rev ? 'Reject and ask again' : 'Ask for it');
    if (!note) return;
    const req = M.redrawRequest(S.shotId, fl, note);
    try {
      await api.post(req.path, req.body);
      const held = heldNote(ctx.state.shot);
      ctx.toast(`${between ? 'In-betweens were planned' : a.do === 'draw' ? 'A drawing was asked for' : rev ? 'The drawing was rejected and another attempt asked for' : 'Another attempt was asked for'} ${between ? `between frames ${a.between[0]} and ${a.between[1]}` : `at frame ${a.frame}`}. ${between ? 'They wait' : 'It waits'} in Review when ${between ? 'they are' : 'it is'} ready.${held}`, held ? 'warn' : 'ok', held ? 9000 : 4500);
      ctx.refresh('jobs'); ctx.refresh('drawings');
    } catch (e) { ctx.toast(e.message, 'error', 6500); }
  }

  // ---- reading the run -------------------------------------------------------------------------------------------------
  async function reload(fresh = true) {
    const token = ++S.token;
    stop();
    S.loading = true; S.error = '';
    if (fresh) { S.result = null; forget(); strip.replaceChildren(); cands.replaceChildren(); S.candsFor = null; g.clearRect(0, 0, canvas.width, canvas.height); }
    status.textContent = 'Reading the drawings and judging them against the guide…';
    title.textContent = `${castName()}: ${M.framesWord(S.start, S.end)}`;
    summary.textContent = S.notice;
    fromIn.value = S.start; toIn.value = S.end;
    paintFlags();
    try {
      const result = await api.get(M.reviewUrl(S.shotId, S.layerId, S.start, S.end, S.candidates));
      if (token !== S.token || S.closed) return;
      S.result = result; S.loading = false;
      S.cur = Math.min(S.end, Math.max(S.start, S.cur));
      summary.textContent = [S.notice, M.headline(result)].filter(Boolean).join(' ');
      status.textContent = '';
      forget(); S.candsFor = null;
      buildStrip(); paintFlags(); wantAll(); show(S.cur, true);
      if (!S.hooked) { S.hooked = true; hooks(); }
    } catch (e) {
      if (token !== S.token || S.closed) return;
      if (S.candidates && /not waiting for review|no job/.test(e.message)) {   // it was approved or rejected meanwhile: the drawings as they are now
        S.candidates = ''; S.notice = 'The drawing under review has been approved or rejected: these are the drawings as they are now.';
        reload(); return;
      }
      S.loading = false; S.error = e.message; status.textContent = ''; paintFlags();
    }
  }
  function apply() {
    const wasked = Number(toIn.value) - Number(fromIn.value) + 1;
    const r = M.clampRange(fromIn.value, toIn.value, shot.duration);
    S.notice = r.end - r.start + 1 < wasked ? `A review takes at most ${M.MAX_VIEW_FRAMES} frames: this is ${M.framesWord(r.start, r.end)}.` : '';
    S.start = r.start; S.end = r.end; S.choice = {}; S.cur = Math.min(r.end, Math.max(r.start, S.cur));
    reload();
  }

  // Development hooks for looking at a state without clicking: #sequence=0-23&seqframe=8&seqab=1&seqguide=1&seqplay=1&seqdo=note|redraw
  function hooks() {
    const h = new URLSearchParams(location.hash.slice(1));
    if (h.has('seqguide')) { overlayBox.checked = true; S.overlay = true; again(); }
    if (h.has('seqframe')) show(+h.get('seqframe'));
    if (h.has('seqab')) setTimeout(() => flip(), 300);
    if (h.has('seqplay')) setTimeout(() => play(), 800);
    const fl = M.sortFlags(S.result?.flags)[0];
    if (fl && h.get('seqdo') === 'note') setTimeout(() => noteOn(fl), 600);
    if (fl && h.get('seqdo') === 'redraw') setTimeout(() => redrawWith(fl), 600);
  }

  // A redraw that arrives (or is approved) while this is open changes what the candidates are: read the run again once things settle.
  let later = 0;
  const settle = () => { clearTimeout(later); later = setTimeout(() => { if (!S.closed && !S.playing && !S.loading) reload(false); }, 1500); };
  offs.push(ctx.on('drawings', settle));
  if (S.candidates) offs.push(ctx.on('jobs', settle));   // (a drawing under review is approved or rejected: a job changes, not only a drawing)
  function onKey(e) {
    if (S.closed || e.metaKey || e.ctrlKey || e.altKey || document.querySelector('#modal-root .modal-wrap:last-child') !== root.closest('.modal-wrap')) return;
    if (e.target.closest?.('input[type=number], textarea, select')) return;
    const k = e.key, big = shot.fps || 24;
    if (e.target.matches?.('input[type=range]') && ['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(k)) return;   // the slider steps itself
    if (k === ' ') toggle();
    else if (k === 'ArrowLeft') { stop(); show(M.stepFrame(S.cur, S.start, S.end, e.shiftKey ? -big : -1)); }
    else if (k === 'ArrowRight') { stop(); show(M.stepFrame(S.cur, S.start, S.end, e.shiftKey ? big : 1)); }
    else if (k === 'Home') { stop(); show(S.start); } else if (k === 'End') { stop(); show(S.end); }
    else if (k.toLowerCase() === 'l') loopBtn.click();
    else if (k.toLowerCase() === 'b') flip();
    else return;
    e.preventDefault();
  }
  const onKeyUp = (e) => { if (e.key === ' ' && !S.closed && document.querySelector('#modal-root .modal-wrap:last-child') === root.closest('.modal-wrap') && !e.target.closest?.('input[type=number], textarea, select')) e.preventDefault(); };   // (a space must not press the button that has focus too)
  document.addEventListener('keydown', onKey);
  document.addEventListener('keyup', onKeyUp);

  reload();
  return wireKeys(done).finally(() => {
    S.closed = true; stop(); clearTimeout(later);
    document.removeEventListener('keydown', onKey);
    document.removeEventListener('keyup', onKeyUp);
    offs.forEach((off) => off());
    forget();
    open = false;
  });
}
